"""Prepare phone photos for OCR while retaining original-image coordinates."""

from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
from math import ceil, cos, radians, sin
from typing import Any

import cv2
import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError

MAX_IMAGE_BYTES = 20 * 1024 * 1024
MAX_IMAGE_PIXELS = 30_000_000
Point = tuple[float, float]
Quad = tuple[Point, Point, Point, Point]


class InvalidImageError(ValueError):
    """The uploaded content or requested image transform is invalid."""


@dataclass(frozen=True)
class OcrOptions:
    """Optional transforms. The quad order is top-left, top-right, bottom-right, bottom-left."""

    max_side: int = 3200
    enhance_contrast: bool = False
    rotation_degrees: float = 0.0
    region_quad: Quad | None = None


@dataclass(frozen=True)
class PreparedImage:
    image_bgr: np.ndarray
    original_width: int
    original_height: int
    work_to_original: np.ndarray
    preprocessing: dict[str, Any]

    def original_polygon(self, polygon: Any) -> list[list[int]]:
        points = np.asarray(polygon, dtype=np.float64)
        if points.shape != (4, 2) or not np.isfinite(points).all():
            raise ValueError("OCR returned a polygon that is not four finite 2D points")
        homogeneous = np.column_stack((points, np.ones(4)))
        mapped = (self.work_to_original @ homogeneous.T).T
        if np.any(np.isclose(mapped[:, 2], 0)):
            raise ValueError("OCR polygon could not be mapped to the original image")
        mapped = mapped[:, :2] / mapped[:, 2:3]
        mapped[:, 0] = np.clip(mapped[:, 0], 0, self.original_width - 1)
        mapped[:, 1] = np.clip(mapped[:, 1], 0, self.original_height - 1)
        return np.rint(mapped).astype(int).tolist()


def _decode_image(data: bytes) -> np.ndarray:
    if not data or len(data) > MAX_IMAGE_BYTES:
        raise InvalidImageError(f"Image must be nonempty and at most {MAX_IMAGE_BYTES} bytes")
    try:
        with Image.open(BytesIO(data)) as source:
            if source.format not in {"JPEG", "PNG", "WEBP"}:
                raise InvalidImageError("Supported formats: JPEG, PNG, WebP")
            width, height = source.size
            if width < 1 or height < 1 or width * height > MAX_IMAGE_PIXELS:
                raise InvalidImageError("Image dimensions exceed the supported limit")
            image = ImageOps.exif_transpose(source).convert("RGB")
            rgb = np.asarray(image)
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise InvalidImageError("The file is not a readable image") from exc
    return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)


def _validate_quad(quad: Quad, width: int, height: int) -> np.ndarray:
    points = np.asarray(quad, dtype=np.float32)
    if points.shape != (4, 2) or not np.isfinite(points).all():
        raise InvalidImageError("region_quad must contain four finite [x, y] points")
    if np.any(points[:, 0] < 0) or np.any(points[:, 0] > width - 1):
        raise InvalidImageError("region_quad x coordinates must lie within the image")
    if np.any(points[:, 1] < 0) or np.any(points[:, 1] > height - 1):
        raise InvalidImageError("region_quad y coordinates must lie within the image")
    if not cv2.isContourConvex(points.reshape(-1, 1, 2)) or cv2.contourArea(points) < 100:
        raise InvalidImageError("region_quad must be a convex region of at least 100 pixels")
    return points


def prepare_image(data: bytes, options: OcrOptions = OcrOptions()) -> PreparedImage:
    """Return a BGR OCR image and an exact transform back to EXIF-normalized input."""

    if not 256 <= options.max_side <= 6000:
        raise InvalidImageError("max_side must be between 256 and 6000")
    if not np.isfinite(options.rotation_degrees) or abs(options.rotation_degrees) > 45:
        raise InvalidImageError("rotation_degrees must be between -45 and 45")

    work = _decode_image(data)
    original_height, original_width = work.shape[:2]
    work_to_original = np.eye(3, dtype=np.float64)
    applied_quad = None

    if options.region_quad is not None:
        src = _validate_quad(options.region_quad, original_width, original_height)
        top = np.linalg.norm(src[1] - src[0])
        bottom = np.linalg.norm(src[2] - src[3])
        left = np.linalg.norm(src[3] - src[0])
        right = np.linalg.norm(src[2] - src[1])
        target_width = max(2, int(round(max(top, bottom))) + 1)
        target_height = max(2, int(round(max(left, right))) + 1)
        if target_width * target_height > MAX_IMAGE_PIXELS:
            raise InvalidImageError("Rectified region is too large")
        dst = np.float32(
            [[0, 0], [target_width - 1, 0], [target_width - 1, target_height - 1], [0, target_height - 1]]
        )
        original_to_work = cv2.getPerspectiveTransform(src, dst)
        work = cv2.warpPerspective(work, original_to_work, (target_width, target_height))
        work_to_original = np.linalg.inv(original_to_work)
        applied_quad = src.tolist()

    if options.rotation_degrees:
        height, width = work.shape[:2]
        angle = radians(options.rotation_degrees)
        rotated_width = ceil(abs(width * cos(angle)) + abs(height * sin(angle)))
        rotated_height = ceil(abs(height * cos(angle)) + abs(width * sin(angle)))
        if rotated_width * rotated_height > MAX_IMAGE_PIXELS:
            raise InvalidImageError("Rotated image is too large")
        affine = cv2.getRotationMatrix2D((width / 2, height / 2), options.rotation_degrees, 1.0)
        affine[0, 2] += (rotated_width - width) / 2
        affine[1, 2] += (rotated_height - height) / 2
        work = cv2.warpAffine(work, affine, (rotated_width, rotated_height))
        original_to_work = np.vstack((affine, [0, 0, 1]))
        work_to_original = work_to_original @ np.linalg.inv(original_to_work)

    height, width = work.shape[:2]
    scale = min(1.0, options.max_side / max(width, height))
    if scale < 1.0:
        resized_width = max(1, int(round(width * scale)))
        resized_height = max(1, int(round(height * scale)))
        work = cv2.resize(work, (resized_width, resized_height), interpolation=cv2.INTER_AREA)
        actual_scale_x = resized_width / width
        actual_scale_y = resized_height / height
        work_to_original = work_to_original @ np.diag([1 / actual_scale_x, 1 / actual_scale_y, 1])

    if options.enhance_contrast:
        gray = cv2.cvtColor(work, cv2.COLOR_BGR2GRAY)
        gray = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(gray)
        work = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)

    return PreparedImage(
        image_bgr=work,
        original_width=original_width,
        original_height=original_height,
        work_to_original=work_to_original,
        preprocessing={
            "region_quad": applied_quad,
            "rotation_degrees": options.rotation_degrees,
            "resized_to": [int(work.shape[1]), int(work.shape[0])],
            "enhance_contrast": options.enhance_contrast,
        },
    )
