#!/usr/bin/env python3
"""Select a removable key color using measured reference-crop separation."""
from __future__ import annotations

import math
from typing import Any

from PIL import Image


PALETTE = ("#00ff00", "#ff00ff", "#00ffff", "#0000ff", "#ff0000", "#ffff00")
REMOVAL_DELTA_E = 18.0
MINIMUM_DELTA_E = 18.0
EDGE_MINIMUM_DELTA_E = 12.0
MAX_CONFLICT_RATIO = 0.01
RISK_PENALTY = {
    "translucent": 8.0, "glass": 8.0, "reflection": 5.0,
    "glow": 5.0, "fine_hair": 5.0, "fine_edges": 5.0,
    "uncertain_segmentation": 10.0,
}
RISK_MINIMUM_INCREASE = {
    "translucent": 12.0, "glass": 12.0, "reflection": 8.0, "glow": 8.0,
    "fine_hair": 8.0, "fine_edges": 8.0, "uncertain_segmentation": 300.0,
}


def _srgb_channel(value: int) -> float:
    channel = value / 255.0
    return channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4


def _lab(rgb: tuple[int, int, int]) -> tuple[float, float, float]:
    red, green, blue = (_srgb_channel(value) for value in rgb)
    x = (0.4124564 * red + 0.3575761 * green + 0.1804375 * blue) / 0.95047
    y = 0.2126729 * red + 0.7151522 * green + 0.0721750 * blue
    z = (0.0193339 * red + 0.1191920 * green + 0.9503041 * blue) / 1.08883

    def pivot(value: float) -> float:
        return value ** (1 / 3) if value > 216 / 24389 else (841 / 108) * value + 4 / 29

    fx, fy, fz = pivot(x), pivot(y), pivot(z)
    return 116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)


def _delta_e(left: tuple[float, float, float], right: tuple[float, float, float]) -> float:
    return math.sqrt(sum((a - b) ** 2 for a, b in zip(left, right)))


def _rgb(hex_color: str) -> tuple[int, int, int]:
    return tuple(int(hex_color[index:index + 2], 16) for index in (1, 3, 5))  # type: ignore[return-value]


def _edge_indices(image: Image.Image, pixels: list[tuple[int, int, int]]) -> set[int]:
    width, height = image.size
    edge = {y * width + x for y in range(height) for x in range(width)
            if x in (0, width - 1) or y in (0, height - 1)}
    labs = [_lab(pixel) for pixel in pixels]
    for y in range(height):
        for x in range(width):
            index = y * width + x
            for nx, ny in ((x + 1, y), (x, y + 1)):
                if nx < width and ny < height and _delta_e(labs[index], labs[ny * width + nx]) >= 12.0:
                    edge.update((index, ny * width + nx))
    return edge


def select_key_color(image: Image.Image, risks: list[str]) -> dict[str, Any]:
    """Return deterministic candidate evidence and select only an eligible color."""
    rgb_image = image.convert("RGB")
    pixels = list(rgb_image.get_flattened_data())
    if not pixels:
        return {"status": "no_safe_key_color", "candidates": []}
    pixel_labs = [_lab(pixel) for pixel in pixels]
    edge = _edge_indices(rgb_image, pixels)
    penalty = sum(RISK_PENALTY.get(risk, 0.0) for risk in set(risks))
    minimum_required = MINIMUM_DELTA_E + sum(RISK_MINIMUM_INCREASE.get(risk, 0.0) for risk in set(risks))
    counts: dict[tuple[int, int, int], int] = {}
    for pixel in pixels:
        counts[pixel] = counts.get(pixel, 0) + 1
    dominant_labs = [_lab(pixel) for pixel, _ in sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:5]]
    candidates: list[dict[str, Any]] = []
    for palette_index, color in enumerate(PALETTE):
        candidate_lab = _lab(_rgb(color))
        distances = [_delta_e(candidate_lab, pixel) for pixel in pixel_labs]
        minimum = min(distances)
        edge_minimum = min(distances[index] for index in edge)
        conflict_ratio = sum(distance < REMOVAL_DELTA_E for distance in distances) / len(distances)
        dominant_minimum = min(_delta_e(candidate_lab, pixel) for pixel in dominant_labs)
        eligible = minimum >= minimum_required and edge_minimum >= EDGE_MINIMUM_DELTA_E and conflict_ratio <= MAX_CONFLICT_RATIO
        score = minimum + edge_minimum - conflict_ratio * 100.0 - penalty
        reason = ("measured separation passes every hard safety threshold" if eligible else
                  "reference crop contains pixels too similar to this key color")
        candidates.append({
            "color": color,
            "minimum_delta_e": round(minimum, 4),
            "edge_minimum_delta_e": round(edge_minimum, 4),
            "conflict_ratio": round(conflict_ratio, 6),
            "minimum_required_delta_e": round(minimum_required, 4),
            "dominant_minimum_delta_e": round(dominant_minimum, 4),
            "protected_minimum_delta_e": round(edge_minimum, 4),
            "score": round(score, 4),
            "decision": "eligible" if eligible else "rejected",
            "reason": reason,
            "_palette_index": palette_index,
        })
    candidates.sort(key=lambda item: (-item["score"], item["_palette_index"]))
    selected = next((item for item in candidates if item["decision"] == "eligible"), None)
    for item in candidates:
        item.pop("_palette_index")
    if selected is None:
        return {"status": "no_safe_key_color", "candidates": candidates}
    for item in candidates:
        if item is not selected and item["decision"] == "eligible":
            item["decision"] = "rejected"
            item["reason"] = "safe candidate ranked below the selected color"
    selected["decision"] = "selected"
    selected["reason"] = "largest measured separation from the reference crop among safe candidates"
    return {"status": "selected", "selected_color": selected["color"], "candidates": candidates}
