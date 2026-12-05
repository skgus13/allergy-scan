"""Small HTTP adapter for the OCR module; the final analyze API can reuse it."""

from __future__ import annotations

import json
from typing import Annotated, Any, Literal

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from . import InvalidImageError, OcrEngineError, OcrOptions, recognize_image
from .bbox_retry import Box
from .label_retry import retry_unread_regions
from .preprocessing import MAX_IMAGE_BYTES, Quad
from .progressive_retry import DEFAULT_RETRY_BUDGET, RETRY_SCALES

app = FastAPI(title="Food Label OCR", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)


class OcrLine(BaseModel):
    id: str
    text: str
    confidence: float = Field(ge=0, le=1)
    needs_review: bool
    bbox: tuple[int, int, int, int]
    polygon: tuple[tuple[int, int], tuple[int, int], tuple[int, int], tuple[int, int]]


class PreprocessingDetails(BaseModel):
    region_quad: list[list[float]] | None
    rotation_degrees: float
    resized_to: tuple[int, int]
    enhance_contrast: bool


class LabelRetryCrop(BaseModel):
    window_id: str
    crop_bbox: Box
    strategy: Literal["line_window", "missing_band", "selected_region"]
    source_line_id: str | None = None
    crop_polygon: Quad | None = None
    window_in_rectified_line: Box | None = None
    between_line_ids: tuple[str, str] | None = None
    gap_y_range: tuple[int, int] | None = None
    recovery_method: Literal["projected_row"] | None = None


class LabelRetryWindow(LabelRetryCrop):
    attempt_ids: list[str]
    agreement_attempt_ids: list[str]
    stop_reason: Literal["consistent_reading", "max_iterations", "scale_limit", "budget_exhausted", "engine_error"]


class LabelRetryAttempt(LabelRetryCrop):
    id: str
    iteration: int = Field(ge=1, le=len(RETRY_SCALES))
    requested_scale: float
    effective_scale: tuple[float, float]
    resized_to: tuple[int, int]
    ocr_items: list[OcrLine] | None = None
    aligned_items: list[OcrLine] | None = None
    clipped_item_ids: list[str] | None = None
    error: str | None = None
    reader: Literal["direct_recognition", "detector_fallback"] | None = None


class LabelRetryResponse(BaseModel):
    coordinate_space: Literal["exif_transposed_original"]
    region_bbox: Box
    window_budget: int = Field(ge=1, le=DEFAULT_RETRY_BUDGET)
    scales: tuple[float, float, float]
    windows: list[LabelRetryWindow]
    attempts: list[LabelRetryAttempt]


class OcrResponse(BaseModel):
    schema_version: Literal["1.0"]
    engine: Literal["PaddleOCR"]
    ocr_version: Literal["PP-OCRv5"]
    detection_model: Literal["PP-OCRv5_mobile_det"]
    recognition_model: Literal["korean_PP-OCRv5_mobile_rec"]
    coordinate_space: Literal["exif_transposed_original"]
    input_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    image_width: int = Field(ge=1)
    image_height: int = Field(ge=1)
    preprocessing: PreprocessingDetails
    text: str
    items: list[OcrLine]
    needs_review: bool
    label_retry: LabelRetryResponse | None = None


def _parse_quad(value: str | None) -> Quad | None:
    if value is None or value == "":
        return None
    try:
        points: Any = json.loads(value)
        if not isinstance(points, list) or len(points) != 4:
            raise ValueError("expected four points")
        if any(not isinstance(point, list) or len(point) != 2 for point in points):
            raise ValueError("expected [x, y] points")
        quad = tuple((float(point[0]), float(point[1])) for point in points)
        return quad  # type: ignore[return-value]
    except (ValueError, TypeError, IndexError, KeyError) as exc:
        raise HTTPException(status_code=422, detail="region_quad must be four [x, y] points") from exc


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/ocr", response_model=OcrResponse, response_model_exclude_unset=True)
def ocr(
    file: Annotated[UploadFile, File()],
    enhance_contrast: Annotated[bool, Form()] = False,
    rotation_degrees: Annotated[float, Form()] = 0.0,
    region_quad: Annotated[str | None, Form()] = None,
    retry_unread: Annotated[bool, Form(description="Reread uncertain lines and likely missing bands")] = False,
    retry_max_windows: Annotated[int, Form(ge=1, le=DEFAULT_RETRY_BUDGET)] = DEFAULT_RETRY_BUDGET,
) -> dict[str, Any]:
    image_bytes = file.file.read(MAX_IMAGE_BYTES + 1)
    if len(image_bytes) > MAX_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="Image exceeds the 20 MiB limit")
    options = OcrOptions(
        enhance_contrast=enhance_contrast,
        rotation_degrees=rotation_degrees,
        region_quad=_parse_quad(region_quad),
    )
    try:
        result = recognize_image(image_bytes, options)
        if retry_unread:
            result["label_retry"] = retry_unread_regions(image_bytes, result, max_windows=retry_max_windows)
        return result
    except InvalidImageError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except OcrEngineError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
