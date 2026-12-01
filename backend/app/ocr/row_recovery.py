"""Find printed rows between OCR lines in the same tilted text column."""

from dataclasses import dataclass
from math import ceil, floor
from statistics import median

import cv2
import numpy as np

from .bbox_retry import Box, LineStrip, line_strip


@dataclass(frozen=True)
class _Anchor:
    id: str
    text: str
    left: float
    right: float
    mid: float
    y: float
    slope: float
    height: int

    @property
    def width(self) -> float:
        return self.right - self.left

    def at(self, x: float) -> float:
        return self.y + self.slope * (x - self.mid)


def _horizontal_anchors(rows: list[dict], strips: dict[str, LineStrip]) -> list[_Anchor]:
    anchors = []
    for row in rows:
        strip = strips[row["id"]]
        (x0, y0), (x1, y1) = strip.center_start, strip.center_end
        if x1 - x0 < max(18, 2.4 * strip.height) or sum(c.isalnum() for c in row["text"]) < 3:
            continue
        slope = float((y1 - y0) / (x1 - x0))
        if abs(slope) <= .27:
            anchors.append(_Anchor(row["id"], row["text"], float(x0), float(x1), float((x0+x1)/2),
                                   float((y0+y1)/2), slope, strip.height))
    return anchors


def _column(a: _Anchor, b: _Anchor) -> bool:
    overlap = min(a.right, b.right) - max(a.left, b.left)
    return (overlap >= .72 * max(a.width, b.width) and abs(a.slope-b.slope) <= .06
            and abs(a.at(b.mid)-b.y) <= 7 * max(a.height, b.height))


def _gap_ink(image, x0, x1, start, stop, slope, ref_x, pitch):
    inverse = np.array([[1., 0., x0], [slope, 1., start+slope*(x0-ref_x)]])
    flat = cv2.warpAffine(image, inverse, (x1-x0, stop-start), flags=cv2.WARP_INVERSE_MAP|cv2.INTER_LINEAR,
                          borderMode=cv2.BORDER_CONSTANT, borderValue=(255, 255, 255))
    gray = cv2.cvtColor(flat, cv2.COLOR_BGR2GRAY)
    block = max(9, round(pitch*1.5)) | 1
    ink = cv2.adaptiveThreshold(gray, 1, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, block, 6)
    for shape in ((1, max(round(pitch*3), (x1-x0)//5)), (max(12, round(pitch*2)), 1)):
        rules = cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones(shape, dtype=np.uint8))
        ink[rules != 0] = 0
    _, labels, stats, _ = cv2.connectedComponentsWithStats(ink)
    suitable = ((stats[:, cv2.CC_STAT_HEIGHT] >= max(2, round(.11*pitch)))
                & (stats[:, cv2.CC_STAT_HEIGHT] <= 1.55*pitch)
                & (stats[:, cv2.CC_STAT_WIDTH] <= 2.75*pitch)
                & (stats[:, cv2.CC_STAT_AREA] >= 4))
    suitable[0] = False
    return suitable[labels]


def _ink_rows(ink, pitch, lower, upper):
    """Return separated bands with multiple text-like strokes across the column."""
    height, width = ink.shape
    profile = cv2.GaussianBlur(ink.sum(axis=1).astype(np.float32).reshape(-1, 1), (1, 0),
                               max(1., pitch*.06)).ravel()
    near = max(2, round(pitch*.25))
    reach = max(near+1, round(pitch*.62))
    peaks = []
    for y in range(max(reach, ceil(lower)), min(height-reach, ceil(upper))):
        value = profile[y]
        if value < width*.06 or value < max(profile[y-near:y+near+1]):
            continue
        left = y-reach + int(np.argmin(profile[y-reach:y-near+1]))
        right = y+near + int(np.argmin(profile[y+near:y+reach+1]))
        prominence = value - max(profile[left], profile[right])
        if prominence < max(width*.024, value*.18):
            continue
        columns = np.array_split(ink[max(0, y-near):y+near+1], 6, axis=1)
        if sum(chunk.size > 0 and np.mean(chunk) >= .065 for chunk in columns) >= 3:
            peaks.append((prominence, y, left, right+1))
    accepted = []
    for _, y, top, bottom in sorted(peaks, reverse=True):
        if not any(abs(y-other) < .63*pitch for other, _, _ in accepted):
            accepted.append((y, top, bottom))
    return sorted(accepted)


def projected_row_windows(image: np.ndarray, rows: list[dict], strips: dict[str, LineStrip], region: Box):
    """Yield deskewed row crops from local row spacing and printed stroke evidence."""
    anchors = _horizontal_anchors(rows, strips)
    seeds = sorted(anchors, key=lambda a: ("원재료명" not in "".join(a.text.split()), -a.width, a.y))
    seen_columns = set()
    seen_rows: list[tuple[float, float]] = []
    for seed in seeds:
        core = [row for row in anchors if _column(seed, row)]
        if len(core) < 3 or sum(row.id in seen_columns for row in core) > len(core)/2:
            continue
        slope = median(row.slope for row in core)
        ref_x = median(row.mid for row in core)

        def level(row):
            return row.y + slope*(ref_x-row.mid)

        core.sort(key=level)
        glyph_height = median(row.height for row in core)
        typical = [level(b)-level(a) for a,b in zip(core, core[1:])
                   if .44*glyph_height <= level(b)-level(a) <= 1.26*glyph_height]
        if len(typical) < 2:
            continue
        pitch = median(typical)
        seen_columns.update(row.id for row in core)
        left_edge = median(row.left for row in core)
        right_edge = median(row.right for row in core)
        width = right_edge - left_edge

        # A wrapped last line can be short while sharing the column's left margin.
        last = core[-1]
        tails = [row for row in anchors if .13*width <= row.width <= .70*width
                 and abs(row.left-left_edge) <= 1.6*pitch
                 and abs(row.slope-slope) <= .09
                 and .66*pitch <= level(row)-level(last) <= 4.6*pitch]
        if tails:
            core.append(min(tails, key=level))

        for a,b in zip(core, core[1:]):
            above, below = level(a), level(b)
            if not 1.65*pitch <= below-above <= 5.3*pitch:
                continue
            margin = .17*pitch
            x0 = max(region[0], floor(min(a.left, b.left, left_edge)-margin))
            x1 = min(region[2], ceil(max(a.right, b.right, right_edge)+margin))
            start, stop = floor(above-.22*pitch), ceil(below+.22*pitch)
            if x1-x0 < 5 or stop-start < 5:
                continue
            ink = _gap_ink(image, x0, x1, start, stop, slope, ref_x, pitch)
            for peak, top, bottom in _ink_rows(ink, pitch, above+.53*pitch-start, below-.53*pitch-start):
                v = start + peak
                covered = sum(max(0, min(x1, row.right)-max(x0, row.left)) for row in anchors
                              if abs(level(row)-v) < .46*pitch and abs(row.slope-slope) <= .09)
                if covered >= .36*(x1-x0):
                    continue
                # Compare positions near this column's own center to suppress duplicate proposals.
                if any(abs(px-ref_x) < .20*width and abs(yy-(v+slope*(px-ref_x))) < .46*pitch
                       for px, yy in seen_rows):
                    continue
                y0, y1 = start+top, start+bottom
                corners = [[float(x), float(y+slope*(x-ref_x))]
                           for x, y in ((x0,y0), (x1-1,y0), (x1-1,y1-1), (x0,y1-1))]
                bbox = (x0, max(region[1], floor(min(v[1] for v in corners))),
                        x1, min(region[3], ceil(max(v[1] for v in corners))+1))
                if bbox[3] <= bbox[1]:
                    continue
                strip = line_strip({"bbox": bbox, "polygon": corners})
                seen_rows.append((ref_x, v))
                yield {"strategy": "missing_band", "crop_bbox": bbox, "crop_polygon": corners,
                       "native_size": (strip.width, strip.height), "recovery_method": "projected_row",
                       "between_line_ids": [a.id, b.id]}
