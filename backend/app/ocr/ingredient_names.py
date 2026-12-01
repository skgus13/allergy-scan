"""Parse the comma-delimited names in a C002 ingredient row."""

import re

_CLOSE = {"(": ")", "[": "]", "{": "}", "（": "）", "［": "］", "｛": "｝"}
_CLOSERS = set(_CLOSE.values())
_DELIMITERS = re.compile(r"[()\[\]{}（）［］｛｝]")


def split_materials(text: str) -> list[str] | None:
    """Split only outside matching bracket pairs; signal a malformed list."""
    if not _DELIMITERS.search(text):
        return text.split(",")
    fields = []
    stack: list[str] = []
    start = 0
    for index, char in enumerate(text):
        if char in _CLOSE:
            stack.append(_CLOSE[char])
        elif char in _CLOSERS:
            if not stack or stack.pop() != char:
                return None
        elif char == "," and not stack:
            fields.append(text[start:index])
            start = index + 1
    if stack:
        return None
    fields.append(text[start:])
    return fields
