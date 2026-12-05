"""Verify that sliding follows a tilted detection and maps back to the photo."""

import numpy as np

from app.ocr.bbox_retry import exclusion_shapes, line_strip, padded_windows, prepare_probe, prepare_window


def test_overlapping_windows_follow_the_polygon_and_preserve_coordinates():
    line = {"bbox": [15, 30, 250, 111], "polygon": [[19, 30], [250, 92], [246, 111], [15, 49]]}
    region = (0, 0, 300, 160)
    strip = line_strip(line)
    windows = padded_windows(strip, region)

    assert strip.width > 8 * strip.height
    assert len(windows) > 1
    assert windows[0].strip_box[0] < 0 and windows[-1].strip_box[2] > strip.width
    for first, second in zip(windows, windows[1:]):
        assert first.strip_box[0] < second.strip_box[0] < first.strip_box[2]
        assert first.source_box[1] < second.source_box[1]

    prepared = prepare_window(np.zeros((160, 300, 3), dtype=np.uint8), windows[0], strip, region)
    width, height = prepared.preprocessing["resized_to"]
    polygon = prepared.original_polygon([[0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1]])
    assert np.max(np.abs(np.array(polygon) - np.array(windows[0].source_polygon))) <= 2


def test_redetection_masks_the_slanted_label_without_erasing_the_row_above():
    image = np.zeros((90, 100, 3), dtype=np.uint8)
    polygon = [[40, 58], [90, 48], [90, 75], [40, 85]]
    masks = exclusion_shapes([{"bbox": [40, 48, 90, 85], "polygon": polygon}], ((40, 48, 90, 85),))
    prepared = prepare_probe(image, (0, 0, 95, 90), masks)

    assert prepared.image_bgr[2 * 51, 2 * 44, 0] == 0
    assert prepared.image_bgr[2 * 67, 2 * 44, 0] == 255
    assert image.max() == 0
