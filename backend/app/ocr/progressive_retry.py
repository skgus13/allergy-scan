"""Retry only unresolved source windows with increasing input size."""

from dataclasses import dataclass, field
import unicodedata

from .bbox_retry import retry_input_size
from .recognition import OcrEngineError, REVIEW_THRESHOLD

RETRY_SCALES = (2.0, 3.0, 4.0)
DEFAULT_RETRY_BUDGET = 72


@dataclass
class _WindowState:
    window_id: str
    window: dict
    attempts: list[str] = field(default_factory=list)
    readings: list[tuple[str, list[dict]]] = field(default_factory=list)
    last_size: tuple[int, int] | None = None
    stop_reason: str | None = None
    agreement_attempt_ids: list[str] = field(default_factory=list)

    def metadata(self) -> dict:
        return {**{key: value for key, value in self.window.items() if key != "native_size"},
                "window_id": self.window_id}


def _literal_key(text: str) -> str:
    # Keep characters such as decimal points and hyphens in the comparison.
    return "".join(unicodedata.normalize("NFKC", text).split())


def _same_location(a: list[int], b: list[int]) -> bool:
    width = min(a[2], b[2]) - max(a[0], b[0])
    height = min(a[3], b[3]) - max(a[1], b[1])
    larger_area = max((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))
    return width > 0 and height > 0 and width * height >= 0.60 * larger_area


def _agree(first: list[dict], second: list[dict]) -> bool:
    if not first or len(first) != len(second):
        return False
    if any(row["confidence"] < REVIEW_THRESHOLD for row in (*first, *second)):
        return False
    unmatched = list(first)
    for row in second:
        key = _literal_key(row["text"])
        if not any(char.isalnum() for char in key):
            return False
        match = next((i for i, old in enumerate(unmatched)
                      if key == _literal_key(old["text"]) and _same_location(row["bbox"], old["bbox"])), None)
        if match is None:
            return False
        unmatched.pop(match)
    return True


def run_progressive(windows, *, prepare, read, inspect, max_calls: int,
                    id_prefix: str = "") -> tuple[list[dict], list[dict]]:
    """Run one pass per window before zooming unresolved windows further.

    The caller supplies the original-image crop and the readings eligible for
    agreement. An agreed reading remains evidence, and is never merged here.
    """
    if max_calls < 1:
        raise ValueError("Retry window budget must be positive")
    states = [_WindowState(f"{id_prefix}window_{i:03d}", window) for i, window in enumerate(windows, start=1)]
    attempts = []
    engine_failed = False
    for iteration, scale in enumerate(RETRY_SCALES, start=1):
        for state in states:
            if state.stop_reason:
                continue
            if engine_failed:
                state.stop_reason = "engine_error"
                continue
            width, height = state.window["native_size"]
            size = retry_input_size(width, height, scale)
            if size == state.last_size:
                state.stop_reason = "scale_limit"
                continue
            if len(attempts) >= max_calls:
                state.stop_reason = "budget_exhausted"
                continue
            prepared = prepare(state.window, scale)
            actual_size = prepared.image_bgr.shape[1::-1]
            if actual_size == state.last_size:
                state.stop_reason = "scale_limit"
                continue
            attempt_id = f"{id_prefix}retry_{len(attempts) + 1:03d}"
            attempt = {**state.metadata(), "id": attempt_id, "iteration": iteration, "requested_scale": scale,
                       "effective_scale": [actual_size[0] / width, actual_size[1] / height],
                       "resized_to": list(actual_size)}
            attempts.append(attempt)
            state.attempts.append(attempt_id)
            state.last_size = actual_size
            try:
                reread = read(prepared)
            except OcrEngineError as error:
                attempt["error"] = str(error)
                state.stop_reason = "engine_error"
                engine_failed = True
                continue
            evidence, readings = inspect(state.window, reread, attempt_id)
            attempt.update(evidence)
            agreed = next((old_id for old_id, items in state.readings if _agree(items, readings)), None)
            if agreed is not None:
                state.stop_reason = "consistent_reading"
                state.agreement_attempt_ids = [agreed, attempt_id]
            state.readings.append((attempt_id, readings))

    return attempts, [
        {**state.metadata(), "attempt_ids": state.attempts, "agreement_attempt_ids": state.agreement_attempt_ids,
         "stop_reason": state.stop_reason or "max_iterations"}
        for state in states
    ]
