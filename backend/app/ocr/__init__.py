"""Image preprocessing and Korean PaddleOCR integration."""

from .recognition import OcrEngineError, OcrService, recognize_image
from .preprocessing import InvalidImageError, OcrOptions
from .line_join import find_term_evidence, suggest_line_joins
from .section_parse import (
    extract_facility_statement,
    extract_may_contain_statement,
    reorder_split_ingredient_heading,
    suggest_allergen_list_separators,
    suggest_curly_closing_braces,
    truncate_at_facility_end,
    truncate_at_may_contain_end,
)

__all__ = [
    "InvalidImageError",
    "OcrEngineError",
    "OcrOptions",
    "OcrService",
    "recognize_image",
    "find_term_evidence",
    "suggest_line_joins",
    "extract_facility_statement",
    "extract_may_contain_statement",
    "reorder_split_ingredient_heading",
    "suggest_allergen_list_separators",
    "suggest_curly_closing_braces",
    "truncate_at_facility_end",
    "truncate_at_may_contain_end",
]
