"""PaddleOCR 3.x adapter and the stable JSON contract for the other team members."""

from __future__ import annotations

from collections.abc import Mapping
from functools import lru_cache
from hashlib import sha256
from threading import Lock
from typing import Any, Protocol

import numpy as np

from .preprocessing import OcrOptions, PreparedImage, prepare_image

SCHEMA_VERSION = "1.0"
REVIEW_THRESHOLD = 0.80
RECOGNITION_MODEL = "korean_PP-OCRv5_mobile_rec"


class OcrEngineError(RuntimeError):
    """PaddleOCR could not initialize or return a usable result."""


class PredictionEngine(Protocol):
    def predict(self, image: np.ndarray) -> Any: ...


def _load_paddle_engine() -> PredictionEngine:
    try:
        from paddleocr import PaddleOCR

        # Explicit model names prevent upstream default-version changes.
        return PaddleOCR(
            text_detection_model_name="PP-OCRv5_mobile_det",
            text_recognition_model_name=RECOGNITION_MODEL,
            use_doc_orientation_classify=False,
            use_doc_unwarping=False,
            use_textline_orientation=False,
            text_rec_score_thresh=0.0,
            device="cpu",
        )
    except Exception as exc:
        raise OcrEngineError(f"Could not initialize Korean PP-OCRv5: {exc}") from exc


def _result_payload(prediction: Any) -> Mapping[str, Any]:
    if hasattr(prediction, "json"):
        prediction = prediction.json
    if not isinstance(prediction, Mapping):
        raise OcrEngineError("PaddleOCR returned an unexpected result type")
    payload = prediction.get("res", prediction)
    if not isinstance(payload, Mapping):
        raise OcrEngineError("PaddleOCR result has no usable 'res' object")
    return payload


def _polygon_from_box(box: Any) -> list[list[float]]:
    coordinates = np.asarray(box, dtype=np.float64)
    if coordinates.shape != (4,) or not np.isfinite(coordinates).all():
        raise OcrEngineError("PaddleOCR returned an invalid text box")
    x1, y1, x2, y2 = coordinates.tolist()
    return [[x1, y1], [x2, y1], [x2, y2], [x1, y2]]


def _convert_result(prediction: Any, prepared: PreparedImage, input_sha256: str) -> dict[str, Any]:
    payload = _result_payload(prediction)
    texts = payload.get("rec_texts", [])
    scores = payload.get("rec_scores", [])
    polygons = payload.get("rec_polys")
    boxes = payload.get("rec_boxes")
    if texts is None or scores is None or len(texts) != len(scores):
        raise OcrEngineError("PaddleOCR text and confidence arrays do not align")
    if polygons is not None and len(polygons) != len(texts):
        raise OcrEngineError("PaddleOCR text and polygon arrays do not align")
    if polygons is None and (boxes is None or len(boxes) != len(texts)):
        raise OcrEngineError("PaddleOCR returned no aligned text locations")

    items: list[dict[str, Any]] = []
    for index, raw_text in enumerate(texts):
        text = str(raw_text).strip()
        if not text:
            continue
        confidence = float(scores[index])
        if not np.isfinite(confidence) or not 0 <= confidence <= 1:
            raise OcrEngineError("PaddleOCR returned an invalid confidence score")
        try:
            work_polygon = polygons[index] if polygons is not None else _polygon_from_box(boxes[index])
            polygon = prepared.original_polygon(work_polygon)
        except ValueError as exc:
            raise OcrEngineError(str(exc)) from exc
        x_values = [point[0] for point in polygon]
        y_values = [point[1] for point in polygon]
        items.append(
            {
                "id": f"line_{len(items) + 1:04d}",
                "text": text,
                "confidence": round(confidence, 6),
                "needs_review": confidence < REVIEW_THRESHOLD,
                "bbox": [min(x_values), min(y_values), max(x_values), max(y_values)],
                "polygon": polygon,
            }
        )

    return {
        "schema_version": SCHEMA_VERSION,
        "engine": "PaddleOCR",
        "ocr_version": "PP-OCRv5",
        "detection_model": "PP-OCRv5_mobile_det",
        "recognition_model": RECOGNITION_MODEL,
        "coordinate_space": "exif_transposed_original",
        "input_sha256": input_sha256,
        "image_width": prepared.original_width,
        "image_height": prepared.original_height,
        "preprocessing": prepared.preprocessing,
        "text": "\n".join(item["text"] for item in items),
        "items": items,
        "needs_review": not items or any(item["needs_review"] for item in items),
    }


class OcrService:
    """Reusable OCR pipeline. Predict calls share one model under a lock."""

    def __init__(self, engine: PredictionEngine | None = None):
        self._engine = engine
        self._lock = Lock()

    def recognize(self, image_bytes: bytes, options: OcrOptions = OcrOptions()) -> dict[str, Any]:
        return self.recognize_prepared(prepare_image(image_bytes, options), sha256(image_bytes).hexdigest())

    def recognize_prepared(self, prepared: PreparedImage, input_sha256: str) -> dict[str, Any]:
        """Run the shared engine with an already prepared image and source transform."""
        try:
            with self._lock:
                if self._engine is None:
                    self._engine = _load_paddle_engine()
                results = list(self._engine.predict(prepared.image_bgr))
        except OcrEngineError:
            raise
        except Exception as exc:
            raise OcrEngineError(f"PaddleOCR inference failed: {exc}") from exc
        if len(results) != 1:
            raise OcrEngineError("Expected one PaddleOCR result for one image")
        return _convert_result(results[0], prepared, input_sha256)


@lru_cache(maxsize=1)
def _default_service() -> OcrService:
    return OcrService()


def recognize_image(image_bytes: bytes, options: OcrOptions = OcrOptions()) -> dict[str, Any]:
    """Main interface for the team's analysis module and FastAPI server."""

    return _default_service().recognize(image_bytes, options)


def recognize_prepared(prepared: PreparedImage, input_sha256: str) -> dict[str, Any]:
    """Run the default service on a prepared image with its original data hash."""
    return _default_service().recognize_prepared(prepared, input_sha256)


@lru_cache(maxsize=1)
def _row_recognizer() -> PredictionEngine:
    from paddleocr import TextRecognition

    return TextRecognition(model_name=RECOGNITION_MODEL, device="cpu")


_row_lock = Lock()


def _recognize_row_payload(prepared: PreparedImage, **options: Any) -> Mapping[str, Any]:
    try:
        with _row_lock:
            records = list(_row_recognizer().predict(prepared.image_bgr, **options))
    except Exception as exc:
        raise OcrEngineError(f"PaddleOCR row recognition failed: {exc}") from exc
    if len(records) != 1:
        raise OcrEngineError("Expected one result for an isolated row")
    return _result_payload(records[0])


def recognize_positioned_row(prepared: PreparedImage) -> dict[str, Any]:
    """Return the decoded text and horizontal character centers in the prepared crop."""
    returned = _recognize_row_payload(prepared, return_word_box=True)
    value = returned.get("rec_text", "")
    text, centers = (value, []) if isinstance(value, str) else (value[0], [])
    if not isinstance(value, str):
        length, groups, columns, _ = value[1]
        positions = [index for group in columns for index in group]
        decoded = "".join(char for group in groups for char in group)
        if decoded == text and len(positions) == len(text) and length > 0:
            width = prepared.image_bgr.shape[1]
            centers = [float(np.clip((index + 0.5) * width / length, 0, width)) for index in positions]
    return {"text": text, "confidence": float(returned["rec_score"]), "character_centers": centers}


def recognize_projected_row(prepared: PreparedImage, input_sha256: str) -> dict[str, Any]:
    """Recognize an isolated printed row directly, using its crop as the source polygon."""
    returned = _recognize_row_payload(prepared)
    text = returned.get("rec_text", "")
    if not text or sum(char.isalnum() for char in text) < 3:
        return {"items": []}
    height, width = prepared.image_bgr.shape[:2]
    items = _convert_result({"rec_texts": [text], "rec_scores": [returned["rec_score"]],
                             "rec_boxes": [[0, 0, width-1, height-1]]}, prepared, input_sha256)["items"]
    return {"items": items}
