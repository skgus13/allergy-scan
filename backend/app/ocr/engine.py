"""Adapt the Korean OCR output to the team's OCRResult interface."""

from statistics import fmean

from app.schemas import OCRBlock, OCRResult

from .recognition import recognize_image


def extract_ocr_data(image_bytes: bytes) -> OCRResult:
    """Read an uploaded image and return blocks in EXIF-oriented original pixels."""
    result = recognize_image(image_bytes)
    blocks = [
        OCRBlock(
            text=item["text"],
            bbox=item["bbox"],
            polygon=item["polygon"],
            confidence=item["confidence"],
        )
        for item in result["items"]
    ]
    average = fmean(block.confidence for block in blocks) if blocks else 0.0
    return OCRResult(
        fullText=result["text"],
        avgConfidence=round(average, 4),
        imageWidth=result["image_width"],
        imageHeight=result["image_height"],
        blocks=blocks,
    )
