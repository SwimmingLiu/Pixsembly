#!/usr/bin/env python3
"""Non-mutating validation of provider images against key-color contracts."""
from __future__ import annotations

import math
from collections import deque
from typing import Any

from PIL import Image


# Conservative upper bound for CIE76 distances between colors in the sRGB gamut.
# This is intentionally distinct from the 0..200 candidate-evidence contract.
MAX_CIE76_SRGB = 300.0


def _lab(pixel: tuple[int, int, int]) -> tuple[float, float, float]:
    values = []
    for component in pixel:
        value = component / 255.0
        values.append(value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4)
    x = (values[0] * 0.4124 + values[1] * 0.3576 + values[2] * 0.1805) / 0.95047
    y = values[0] * 0.2126 + values[1] * 0.7152 + values[2] * 0.0722
    z = (values[0] * 0.0193 + values[1] * 0.1192 + values[2] * 0.9505) / 1.08883
    def pivot(value: float) -> float:
        return value ** (1 / 3) if value > 0.008856 else 7.787 * value + 16 / 116
    fx, fy, fz = pivot(x), pivot(y), pivot(z)
    return 116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)


def _distance(left: tuple[float, float, float], right: tuple[float, float, float]) -> float:
    return math.sqrt(sum((a - b) ** 2 for a, b in zip(left, right)))


def _rgb(value: str) -> tuple[int, int, int]:
    return tuple(int(value[index:index + 2], 16) for index in (1, 3, 5))  # type: ignore[return-value]


def validate_raw_background(image: Image.Image, contract: dict[str, Any]) -> dict[str, Any]:
    """Measure a boundary-connected provisional background without changing ``image``."""
    selected = contract.get("selected_color")
    threshold = contract.get("threshold_delta_e")
    if not isinstance(selected, str) or len(selected) != 7 or not isinstance(threshold, (int, float)):
        raise ValueError("background contract is malformed")
    rgb = image.convert("RGB")
    width, height = rgb.size
    if width < 2 or height < 2:
        return {"status": "failed", "failure_code": "ambiguous_boundary", "measurements": {}}
    target = _lab(_rgb(selected))
    distances = [_distance(_lab(pixel), target) for pixel in rgb.get_flattened_data()]
    border = sorted({x for x in range(width)} | {(height - 1) * width + x for x in range(width)} |
                    {y * width for y in range(height)} | {y * width + width - 1 for y in range(height)})
    qualifying = {index for index, value in enumerate(distances) if value <= float(threshold)}
    border_hits = [index for index in border if index in qualifying]
    border_coverage = len(border_hits) / len(border)
    minimum_border_delta_e = min(distances[index] for index in border)
    maximum_border_delta_e = max(distances[index] for index in border)
    if not all(math.isfinite(value) and 0 <= value <= MAX_CIE76_SRGB
               for value in (minimum_border_delta_e, maximum_border_delta_e)):
        raise ValueError("raw border Delta E is outside the supported sRGB domain")
    measurements = {"border_coverage": round(border_coverage, 6),
                    "minimum_border_delta_e": round(minimum_border_delta_e, 4),
                    "maximum_border_delta_e": round(maximum_border_delta_e, 4)}
    if not border_hits or minimum_border_delta_e > float(threshold):
        return {"status": "failed", "failure_code": "key_color_absent", "measurements": measurements}
    if border_coverage < 0.9 or maximum_border_delta_e > float(threshold):
        return {"status": "failed", "failure_code": "background_not_uniform", "measurements": measurements}
    connected: set[int] = set(border_hits)
    pending = deque(border_hits)
    while pending:
        index = pending.popleft(); x, y = index % width, index // width
        for nx, ny in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
            adjacent = ny * width + nx
            if 0 <= nx < width and 0 <= ny < height and adjacent in qualifying and adjacent not in connected:
                connected.add(adjacent); pending.append(adjacent)
    islands = qualifying - connected
    foreground = set(range(width * height)) - connected
    largest_component = 0
    unseen = set(foreground)
    while unseen:
        seed = unseen.pop(); component = {seed}; queue = deque([seed])
        while queue:
            index = queue.popleft(); x, y = index % width, index // width
            for nx, ny in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
                adjacent = ny * width + nx
                if 0 <= nx < width and 0 <= ny < height and adjacent in unseen:
                    unseen.remove(adjacent); component.add(adjacent); queue.append(adjacent)
        largest_component = max(largest_component, len(component))
    measurements.update({"connected_background_ratio": round(len(connected) / (width * height), 6),
                         "disconnected_key_pixels": len(islands), "foreground_pixels": len(foreground),
                         "largest_foreground_component": largest_component})
    if islands:
        return {"status": "failed", "failure_code": "subject_color_conflict", "measurements": measurements}
    minimum_foreground = max(16, math.ceil(width * height * 0.005))
    if len(foreground) < minimum_foreground or largest_component < minimum_foreground:
        return {"status": "failed", "failure_code": "ambiguous_boundary", "measurements": measurements}
    return {"status": "passed", "failure_code": None, "measurements": measurements}
