"""Pure-Python Pillow scene renderers for code-driven vertical Shorts."""

from __future__ import annotations

import math
import random
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageOps

from studio.rendering.assets import ResolvedAsset
from studio.rendering.scenes.base import SceneRenderError
from studio.rendering.scenes.drawing import (
    apply_easing,
    build_background,
    draw_caption_banner,
    hex_to_rgb,
    iter_scene_frame_times,
    lerp_color,
    load_font,
    save_frame_png,
    wrap_text,
)
from studio.rendering.timeline import PlannedScene


class TitleCardSceneRenderer:
    """Cinematic title and subtitle reveal card."""

    def render_frames(
        self,
        *,
        planned: PlannedScene,
        assets: dict[str, ResolvedAsset],
        frames_dir: Path,
    ) -> int:
        scene = planned.scene
        w, h = planned.width, planned.height
        base_bg = build_background(w, h, scene.background)
        accent = hex_to_rgb(scene.background.accent_color)

        title_text = str(scene.visual_spec.get("title") or scene.title)
        subtitle_text = str(scene.visual_spec.get("subtitle") or scene.caption_text or "")
        eyebrow_text = str(scene.visual_spec.get("eyebrow") or "BEYOND THE UNKNOWN")

        title_font = load_font(max(24, round(w * 0.068)), bold=True)
        sub_font = load_font(max(16, round(w * 0.036)), bold=False)
        eyebrow_font = load_font(max(12, round(w * 0.025)), bold=True)

        count = 0
        for idx, _t, raw_p in iter_scene_frame_times(
            planned.frame_count, planned.extra_tail_frames, planned.fps
        ):
            p = apply_easing(min(1.0, raw_p * 1.6), scene.camera_motion.easing)
            frame = base_bg.copy().convert("RGBA")
            overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            draw = ImageDraw.Draw(overlay)

            # Subtle animated top/bottom accent bar
            bar_w = round(w * 0.45 * p)
            bar_y = round(h * 0.37)
            draw.rectangle(
                [(w - bar_w) // 2, bar_y, (w + bar_w) // 2, bar_y + max(3, h // 320)],
                fill=(*accent, round(240 * p)),
            )

            # Eyebrow label
            alpha = round(255 * p)
            eb_bbox = draw.textbbox((0, 0), eyebrow_text, font=eyebrow_font)
            eb_w = eb_bbox[2] - eb_bbox[0]
            draw.text(
                ((w - eb_w) // 2, round(h * 0.32 - (1.0 - p) * h * 0.02)),
                eyebrow_text,
                font=eyebrow_font,
                fill=(*accent, alpha),
            )

            # Title lines
            title_lines = wrap_text(draw, title_text, title_font, round(w * 0.84))
            y_cursor = round(h * 0.42 + (1.0 - p) * h * 0.03)
            for line in title_lines:
                bbox = draw.textbbox((0, 0), line, font=title_font)
                lw = bbox[2] - bbox[0]
                lh = max(round(w * 0.075), bbox[3] - bbox[1])
                draw.text(((w - lw) // 2, y_cursor), line, font=title_font, fill=(248, 250, 252, alpha))
                y_cursor += lh + max(8, round(h * 0.01))

            # Subtitle lines
            if subtitle_text:
                sub_p = apply_easing(max(0.0, min(1.0, (raw_p - 0.18) * 1.8)), "ease_out")
                sub_alpha = round(235 * sub_p)
                sub_lines = wrap_text(draw, subtitle_text, sub_font, round(w * 0.80))
                y_cursor += max(12, round(h * 0.018))
                for line in sub_lines:
                    bbox = draw.textbbox((0, 0), line, font=sub_font)
                    lw = bbox[2] - bbox[0]
                    lh = max(round(w * 0.042), bbox[3] - bbox[1])
                    draw.text(
                        ((w - lw) // 2, y_cursor),
                        line,
                        font=sub_font,
                        fill=(203, 213, 225, sub_alpha),
                    )
                    y_cursor += lh + max(6, round(h * 0.008))

            composed = Image.alpha_composite(frame, overlay).convert("RGB")
            save_frame_png(composed, frames_dir, idx)
            count += 1
        return count


class TextSceneRenderer:
    """Animated kinetic typography scene with highlighted phrases."""

    def render_frames(
        self,
        *,
        planned: PlannedScene,
        assets: dict[str, ResolvedAsset],
        frames_dir: Path,
    ) -> int:
        scene = planned.scene
        w, h = planned.width, planned.height
        base_bg = build_background(w, h, scene.background)
        accent = hex_to_rgb(scene.background.accent_color)

        body_text = str(
            scene.visual_spec.get("body")
            or scene.narration_text
            or scene.caption_text
            or scene.title
        )
        highlights = {
            str(item).lower().strip(".,!?:;")
            for item in scene.visual_spec.get("highlights", [])
        }
        words = body_text.split()
        font = load_font(max(20, round(w * 0.056)), bold=True)
        header_font = load_font(max(13, round(w * 0.026)), bold=True)

        # Precompute word layout
        probe = ImageDraw.Draw(base_bg)
        max_line_w = round(w * 0.82)
        space_w = max(8, round(w * 0.015))
        lines: list[list[tuple[str, int, int]]] = []
        current_line: list[tuple[str, int, int]] = []
        current_w = 0
        for word in words:
            bbox = probe.textbbox((0, 0), word, font=font)
            ww = bbox[2] - bbox[0]
            wh = max(round(w * 0.064), bbox[3] - bbox[1])
            added = ww if not current_line else ww + space_w
            if current_line and current_w + added > max_line_w:
                lines.append(current_line)
                current_line = [(word, ww, wh)]
                current_w = ww
            else:
                current_line.append((word, ww, wh))
                current_w += added
        if current_line:
            lines.append(current_line)

        line_h = max(round(w * 0.075), max((wh for ln in lines for _, _, wh in ln), default=30))
        total_text_h = len(lines) * (line_h + max(8, round(h * 0.01)))
        start_y = max(round(h * 0.20), (h - total_text_h) // 2)

        count = 0
        total_words = max(1, len(words))
        for idx, _t, raw_p in iter_scene_frame_times(
            planned.frame_count, planned.extra_tail_frames, planned.fps
        ):
            frame = base_bg.copy()
            draw = ImageDraw.Draw(frame)

            # Header label
            hdr = scene.title.upper()
            hb = draw.textbbox((0, 0), hdr, font=header_font)
            draw.text(((w - (hb[2] - hb[0])) // 2, round(h * 0.14)), hdr, font=header_font, fill=accent)

            active_word_limit = max(1, math.ceil(raw_p * total_words * 1.15))
            word_idx = 0
            y = start_y
            for line in lines:
                line_w = sum(ww for _, ww, _ in line) + space_w * max(0, len(line) - 1)
                x = (w - line_w) // 2
                for word, ww, _ in line:
                    cleaned = word.lower().strip(".,!?:;\"'")
                    is_revealed = word_idx < active_word_limit
                    is_current = word_idx == active_word_limit - 1
                    is_highlight = cleaned in highlights
                    if not is_revealed:
                        color = (71, 85, 105)
                    elif is_current or is_highlight:
                        color = accent
                    else:
                        color = (248, 250, 252)
                    draw.text((x, y), word, font=font, fill=color)
                    x += ww + space_w
                    word_idx += 1
                y += line_h + max(8, round(h * 0.01))

            # Progress bar
            bar_margin = round(w * 0.12)
            bar_y = round(h * 0.88)
            bar_full = w - 2 * bar_margin
            draw.rectangle([bar_margin, bar_y, bar_margin + bar_full, bar_y + 4], fill=(30, 41, 59))
            draw.rectangle(
                [bar_margin, bar_y, bar_margin + round(bar_full * raw_p), bar_y + 4],
                fill=accent,
            )

            save_frame_png(frame, frames_dir, idx)
            count += 1
        return count


class ImageSceneRenderer:
    """Renders verified project images with pan, zoom, and parallax motion."""

    def render_frames(
        self,
        *,
        planned: PlannedScene,
        assets: dict[str, ResolvedAsset],
        frames_dir: Path,
    ) -> int:
        scene = planned.scene
        w, h = planned.width, planned.height
        accent = hex_to_rgb(scene.background.accent_color)

        asset_key = str(scene.visual_spec.get("image_path") or "")
        if not asset_key and scene.asset_refs:
            asset_key = scene.asset_refs[0]
        resolved = assets.get(asset_key)
        if resolved is None:
            raise SceneRenderError(
                f"Image asset '{asset_key}' not resolved for scene '{scene.scene_id}'."
            )

        with Image.open(resolved.absolute_path) as src_raw:
            src_img = ImageOps.exif_transpose(src_raw).convert("RGB")

        motion = scene.camera_motion.motion_type
        intensity = scene.camera_motion.intensity
        easing = scene.camera_motion.easing

        # Pre-fit image larger than target frame to support smooth zoom & pan
        overscan = 1.25 + 0.25 * intensity
        target_ratio = w / h
        src_ratio = src_img.width / max(1, src_img.height)
        if src_ratio >= target_ratio:
            scaled_h = round(h * overscan)
            scaled_w = round(scaled_h * src_ratio)
        else:
            scaled_w = round(w * overscan)
            scaled_h = round(scaled_w / max(1e-6, src_ratio))
        canvas_img = src_img.resize((max(w + 4, scaled_w), max(h + 4, scaled_h)), Image.Resampling.LANCZOS)

        count = 0
        for idx, _t, raw_p in iter_scene_frame_times(
            planned.frame_count, planned.extra_tail_frames, planned.fps
        ):
            p = apply_easing(raw_p, easing)
            zoom = 1.0
            pan_x = 0.5
            pan_y = 0.5

            if motion == "zoom_in":
                zoom = 1.0 + 0.16 * intensity * p
            elif motion == "zoom_out":
                zoom = 1.0 + 0.16 * intensity * (1.0 - p)
            elif motion == "pan":
                zoom = 1.08
                pan_x = 0.2 + 0.6 * p
            elif motion == "drift":
                zoom = 1.06 + 0.08 * intensity * p
                pan_x = 0.35 + 0.3 * p
                pan_y = 0.4 + 0.2 * math.sin(math.pi * p)

            crop_w = min(canvas_img.width, max(w, round(canvas_img.width / zoom)))
            crop_h = min(canvas_img.height, max(h, round(crop_w / target_ratio)))
            if crop_h > canvas_img.height:
                crop_h = canvas_img.height
                crop_w = min(canvas_img.width, round(crop_h * target_ratio))

            avail_x = max(0, canvas_img.width - crop_w)
            avail_y = max(0, canvas_img.height - crop_h)
            x0 = round(avail_x * pan_x)
            y0 = round(avail_y * pan_y)
            cropped = canvas_img.crop((x0, y0, x0 + crop_w, y0 + crop_h))
            frame = cropped.resize((w, h), Image.Resampling.LANCZOS)

            if scene.caption_text.strip():
                frame = draw_caption_banner(frame, scene.caption_text, accent)

            save_frame_png(frame, frames_dir, idx)
            count += 1
        return count


class ProceduralSceneRenderer:
    """Deterministic geometric, particle, orbital, and waveform scene generator."""

    def render_frames(
        self,
        *,
        planned: PlannedScene,
        assets: dict[str, ResolvedAsset],
        frames_dir: Path,
    ) -> int:
        scene = planned.scene
        w, h = planned.width, planned.height
        base_bg = build_background(w, h, scene.background)
        accent = hex_to_rgb(scene.background.accent_color)
        secondary = hex_to_rgb(scene.background.secondary_color)

        seed = int(scene.visual_spec.get("seed", 42))
        variant = str(scene.visual_spec.get("variant", "constellation"))
        particle_count = int(scene.visual_spec.get("particles", 28))
        rng = random.Random(seed)
        particles = [
            (
                rng.uniform(0.08, 0.92),
                rng.uniform(0.12, 0.85),
                rng.uniform(-0.15, 0.15),
                rng.uniform(-0.18, 0.18),
                rng.uniform(0.008, 0.024),
            )
            for _ in range(max(6, min(80, particle_count)))
        ]
        label_font = load_font(max(18, round(w * 0.044)), bold=True)

        count = 0
        for idx, t, raw_p in iter_scene_frame_times(
            planned.frame_count, planned.extra_tail_frames, planned.fps
        ):
            frame = base_bg.copy()
            draw = ImageDraw.Draw(frame)
            cx, cy = w // 2, round(h * 0.44)

            if variant == "waveform":
                bars = 24
                bar_w = max(4, round(w * 0.018))
                gap = max(4, round(w * 0.014))
                total_w = bars * bar_w + (bars - 1) * gap
                start_x = (w - total_w) // 2
                for b in range(bars):
                    amp = 0.25 + 0.75 * abs(math.sin(t * 3.2 + b * 0.45))
                    bh = round(h * 0.24 * amp)
                    bx = start_x + b * (bar_w + gap)
                    col = lerp_color(secondary, accent, amp)
                    draw.rounded_rectangle(
                        [bx, cy - bh // 2, bx + bar_w, cy + bh // 2],
                        radius=bar_w // 2,
                        fill=col,
                    )
            else:
                # Orbital / constellation rings
                for ring_i in range(1, 4):
                    radius = round(w * (0.14 + 0.10 * ring_i))
                    pulse = round(math.sin(t * 2.0 + ring_i) * w * 0.01)
                    r = max(10, radius + pulse)
                    draw.ellipse(
                        [cx - r, cy - r, cx + r, cy + r],
                        outline=lerp_color(secondary, accent, 0.35 + 0.2 * ring_i),
                        width=max(1, w // 360),
                    )
                # Orbiting marker
                angle = t * 1.4
                orb_r = round(w * 0.34)
                ox = cx + round(math.cos(angle) * orb_r)
                oy = cy + round(math.sin(angle) * orb_r)
                dot_r = max(5, round(w * 0.02))
                draw.ellipse([ox - dot_r, oy - dot_r, ox + dot_r, oy + dot_r], fill=accent)

            # Drifting deterministic particles
            pts: list[tuple[int, int]] = []
            for px0, py0, vx, vy, pr_frac in particles:
                px = ((px0 + vx * t) % 1.0) * w
                py = ((py0 + vy * t) % 1.0) * h
                pr = max(2, round(w * pr_frac))
                pts.append((round(px), round(py)))
                draw.ellipse([px - pr, py - pr, px + pr, py + pr], fill=accent)

            if variant == "constellation":
                thresh = w * 0.24
                for i in range(len(pts)):
                    for j in range(i + 1, min(i + 5, len(pts))):
                        dist = math.hypot(pts[i][0] - pts[j][0], pts[i][1] - pts[j][1])
                        if dist <= thresh:
                            draw.line([pts[i], pts[j]], fill=lerp_color(secondary, accent, 0.5), width=1)

            # Scene title header
            tb = draw.textbbox((0, 0), scene.title, font=label_font)
            draw.text(
                ((w - (tb[2] - tb[0])) // 2, round(h * 0.12)),
                scene.title,
                font=label_font,
                fill=(248, 250, 252),
            )
            if scene.caption_text.strip():
                frame = draw_caption_banner(frame, scene.caption_text, accent)

            save_frame_png(frame, frames_dir, idx)
            count += 1
        return count


class DiagramSceneRenderer:
    """Declarative nodes, labels, and directional arrows diagram scene."""

    def render_frames(
        self,
        *,
        planned: PlannedScene,
        assets: dict[str, ResolvedAsset],
        frames_dir: Path,
    ) -> int:
        scene = planned.scene
        w, h = planned.width, planned.height
        base_bg = build_background(w, h, scene.background)
        accent = hex_to_rgb(scene.background.accent_color)

        raw_nodes: list[Any] = list(
            scene.visual_spec.get("nodes")
            or [
                {"id": "n1", "label": "Signal"},
                {"id": "n2", "label": "Analysis"},
                {"id": "n3", "label": "Discovery"},
            ]
        )
        nodes: list[dict[str, str]] = []
        for idx, item in enumerate(raw_nodes[:5]):
            if isinstance(item, dict):
                nodes.append(
                    {
                        "id": str(item.get("id", f"n{idx + 1}")),
                        "label": str(item.get("label", f"Step {idx + 1}")),
                    }
                )
            else:
                nodes.append({"id": f"n{idx + 1}", "label": str(item)})

        title_font = load_font(max(18, round(w * 0.048)), bold=True)
        node_font = load_font(max(14, round(w * 0.036)), bold=True)

        box_w = round(w * 0.68)
        box_h = max(44, round(h * 0.085))
        top_y = round(h * 0.24)
        step_y = round(h * 0.14) if len(nodes) <= 4 else round(h * 0.11)

        count = 0
        for idx, _t, raw_p in iter_scene_frame_times(
            planned.frame_count, planned.extra_tail_frames, planned.fps
        ):
            frame = base_bg.copy()
            draw = ImageDraw.Draw(frame)

            tb = draw.textbbox((0, 0), scene.title, font=title_font)
            draw.text(
                ((w - (tb[2] - tb[0])) // 2, round(h * 0.12)),
                scene.title,
                font=title_font,
                fill=(248, 250, 252),
            )

            revealed_count = max(1, math.ceil(raw_p * len(nodes) * 1.15))
            box_x0 = (w - box_w) // 2
            box_x1 = box_x0 + box_w

            for n_idx, node in enumerate(nodes):
                y0 = top_y + n_idx * step_y
                y1 = y0 + box_h
                active = n_idx < revealed_count
                is_focus = n_idx == min(len(nodes) - 1, revealed_count - 1)

                fill_col = (24, 38, 68) if active else (15, 23, 42)
                outline_col = accent if is_focus else ((148, 163, 184) if active else (51, 65, 85))
                draw.rounded_rectangle(
                    [box_x0, y0, box_x1, y1],
                    radius=max(8, round(w * 0.02)),
                    fill=fill_col,
                    outline=outline_col,
                    width=max(2, w // 240),
                )

                label = node["label"]
                lb = draw.textbbox((0, 0), label, font=node_font)
                lw = lb[2] - lb[0]
                lh = lb[3] - lb[1]
                draw.text(
                    ((w - lw) // 2, y0 + (box_h - lh) // 2),
                    label,
                    font=node_font,
                    fill=(248, 250, 252) if active else (100, 116, 139),
                )

                # Connector arrow to next node
                if n_idx < len(nodes) - 1:
                    next_y0 = top_y + (n_idx + 1) * step_y
                    arrow_col = accent if (n_idx + 1) < revealed_count else (71, 85, 105)
                    mid_x = w // 2
                    draw.line([(mid_x, y1 + 2), (mid_x, next_y0 - 4)], fill=arrow_col, width=max(2, w // 280))
                    ah = max(6, round(w * 0.018))
                    draw.polygon(
                        [
                            (mid_x, next_y0 - 2),
                            (mid_x - ah, next_y0 - ah - 4),
                            (mid_x + ah, next_y0 - ah - 4),
                        ],
                        fill=arrow_col,
                    )

            if scene.caption_text.strip():
                frame = draw_caption_banner(frame, scene.caption_text, accent)

            save_frame_png(frame, frames_dir, idx)
            count += 1
        return count
