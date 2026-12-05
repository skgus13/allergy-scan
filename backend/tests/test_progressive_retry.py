"""Exercise the zoom policy without loading PaddleOCR."""

import numpy as np

from app.ocr.bbox_retry import prepare_probe
from app.ocr.progressive_retry import run_progressive
from app.ocr.recognition import OcrEngineError


def test_retry_enlarges_original_window_until_the_readings_agree():
    image = np.zeros((64, 180, 3), dtype=np.uint8)
    windows = [{"crop_bbox": [x, 8, x + 40, 25], "native_size": (40, 17)} for x in (4, 60, 110)]
    values = {
        4: {2: "정제 소금", 3: "정제소금"},
        60: {2: "함량 2.5g", 3: "함량 25g", 4: "함량 2.6g"},
        110: {2: None, 3: None, 4: "빠졌던 문구"},
    }
    calls = []

    def read(prepared):
        x = prepared.preprocessing["window_bbox_original"][0]
        scale = prepared.image_bgr.shape[1] // 40
        calls.append((x, scale))
        text = values[x][scale]
        return {"items": [{"text": text, "bbox": [x+3, 10, x+29, 19], "confidence": .92}] if text else []}

    def inspect(window, reread, attempt_id):
        return {"aligned_items": reread["items"]}, reread["items"]

    attempts, states = run_progressive(windows, prepare=lambda w, s: prepare_probe(image, tuple(w["crop_bbox"]), [], scale=s),
                                       read=read, inspect=inspect, max_calls=9)

    assert calls == [(4, 2), (60, 2), (110, 2), (4, 3), (60, 3), (110, 3), (60, 4), (110, 4)]
    assert [state["stop_reason"] for state in states] == ["consistent_reading", "max_iterations", "max_iterations"]
    assert states[0]["agreement_attempt_ids"] == ["retry_001", "retry_004"]
    assert attempts[-1]["resized_to"] == [160, 68]
    assert attempts[-1]["effective_scale"] == [4.0, 4.0]


def test_retry_does_not_call_ocr_on_duplicate_capped_dimensions():
    image = np.zeros((16, 1700, 3), dtype=np.uint8)
    window = {"crop_bbox": [0, 0, 1700, 16], "native_size": (1700, 16)}

    def read(prepared):
        return {"items": []}

    attempts, states = run_progressive([window], prepare=lambda w, s: prepare_probe(image, tuple(w["crop_bbox"]), [], scale=s),
                                       read=read, inspect=lambda *_: ({}, []), max_calls=3)

    only, = attempts
    assert only["resized_to"][0] == 3200
    assert only["effective_scale"][0] < only["requested_scale"]
    assert states[0]["stop_reason"] == "scale_limit"


def test_retry_respects_total_budget_and_preserves_failed_attempt():
    image = np.zeros((30, 60, 3), dtype=np.uint8)
    windows = [{"crop_bbox": [x, 0, x+25, 30], "native_size": (25, 30)} for x in (0, 30)]

    def prepare(window, scale):
        return prepare_probe(image, tuple(window["crop_bbox"]), [], scale=scale)

    attempts, states = run_progressive(windows, prepare=prepare, read=lambda _: {},
                                       inspect=lambda *_: ({}, []), max_calls=2)
    assert [a["iteration"] for a in attempts] == [1, 1]
    assert [s["stop_reason"] for s in states] == ["budget_exhausted", "budget_exhausted"]

    def fail(_):
        raise OcrEngineError("model unavailable")

    attempts, states = run_progressive(windows, prepare=prepare, read=fail,
                                       inspect=lambda *_: ({}, []), max_calls=6)
    assert [a["error"] for a in attempts] == ["model unavailable"]
    assert [s["stop_reason"] for s in states] == ["engine_error", "engine_error"]
