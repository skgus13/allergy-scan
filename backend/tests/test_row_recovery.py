"""Regression checks for unrecognized rows in a tilted text column."""

import cv2
import numpy as np

from app.ocr.bbox_retry import line_strip
from app.ocr.row_recovery import projected_row_windows


def _scene_with_gap(draw_letters: bool):
    slope, ref_x = -.115, 235
    flat = np.full((285, 440, 3), 235, dtype=np.uint8)
    left, right = 82, 391
    rows = []
    for index, y in enumerate((53, 80, 107, 134, 161, 188, 215, 242)):
        if index in (3, 4) and not draw_letters:
            cv2.line(flat, (left, y), (right, y), (15, 15, 15), 2)
        else:
            cv2.putText(flat, "MILK  SOY  WHEAT  LABEL", (left+3, y+8), cv2.FONT_HERSHEY_SIMPLEX, .75,
                        (27, 27, 27), 2, cv2.LINE_AA)
        if index in (3, 4):
            continue
        polygon = [[round(x), round(level+slope*(x-ref_x))] for x, level in
                   ((left,y-12), (right,y-12), (right,y+12), (left,y+12))]
        xs, ys = zip(*polygon)
        rows.append({"id": str(index), "text": "원재료명 성분" if index == 0 else "긴 원재료 글자줄",
                     "bbox": [min(xs), min(ys), max(xs), max(ys)], "polygon": polygon})
    transform = np.array([[1., 0., 0.], [slope, 1., -slope*ref_x]])
    image = cv2.warpAffine(flat, transform, (440, 285), borderMode=cv2.BORDER_REPLICATE)
    return image, rows, slope, ref_x


def test_uses_ink_to_split_a_gap_into_two_tilted_rows():
    image, rows, slope, ref_x = _scene_with_gap(True)
    result = list(projected_row_windows(image, rows, {row["id"]: line_strip(row) for row in rows}, (0, 0, 440, 285)))

    assert len(result) == 2
    for window, expected in zip(result, (134, 161), strict=True):
        assert window["strategy"] == "missing_band"
        assert window["recovery_method"] == "projected_row"
        assert window["between_line_ids"] == ["2", "5"]
        crop_level = sum(y-slope*(x-ref_x) for x,y in window["crop_polygon"])/4
        assert abs(crop_level-expected) < 8


def test_rules_in_a_blank_gap_do_not_create_a_projected_row():
    image, rows, _, _ = _scene_with_gap(False)
    result = list(projected_row_windows(image, rows, {row["id"]: line_strip(row) for row in rows}, (0, 0, 440, 285)))
    assert result == []
