"""Contract checks that do not pretend to measure real PaddleOCR accuracy."""

from __future__ import annotations

from io import BytesIO
from hashlib import sha256
import json

import numpy as np
from PIL import Image
import pytest

from app.ocr import InvalidImageError, OcrOptions, OcrService
from app.ocr.preprocessing import prepare_image


def _image_bytes(width: int = 800, height: int = 400) -> bytes:
    image = Image.new("RGB", (width, height), "white")
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


class FakeEngine:
    def __init__(self, payload: dict):
        self.payload = payload
        self.shape = None

    def predict(self, image: np.ndarray) -> list[dict]:
        self.shape = image.shape
        return [{"res": self.payload}]


def test_perspective_coordinates_return_to_original_photo() -> None:
    data = _image_bytes()
    quad = ((100, 100), (300, 100), (300, 200), (100, 200))
    options = OcrOptions(region_quad=quad)
    engine = FakeEngine(
        {
            "rec_texts": ["우유"],
            "rec_scores": np.array([0.96]),
            "rec_polys": np.array([[[0, 0], [200, 0], [200, 100], [0, 100]]]),
        }
    )
    result = OcrService(engine).recognize(data, options)

    assert engine.shape[:2] == (101, 201)
    assert result["items"][0]["polygon"] == [[100, 100], [300, 100], [300, 200], [100, 200]]
    assert result["items"][0]["bbox"] == [100, 100, 300, 200]
    assert result["coordinate_space"] == "exif_transposed_original"


def test_resize_and_rotation_coordinates_are_invertible() -> None:
    prepared = prepare_image(_image_bytes(1600, 900), OcrOptions(max_side=500, rotation_degrees=12))
    original = np.array([[300, 200], [900, 200], [900, 400], [300, 400]], dtype=np.float64)
    homogeneous = np.column_stack((original, np.ones(4)))
    original_to_work = np.linalg.inv(prepared.work_to_original)
    transformed = (original_to_work @ homogeneous.T).T
    transformed = transformed[:, :2] / transformed[:, 2:3]
    recovered = np.asarray(prepared.original_polygon(transformed))

    assert np.max(np.abs(recovered - original)) <= 1
    assert max(prepared.image_bgr.shape[:2]) <= 500


def test_json_retains_korean_text_score_and_review_flag() -> None:
    engine = FakeEngine(
        {
            "rec_texts": ["원재료명: 밀가루, 우유", "알레르기 유발물질"],
            "rec_scores": [0.95, 0.62],
            "rec_boxes": [[10, 20, 200, 50], [10, 60, 180, 90]],
        }
    )
    result = OcrService(engine).recognize(_image_bytes())
    restored = json.loads(json.dumps(result, ensure_ascii=False))

    assert restored["schema_version"] == "1.0"
    assert restored["text"] == "원재료명: 밀가루, 우유\n알레르기 유발물질"
    assert restored["items"][0]["id"] == "line_0001"
    assert restored["items"][1]["confidence"] == 0.62
    assert restored["items"][1]["needs_review"] is True
    assert restored["needs_review"] is True
    assert restored["items"][0]["bbox"] == [10, 20, 200, 50]
    assert restored["input_sha256"] == sha256(_image_bytes()).hexdigest()


def test_no_text_is_not_reported_as_safe() -> None:
    engine = FakeEngine({"rec_texts": [], "rec_scores": [], "rec_polys": []})
    result = OcrService(engine).recognize(_image_bytes())

    assert result["items"] == []
    assert result["text"] == ""
    assert result["needs_review"] is True


def test_invalid_photo_is_rejected_before_engine_call() -> None:
    engine = FakeEngine({"rec_texts": [], "rec_scores": [], "rec_polys": []})
    with pytest.raises(InvalidImageError):
        OcrService(engine).recognize(b"this is not an image")
    assert engine.shape is None


def test_phone_exif_orientation_defines_output_canvas() -> None:
    image = Image.new("RGB", (80, 40), "white")
    exif = Image.Exif()
    exif[274] = 6  # Rotate 90 degrees clockwise for display.
    output = BytesIO()
    image.save(output, format="JPEG", exif=exif)

    prepared = prepare_image(output.getvalue())

    assert (prepared.original_width, prepared.original_height) == (40, 80)
    assert prepared.image_bgr.shape[:2] == (80, 40)


def test_dense_label_returns_expanded_boxes_to_the_selected_source_region(monkeypatch) -> None:
    from app.ocr import recognition
    from app.ocr.dense_label import recognize_dense_region

    engine = FakeEngine({
        "rec_texts": ["원재료"],
        "rec_scores": [0.91],
        "rec_boxes": [[0, 0, 401, 100]],
    })
    service = OcrService(engine)
    monkeypatch.setattr(recognition, "_default_service", lambda: service)
    raw = _image_bytes()
    region = ((100, 100), (300, 100), (300, 200), (100, 200))
    result = recognize_dense_region(raw, OcrOptions(region_quad=region))

    assert engine.shape == (101, 402, 3)
    assert result["preprocessing"]["horizontal_scale"] == 2
    assert result["input_sha256"] == sha256(raw).hexdigest()
    assert result["image_width"] == 800
    assert result["items"][0]["bbox"] == [100, 100, 300, 200]
    assert result["items"][0]["polygon"] == [[100, 100], [300, 100], [300, 200], [100, 200]]


def test_dense_label_requires_an_explicit_region() -> None:
    from app.ocr.dense_label import recognize_dense_region

    with pytest.raises(InvalidImageError, match="requires a selected region"):
        recognize_dense_region(_image_bytes(), OcrOptions())


def test_team_adapter_preserves_original_dimensions_and_coordinates(monkeypatch) -> None:
    from app.ocr import engine as team_engine
    from app.ocr import recognition

    payload = {
        "rec_texts": ["원재료명: 설탕", "우유 함유"],
        "rec_scores": [0.95, 0.81],
        "rec_boxes": [[10, 20, 200, 50], [10, 60, 180, 90]],
    }
    service = OcrService(FakeEngine(payload))
    monkeypatch.setattr(recognition, "_default_service", lambda: service)

    result = team_engine.extract_ocr_data(_image_bytes(6400, 800))

    assert result.fullText == "원재료명: 설탕\n우유 함유"
    assert result.avgConfidence == 0.88
    assert (result.imageWidth, result.imageHeight) == (6400, 800)
    assert result.blocks[0].bbox == [20, 40, 400, 100]
    assert result.blocks[0].polygon == [[20, 40], [400, 40], [400, 100], [20, 100]]
