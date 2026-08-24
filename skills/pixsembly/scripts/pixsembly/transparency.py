"""Remove only edge-connected background pixels from generated images."""

from __future__ import annotations

from collections import Counter, deque
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from PIL import Image


class TransparencyError(ValueError):
    """Raised when a transparency operation cannot be completed safely."""


def _rgb_distance(left: tuple[int, int, int], right: tuple[int, int, int]) -> float:
    return sum((left[index] - right[index]) ** 2 for index in range(3)) ** 0.5


def _edge_pixels(image: Image.Image) -> list[tuple[int, int, int]]:
    pixels = image.load()
    points: list[tuple[int, int, int]] = []
    for x in range(image.width):
        points.extend((pixels[x, 0][:3], pixels[x, image.height - 1][:3]))
    for y in range(1, max(1, image.height - 1)):
        points.extend((pixels[0, y][:3], pixels[image.width - 1, y][:3]))
    return points


def _background_color(image: Image.Image, color: tuple[int, int, int] | None) -> tuple[int, int, int]:
    if color is not None:
        if len(color) != 3 or any(not isinstance(component, int) or not 0 <= component <= 255 for component in color):
            raise TransparencyError("background_color must contain three byte values")
        return color
    edges = _edge_pixels(image)
    if not edges:
        raise TransparencyError("image has no pixels")
    # Exact colours are sufficient for flat generated backgrounds and do not
    # blur a white highlight into the subject.
    return Counter(edges).most_common(1)[0][0]


def remove_edge_background(
    image: Image.Image,
    *,
    background_color: tuple[int, int, int] | None = None,
    tolerance: float = 12,
    feather: float = 0,
) -> Image.Image:
    """Return RGBA pixels with connected background removed.

    A pixel is removed only when it is close to the chosen edge colour and is
    reachable from an image edge through other matching pixels.  Matching
    colours enclosed by the subject therefore remain intact.
    """

    if isinstance(image, (str, Path)):
        image = Image.open(image)
    if not isinstance(image, Image.Image) or image.width == 0 or image.height == 0:
        raise TransparencyError("image must contain pixels")
    if tolerance < 0 or feather < 0:
        raise TransparencyError("tolerance and feather must not be negative")
    rgba = image.convert("RGBA")
    rgb = rgba.convert("RGB")
    background = _background_color(rgb, background_color)
    pixels = rgb.load()
    matching: set[tuple[int, int]] = set()
    for y in range(rgb.height):
        for x in range(rgb.width):
            if _rgb_distance(pixels[x, y], background) <= tolerance + feather:
                matching.add((x, y))
    queue: deque[tuple[int, int]] = deque()
    connected: set[tuple[int, int]] = set()
    for x in range(rgb.width):
        queue.extend(((x, 0), (x, rgb.height - 1)))
    for y in range(1, max(1, rgb.height - 1)):
        queue.extend(((0, y), (rgb.width - 1, y)))
    while queue:
        point = queue.popleft()
        if point in connected or point not in matching:
            continue
        connected.add(point)
        x, y = point
        for neighbor in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
            if 0 <= neighbor[0] < rgb.width and 0 <= neighbor[1] < rgb.height:
                queue.append(neighbor)

    output = rgba.copy()
    output_pixels = output.load()
    for x, y in connected:
        distance = _rgb_distance(pixels[x, y], background)
        if distance <= tolerance or feather == 0:
            alpha = 0
        else:
            alpha = round(255 * (distance - tolerance) / feather)
            alpha = max(0, min(255, alpha))
        red, green, blue, original_alpha = output_pixels[x, y]
        output_pixels[x, y] = (red, green, blue, min(original_alpha, alpha))
    return output


def check_transparency(image: Image.Image, *, backgrounds: Iterable[tuple[int, int, int]] | None = None) -> dict[str, Any]:
    """Summarize alpha and background-edge checks for an asset record."""

    rgba = image.convert("RGBA")
    alpha = rgba.getchannel("A")
    bounds = alpha.getbbox()
    checks: dict[str, Any] = {
        "has_transparent_pixels": alpha.getextrema()[0] == 0,
        "has_opaque_pixels": alpha.getextrema()[1] > 0,
        "content_bbox": list(bounds) if bounds else None,
        "backgrounds": [],
    }
    for background in backgrounds or []:
        if len(background) != 3:
            raise TransparencyError("backgrounds must contain RGB triples")
        canvas = Image.new("RGBA", rgba.size, (*background, 255))
        canvas.alpha_composite(rgba)
        checks["backgrounds"].append({
            "color": list(background),
            "visible": canvas.getbbox() is not None,
        })
    return checks


def analyze_edge_residue(
    image: Image.Image,
    *,
    color_tolerance: float = 12,
    alpha_threshold: int = 8,
) -> dict[str, Any]:
    """Measure background-coloured pixels that remain on the image edge.

    The dominant RGB value on the edge is treated as the likely source
    background. A residue is an edge pixel that is both close to that colour
    and still has visible alpha. The result is deliberately serializable so it
    can be written to an evidence file and checked again during delivery.
    """

    if not isinstance(image, Image.Image) or image.width == 0 or image.height == 0:
        raise TransparencyError("image must contain pixels")
    if color_tolerance < 0 or not isinstance(alpha_threshold, int) or not 0 <= alpha_threshold <= 255:
        raise TransparencyError("edge residue thresholds are invalid")
    rgba = image.convert("RGBA")
    pixels = rgba.load()
    points: list[tuple[int, int]] = []
    for x in range(rgba.width):
        points.extend(((x, 0), (x, rgba.height - 1)))
    for y in range(1, max(1, rgba.height - 1)):
        points.extend(((0, y), (rgba.width - 1, y)))
    unique_points = list(dict.fromkeys(points))
    colors = [pixels[x, y][:3] for x, y in unique_points]
    dominant = Counter(colors).most_common(1)[0][0]
    residue_pixels = 0
    for x, y in unique_points:
        red, green, blue, alpha = pixels[x, y]
        if alpha > alpha_threshold and _rgb_distance((red, green, blue), dominant) <= color_tolerance:
            residue_pixels += 1
    return {
        "method": "edge-background-residue-v1",
        "color_tolerance": color_tolerance,
        "alpha_threshold": alpha_threshold,
        "dominant_edge_color": list(dominant),
        "edge_pixel_count": len(unique_points),
        "residue_pixels": residue_pixels,
        "passed": residue_pixels == 0,
    }


prepare_transparent = remove_edge_background
remove_background = remove_edge_background
prepare_image = remove_edge_background


__all__ = [
    "TransparencyError",
    "analyze_edge_residue",
    "check_transparency",
    "prepare_image",
    "prepare_transparent",
    "remove_background",
    "remove_edge_background",
]
