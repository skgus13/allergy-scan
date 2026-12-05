"""Verify local retry scope and original-coordinate evidence through the CLI."""

from copy import deepcopy
from hashlib import sha256
import json
import sys

import numpy as np
from PIL import Image

from app.ocr import cli, label_retry


def _item(id, box, text="원래 글자줄", confidence=0.95):
    return {"id": id, "bbox": box, "text": text, "confidence": confidence}


def _payload(photo, rows, width=300, height=440, quad=None):
    return {
        "coordinate_space": "exif_transposed_original", "image_width": width, "image_height": height,
        "input_sha256": sha256(photo).hexdigest(), "preprocessing": {"region_quad": quad},
        "items": rows, "text": "\n".join(row["text"] for row in rows),
    }


def test_missing_paragraph_is_tiled_and_confirmed_tile_stops_early(monkeypatch):
    photo = b"photo"
    rows = [
        _item("low", [20, 10, 250, 30], confidence=0.72),
        _item("middle", [20, 40, 250, 60]),
        _item("above", [20, 70, 250, 90]),
        _item("below", [23, 380, 255, 400]),
    ]
    original = _payload(photo, rows)
    before = deepcopy(original)
    monkeypatch.setattr(label_retry, "_decode_image", lambda _: np.zeros((440, 300, 3), dtype=np.uint8))

    def read(prepared, digest):
        assert digest == original["input_sha256"]
        left, top, right, bottom = prepared.preprocessing["window_bbox_original"]
        items = []
        if top < 110 < bottom:
            items.append(_item("hit", [left + 10, 110, right - 10, 128], "누락 문단 복원"))
        return _payload(photo, items)

    monkeypatch.setattr(label_retry, "recognize_prepared", read)
    result = label_retry.retry_unread_regions(photo, original)
    assert original == before
    assert any(row["strategy"] == "line_window" and row["source_line_id"] == "low" for row in result["attempts"])
    bands = [row for row in result["attempts"] if row["strategy"] == "missing_band"]
    assert len({tuple(row["crop_bbox"]) for row in bands}) >= 3
    assert all(row["between_line_ids"] == ["above", "below"] for row in bands)
    recovered = [row for row in bands if row["aligned_items"]]
    assert [row["requested_scale"] for row in recovered] == [2.0, 3.0]
    assert any(row["requested_scale"] == 4.0 for row in bands)


def test_cli_retries_only_selected_quad_when_first_pass_is_empty(tmp_path, monkeypatch):
    photo = tmp_path / "photo.png"
    output = tmp_path / "output.json"
    Image.new("RGB", (300, 220)).save(photo)
    corners = ((20.0, 22.0), (251.0, 15.0), (210.0, 173.0), (41.0, 194.0))
    original = _payload(photo.read_bytes(), [], width=300, height=220, quad=corners)

    def first(data, options):
        assert data == photo.read_bytes()
        assert options.region_quad == corners
        return deepcopy(original)

    def read(prepared, _):
        assert (prepared.original_width, prepared.original_height) == (300, 220)
        assert (prepared.image_bgr[0, 0] == 255).all()
        assert (prepared.image_bgr[100, 100] == 0).all()
        return _payload(photo.read_bytes(), [
            _item("kept", [82, 70, 172, 102], "복원 문구"),
            _item("outside", [20, 167, 26, 178], "범위 밖 문구"),
        ], width=300, height=220)

    monkeypatch.setattr(cli, "recognize_image", first)
    monkeypatch.setattr(label_retry, "recognize_prepared", read)
    monkeypatch.setattr(sys, "argv", [
        "ocr", str(photo), "--output", str(output), "--retry-unread", "--retry-max-windows", "1",
        "--region-quad", *(str(value) for point in corners for value in point),
    ])
    cli.main()
    result = json.loads(output.read_bytes())
    retry = result.pop("label_retry")
    assert result["text"] == original["text"] and result["items"] == original["items"]
    attempt, = retry["attempts"]
    assert attempt["strategy"] == "selected_region"
    assert [item["text"] for item in attempt["aligned_items"]] == ["복원 문구"]


def test_projected_row_bypasses_detector_and_preserves_crop_coordinates(monkeypatch):
    photo = b"photo"
    original = _payload(photo, [_item("above", [30, 68, 260, 110]), _item("below", [30, 162, 260, 203])])
    polygon = [[36, 124], [248, 111], [250, 137], [38, 150]]
    window = {"strategy": "missing_band", "recovery_method": "projected_row", "crop_bbox": (36, 111, 251, 151),
              "crop_polygon": polygon, "between_line_ids": ["above", "below"], "native_size": (213, 27)}
    monkeypatch.setattr(label_retry, "_decode_image", lambda _: np.zeros((440, 300, 3), dtype=np.uint8))
    monkeypatch.setattr(label_retry, "projected_row_windows", lambda *args: iter([window]))

    def read(prepared, digest):
        assert digest == original["input_sha256"]
        width, height = prepared.image_bgr.shape[1::-1]
        corners = prepared.original_polygon([[0, 0], [width-1, 0], [width-1, height-1], [0, height-1]])
        assert np.max(np.abs(np.asarray(polygon)-np.asarray(corners))) <= 2
        return {"items": [_item("row", window["crop_bbox"], "빠진 원재료 줄") | {"polygon": corners}]}

    def unused_detector(*args):
        raise AssertionError("Projected row should bypass text detection")

    monkeypatch.setattr(label_retry, "recognize_projected_row", read)
    monkeypatch.setattr(label_retry, "recognize_prepared", unused_detector)
    result = label_retry.retry_unread_regions(photo, original, max_windows=3)
    assert [a["reader"] for a in result["attempts"]] == ["direct_recognition", "direct_recognition"]
    assert result["windows"][0]["stop_reason"] == "consistent_reading"
    assert result["attempts"][0]["aligned_items"][0]["text"] == "빠진 원재료 줄"
    assert result["attempts"][0]["clipped_item_ids"] == []
