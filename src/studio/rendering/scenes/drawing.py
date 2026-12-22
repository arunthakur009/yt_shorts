"""Shared Pillow drawing, typography, easing, and background utilities."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Iterable

from PIL import Image, ImageDraw, ImageFont

from studio.schemas import BackgroundSpec

FONT_CANDIDATES_REGULAR: tuple[str, ...] = (
    "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
)

FONT_CANDIDATES_BOLD: tuple[str, ...] = (
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
)


def hex_to_rgb(value: str) -> tuple[int, int, int]:
    """Convert a #RRGGBB hex string to an (R, G, B) tuple."""
    cleaned = value.lstrip("#")
    return (
        int(cleaned[0:2], 16),
        int(cleaned[2:4], 16),
        int(cleaned[4:6], 16),
    )


def lerp_color(
    c1: tuple[int, int, int],
    c2: tuple[int, int, int],
    t: float,
) -> tuple[int, int, int]:
    """Linearly interpolate between two RGB colors."""
    clamped = max(0.0, min(1.0, t))
    return (
        round(c1[0] + (c2[0] - c1[0]) * clamped),
        round(c1[1] + (c2[1] - c1[1]) * clamped),
        round(c1[2] + (c2[2] - c1[2]) * clamped),
    )


def apply_easing(progress: float, easing: str = "ease_in_out") -> float:
    """Apply deterministic easing curve to normalized progress in [0, 1]."""
    t = max(0.0, min(1.0, progress))
    if easing == "linear":
        return t
    if easing == "ease_in":
        return t * t
    if easing == "ease_out":
        return 1.0 - (1.0 - t) * (1.0 - t)
    # ease_in_out
    return 0.5 * (1.0 - math.cos(math.pi * t))


def load_font(size: int, *, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Load a crisp TrueType font at `size`, falling back to Pillow default."""
    candidates = FONT_CANDIDATES_BOLD if bold else FONT_CANDIDATES_REGULAR
    for candidate in candidates:
        if Path(candidate).is_file():
            try:
                return ImageFont.truetype(candidate, size=size)
            except OSError:
                continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def wrap_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_width: int,
) -> list[str]:
    """Word-wrap text to fit within `max_width` pixels."""
    lines: list[str] = []
    for paragraph in text.splitlines():
        words = paragraph.split()
        if not words:
            lines.append("")
            continue
        current = words[0]
        for word in words[1:]:
            candidate = f"{current} {word}"
            bbox = draw.textbbox((0, 0), candidate, font=font)
            if (bbox[2] - bbox[0]) <= max_width:
                current = candidate
            else:
                lines.append(current)
                current = word
        lines.append(current)
    return lines


def build_background(
    width: int,
    height: int,
    bg: BackgroundSpec,
    *,
    accent_grid_alpha: int = 28,
) -> Image.Image:
    """Create a static base background image matching `BackgroundSpec`."""
    c1 = hex_to_rgb(bg.primary_color)
    c2 = hex_to_rgb(bg.secondary_color)
    accent = hex_to_rgb(bg.accent_color)

    if bg.kind == "solid":
        return Image.new("RGB", (width, height), c1)

    if bg.kind == "radial":
        # Render radial gradient at compact resolution and upscale smoothly.
        gw, gh = 180, 320
        img_small = Image.new("RGB", (gw, gh))
        px = img_small.load()
        cx, cy = gw / 2.0, gh * 0.42
        max_dist = math.hypot(cx, cy)
        for y in range(gh):
            for x in range(gw):
                dist = math.hypot(x - cx, y - cy) / max_dist
                px[x, y] = lerp_color(c2, c1, min(1.0, dist * 1.15))
        return img_small.resize((width, height), Image.Resampling.BILINEAR)

    # Vertical gradient (used for both "gradient" and "grid")
    strip = Image.new("RGB", (1, height))
    strip_px = strip.load()
    denom = max(1, height - 1)
    for y in range(height):
        strip_px[0, y] = lerp_color(c1, c2, y / denom)
    base = strip.resize((width, height), Image.Resampling.NEAREST)

    if bg.kind == "grid":
        overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        odraw = ImageDraw.Draw(overlay)
        step = max(32, width // 12)
        grid_col = (*accent, accent_grid_alpha)
        for x in range(0, width, step):
            odraw.line([(x, 0), (x, height)], fill=grid_col, width=1)
        for y in range(0, height, step):
            odraw.line([(0, y), (width, y)], fill=grid_col, width=1)
        base = Image.alpha_composite(base.convert("RGBA"), overlay).convert("RGB")

    return base


def draw_caption_banner(
    image: Image.Image,
    caption_text: str,
    accent_rgb: tuple[int, int, int],
) -> Image.Image:
    """Draw a Shorts-safe bottom caption pill on a copy of `image`."""
    if not caption_text.strip():
        return image

    rgba = image.convert("RGBA")
    overlay = Image.new("RGBA", rgba.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    width, height = rgba.size

    font_size = max(16, round(width * 0.036))
    font = load_font(font_size, bold=True)
    max_text_width = round(width * 0.80)
    lines = wrap_text(draw, caption_text.strip(), font, max_text_width)[:3]

    line_heights = []
    max_line_w = 0
    for line in lines:
        bbox = draw.textbbox((0, 0), line, font=font)
        max_line_w = max(max_line_w, bbox[2] - bbox[0])
        line_heights.append(max(font_size, bbox[3] - bbox[1]))

    pad_x = max(14, round(width * 0.03))
    pad_y = max(10, round(height * 0.012))
    gap = max(4, round(font_size * 0.25))
    box_w = min(width - 2 * pad_x, max_line_w + 2 * pad_x)
    box_h = sum(line_heights) + gap * max(0, len(lines) - 1) + 2 * pad_y

    box_x0 = (width - box_w) // 2
    box_y0 = round(height * 0.82) - box_h // 2
    radius = max(10, round(width * 0.02))
    draw.rounded_rectangle(
        [box_x0, box_y0, box_x0 + box_w, box_y0 + box_h],
        radius=radius,
        fill=(10, 14, 24, 195),
        outline=(*accent_rgb, 180),
        width=max(1, width // 360),
    )

    cursor_y = box_y0 + pad_y
    for line, lh in zip(lines, line_heights):
        bbox = draw.textbbox((0, 0), line, font=font)
        lw = bbox[2] - bbox[0]
        draw.text(((width - lw) // 2, cursor_y), line, font=font, fill=(248, 250, 252, 255))
        cursor_y += lh + gap

    return Image.alpha_composite(rgba, overlay).convert("RGB")


def save_frame_png(image: Image.Image, frames_dir: Path, frame_index: int) -> None:
    """Save a deterministic numbered PNG frame (`frame_000001.png` ...)."""
    frames_dir.mkdir(parents=True, exist_ok=True)
    frame_path = frames_dir / f"frame_{frame_index + 1:06d}.png"
    image.save(frame_path, format="PNG", compress_level=1)


def iter_scene_frame_times(planned_frame_count: int, extra_tail_frames: int, fps: int) -> Iterable[tuple[int, float, float]]:
    """Yield (frame_index, time_seconds, progress_0_to_1) deterministically."""
    total = planned_frame_count + extra_tail_frames
    denom = max(1, planned_frame_count - 1)
    for idx in range(total):
        progress = min(1.0, idx / denom)
        yield idx, idx / fps, progress
