"""Opt-in horizontal expansion for a caller-selected ingredient region."""

from dataclasses import replace
from hashlib import sha256

import cv2
import numpy as np

from .preprocessing import InvalidImageError, MAX_IMAGE_PIXELS, OcrOptions, prepare_image
from .recognition import recognize_prepared


def recognize_dense_region(image_bytes: bytes, options: OcrOptions) -> dict:
    """Re-read the selected region and retain the EXIF-normalized source coordinates.

    Use a region containing the affected ingredient text. The result is a
    regional OCR candidate with its own line IDs and model confidence.
    """
    if options.region_quad is None:
        raise InvalidImageError("Dense text OCR requires a selected region")

    prepared = prepare_image(image_bytes, options)
    height, width = prepared.image_bgr.shape[:2]
    expanded_width = min(width * 2, options.max_side, MAX_IMAGE_PIXELS // height)
    expanded = prepared.image_bgr
    if expanded_width > width:
        expanded = cv2.resize(expanded, (expanded_width, height), interpolation=cv2.INTER_LANCZOS4)
    scale = expanded_width / width
    # Match OpenCV's mapping from resized pixel centers to the crop.
    remap = np.array([[1 / scale, 0, 0.5 / scale - 0.5], [0, 1, 0], [0, 0, 1]])
    expanded_region = replace(
        prepared,
        image_bgr=expanded,
        work_to_original=prepared.work_to_original @ remap,
        preprocessing={
            **prepared.preprocessing,
            "resized_to": [expanded_width, height],
            "horizontal_scale": scale,
        },
    )
    return recognize_prepared(expanded_region, sha256(image_bytes).hexdigest())
