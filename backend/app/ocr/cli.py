"""Write one OCR result JSON file from one image."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .preprocessing import InvalidImageError, OcrOptions, Quad
from .progressive_retry import DEFAULT_RETRY_BUDGET
from .recognition import OcrEngineError, recognize_image


def main() -> None:
    parser = argparse.ArgumentParser(description="Read a food-label image with Korean PP-OCRv5")
    parser.add_argument("image", type=Path, help="JPEG, PNG, or WebP image")
    parser.add_argument("--output", required=True, type=Path, help="JSON result path")
    parser.add_argument("--enhance-contrast", action="store_true", help="Apply grayscale CLAHE")
    parser.add_argument("--dense-label", action="store_true", help="Expand a selected ingredient region horizontally")
    parser.add_argument("--retry-unread", action="store_true", help="Retry uncertain lines and likely missing text at increasing zoom")
    parser.add_argument("--retry-max-windows", type=int, default=DEFAULT_RETRY_BUDGET,
                        help="Maximum total retry OCR calls per image (default: %(default)s)")
    parser.add_argument("--rotation-degrees", type=float, default=0.0, help="Manual deskew (-45 to 45)")
    parser.add_argument("--max-side", type=int, default=3200, help="Maximum OCR image side length")
    parser.add_argument(
        "--region-quad",
        type=float,
        nargs=8,
        metavar=("TL_X", "TL_Y", "TR_X", "TR_Y", "BR_X", "BR_Y", "BL_X", "BL_Y"),
        help="Four original-image corners for perspective correction",
    )
    args = parser.parse_args()
    if args.dense_label and args.region_quad is None:
        parser.error("--dense-label requires --region-quad")
    if args.retry_max_windows < 1:
        parser.error("--retry-max-windows must be positive")

    quad: Quad | None = None
    if args.region_quad is not None:
        values = args.region_quad
        quad = ((values[0], values[1]), (values[2], values[3]), (values[4], values[5]), (values[6], values[7]))
    options = OcrOptions(
        max_side=args.max_side,
        enhance_contrast=args.enhance_contrast,
        rotation_degrees=args.rotation_degrees,
        region_quad=quad,
    )
    try:
        recognize = recognize_image
        if args.dense_label:
            from .dense_label import recognize_dense_region

            recognize = recognize_dense_region
        photo = args.image.read_bytes()
        result = recognize(photo, options)
        if args.retry_unread:
            from .label_retry import retry_unread_regions

            result["label_retry"] = retry_unread_regions(photo, result, max_windows=args.retry_max_windows)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except (InvalidImageError, OcrEngineError, OSError) as exc:
        parser.exit(1, f"OCR failed: {exc}\n")
    print("OCR JSON saved.")


if __name__ == "__main__":
    main()
