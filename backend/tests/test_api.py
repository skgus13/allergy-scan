"""HTTP contract checks without loading or downloading an OCR model."""

from __future__ import annotations

from io import BytesIO

from PIL import Image
import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

import app.ocr.http_api as api
from app.ocr import OcrService
from app.ocr import label_retry


def _png() -> bytes:
    image = Image.new("RGB", (64, 32), "white")
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def test_post_ocr_passes_image_and_options(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = {}

    def fake_recognize(data: bytes, options: object) -> dict:
        seen["data"] = data
        seen["options"] = options

        class FakeEngine:
            def predict(self, image: object) -> list[dict]:
                return [
                    {"res": {"rec_texts": ["우유"], "rec_scores": [0.96], "rec_boxes": [[1, 1, 20, 10]]}}
                ]

        return OcrService(FakeEngine()).recognize(data, options)

    monkeypatch.setattr(api, "recognize_image", fake_recognize)
    monkeypatch.setattr(api, "retry_unread_regions", lambda *args, **kwargs: pytest.fail("retry requires opt-in"))
    client = TestClient(api.app)
    response = client.post(
        "/api/ocr",
        files={"file": ("sample.png", _png(), "image/png")},
        data={"enhance_contrast": "true", "region_quad": "[[0,0],[63,0],[63,31],[0,31]]"},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["text"] == "우유"
    assert "label_retry" not in payload
    assert seen["data"].startswith(b"\x89PNG")
    assert seen["options"].enhance_contrast is True
    assert seen["options"].region_quad[2] == (63.0, 31.0)


def test_post_ocr_rejects_bad_quad() -> None:
    client = TestClient(api.app)
    response = client.post(
        "/api/ocr",
        files={"file": ("sample.png", _png(), "image/png")},
        data={"region_quad": "[[0,0],[1,0]]"},
    )
    assert response.status_code == 422


def test_post_ocr_keeps_available_results_when_a_retry_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    def recognize(data, options):
        class FakeEngine:
            def predict(self, image):
                return [{"res": {"rec_texts": ["원문"], "rec_scores": [0.67], "rec_boxes": [[8, 5, 40, 20]]}}]

        return OcrService(FakeEngine()).recognize(data, options)

    call_count = 0

    def retry(prepared, digest):
        nonlocal call_count
        call_count += 1
        if call_count == 2:
            raise api.OcrEngineError("retry failed")
        width, height = prepared.image_bgr.shape[1::-1]

        class FakeEngine:
            def predict(self, image):
                return [{"res": {"rec_texts": ["재인식"], "rec_scores": [0.97],
                                 "rec_boxes": [[width // 4, height // 4, width * 3 // 4, height * 3 // 4]]}}]

        return OcrService(FakeEngine()).recognize_prepared(prepared, digest)

    monkeypatch.setattr(api, "recognize_image", recognize)
    monkeypatch.setattr(label_retry, "recognize_prepared", retry)
    response = TestClient(api.app).post(
        "/api/ocr",
        files={"file": ("sample.png", _png(), "image/png")},
        data={"retry_unread": "true", "retry_max_windows": "2"},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["text"] == "원문"
    assert payload["items"][0]["bbox"] == [8, 5, 40, 20]
    recovery = payload["label_retry"]
    assert recovery["window_budget"] == call_count == 2
    assert recovery["scales"] == [2.0, 3.0, 4.0]
    first, second = recovery["attempts"]
    assert first["aligned_items"][0]["text"] == "재인식"
    assert first["requested_scale"] == 2.0
    assert second["requested_scale"] == 3.0 and second["error"] == "retry failed"
    assert "aligned_items" not in second
    window, = recovery["windows"]
    assert window["stop_reason"] == "engine_error"
    assert window["attempt_ids"] == [first["id"], second["id"]]


@pytest.mark.parametrize("data", [
    {"retry_unread": "true", "retry_max_windows": "0"},
    {"retry_unread": "true", "retry_max_windows": "73"},
    {"retry_unread": "unknown"},
])
def test_post_ocr_rejects_invalid_retry_options(monkeypatch: pytest.MonkeyPatch, data: dict[str, str]) -> None:
    monkeypatch.setattr(api, "recognize_image", lambda *args, **kwargs: pytest.fail("invalid form must not invoke OCR"))
    response = TestClient(api.app).post("/api/ocr", files={"file": ("sample.png", _png(), "image/png")}, data=data)
    assert response.status_code == 422
