"""Translates Studio PlannedScene definitions into HyperFrames HTML sub-compositions."""

from __future__ import annotations

import html
import json
import random
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from studio.rendering.assets import ResolvedAsset
from studio.rendering.timeline import PlannedScene
from studio.schemas import BackgroundSpec, SceneType, TransitionSpec, TransitionType

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"


class HyperFramesSceneAdapterError(Exception):
    """Raised when a scene cannot be adapted to a HyperFrames composition."""


@dataclass(frozen=True)
class HyperFramesSceneSpec:
    """Rendered HTML sub-composition and host timing metadata for one scene."""

    scene_id: str
    dom_id: str
    order: int
    start_seconds: float
    duration_seconds: float
    width: int
    height: int
    html_content: str
    uses_three: bool = False


def _sanitize_dom_id(scene_id: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "-", scene_id).strip("-")
    if not cleaned or not cleaned[0].isalpha():
        cleaned = f"s-{cleaned}" if cleaned else "scene"
    return cleaned


def _render_template(template_path: Path, replacements: dict[str, str]) -> str:
    content = template_path.read_text(encoding="utf-8")
    for key, value in replacements.items():
        content = content.replace(f"__{key}__", value)
    return content


def _background_css(bg: BackgroundSpec) -> str:
    if bg.kind == "solid":
        return bg.primary_color
    if bg.kind == "radial":
        return f"radial-gradient(circle at 50% 42%, {bg.secondary_color} 0%, {bg.primary_color} 78%)"
    if bg.kind == "grid":
        return (
            f"linear-gradient(180deg, {bg.primary_color} 0%, {bg.secondary_color} 100%)"
        )
    return f"linear-gradient(180deg, {bg.primary_color} 0%, {bg.secondary_color} 100%)"


def _transition_in_js(sid: str, spec: TransitionSpec, width: int, height: int) -> str:
    if spec.type == TransitionType.NONE or spec.duration <= 0:
        return ""
    dur = f"{spec.duration:.3f}"
    target = f'"#{sid}-stage"'
    if spec.type in (TransitionType.FADE, TransitionType.CROSSFADE):
        return (
            f'tl.fromTo({target}, {{ opacity: 0 }}, '
            f'{{ opacity: 1, duration: {dur}, ease: "power2.out" }}, 0);'
        )
    if spec.type == TransitionType.SLIDE_LEFT:
        return (
            f'tl.fromTo({target}, {{ x: {round(width * 0.25)}, opacity: 0 }}, '
            f'{{ x: 0, opacity: 1, duration: {dur}, ease: "power3.out" }}, 0);'
        )
    if spec.type == TransitionType.SLIDE_UP:
        return (
            f'tl.fromTo({target}, {{ y: {round(height * 0.14)}, opacity: 0 }}, '
            f'{{ y: 0, opacity: 1, duration: {dur}, ease: "power3.out" }}, 0);'
        )
    if spec.type == TransitionType.ZOOM:
        return (
            f'tl.fromTo({target}, {{ scale: 0.9, opacity: 0 }}, '
            f'{{ scale: 1.0, opacity: 1, duration: {dur}, ease: "power2.out" }}, 0);'
        )
    return ""


def _transition_out_js(
    sid: str,
    spec: TransitionSpec,
    scene_duration: float,
    width: int,
    height: int,
) -> str:
    if spec.type == TransitionType.NONE or spec.duration <= 0:
        return ""
    dur_val = min(spec.duration, max(0.05, scene_duration - 0.05))
    start_at = max(0.0, scene_duration - dur_val - 0.02)
    dur = f"{dur_val:.3f}"
    at = f"{start_at:.3f}"
    target = f'"#{sid}-stage"'
    if spec.type in (TransitionType.FADE, TransitionType.CROSSFADE):
        return (
            f'tl.fromTo({target}, {{ opacity: 1 }}, '
            f'{{ opacity: 0, duration: {dur}, immediateRender: false, ease: "power2.in" }}, {at});'
        )
    if spec.type == TransitionType.SLIDE_LEFT:
        return (
            f'tl.fromTo({target}, {{ x: 0, opacity: 1 }}, '
            f'{{ x: -{round(width * 0.25)}, opacity: 0, duration: {dur}, immediateRender: false, ease: "power2.in" }}, {at});'
        )
    if spec.type == TransitionType.SLIDE_UP:
        return (
            f'tl.fromTo({target}, {{ y: 0, opacity: 1 }}, '
            f'{{ y: -{round(height * 0.14)}, opacity: 0, duration: {dur}, immediateRender: false, ease: "power2.in" }}, {at});'
        )
    if spec.type == TransitionType.ZOOM:
        return (
            f'tl.fromTo({target}, {{ scale: 1.0, opacity: 1 }}, '
            f'{{ scale: 1.08, opacity: 0, duration: {dur}, immediateRender: false, ease: "power2.in" }}, {at});'
        )
    return ""


def _build_caption_payload(
    sid: str,
    caption_text: str,
    visual_spec: dict[str, Any],
    default_accent: str,
) -> dict[str, str]:
    """Build synchronized word-highlight caption HTML and timing placeholders."""
    hi_color = str(visual_spec.get("highlight_color") or default_accent)
    raw_hi = visual_spec.get("highlights") or visual_spec.get("highlight_words") or []
    highlights = {str(item).lower().strip(".,!?:;\"'") for item in raw_hi}
    timings = visual_spec.get("caption_timings") or []
    if timings and isinstance(timings[0], dict) and "word" in timings[0]:
        words = [str(item["word"]) for item in timings]
    else:
        words = caption_text.split()

    spans: list[str] = []
    for word in words:
        tokens = {tok.lower().strip(".,!?:;\"'") for tok in word.split()}
        is_hi = "1" if tokens & highlights else "0"
        cls = f"{sid}-cw is-hi" if is_hi == "1" else f"{sid}-cw"
        spans.append(
            f'<span class="{cls}" data-hi="{is_hi}">{html.escape(word)}</span>'
        )

    return {
        "CAPTION_HTML": " ".join(spans),
        "CAPTION_TIMINGS_JSON": json.dumps(timings),
        "HI_COLOR": html.escape(hi_color),
    }


def _build_overlay_payload(
    scene: Any,
    w: int,
    h: int,
    sid: str,
) -> dict[str, str]:
    """Build eyebrow, callout badge, caption, and progress-bar placeholders."""
    vs = scene.visual_spec
    eyebrow = str(vs.get("eyebrow") or "").strip()
    callout = str(vs.get("callout") or "").strip()
    p_start = vs.get("progress_start")
    p_end = vs.get("progress_end")
    has_progress = p_start is not None and p_end is not None

    cap_payload = _build_caption_payload(
        sid=sid,
        caption_text=scene.caption_text.strip(),
        visual_spec=vs,
        default_accent=scene.background.accent_color,
    )
    return {
        **cap_payload,
        "EYEBROW": html.escape(eyebrow),
        "EYEBROW_DISPLAY": "" if eyebrow else "display: none;",
        "EYEBROW_SIZE": str(max(11, round(w * 0.025))),
        "CALLOUT": html.escape(callout),
        "CALLOUT_DISPLAY": "" if callout else "display: none;",
        "CALLOUT_PAD_X": str(max(14, round(w * 0.032))),
        "CALLOUT_PAD_Y": str(max(8, round(h * 0.011))),
        "CALLOUT_SIZE": str(max(13, round(w * 0.030))),
        "CALLOUT_RADIUS": str(max(8, round(w * 0.020))),
        "CALLOUT_BORDER": html.escape(
            str(
                vs.get("callout_border")
                or vs.get("callout_accent")
                or scene.background.accent_color
            )
        ),
        "HAS_PROGRESS": "true" if has_progress else "false",
        "PROGRESS_DISPLAY": "" if has_progress else "display: none;",
        "PROGRESS_START": f"{float(p_start):.2f}" if has_progress else "0.00",
        "PROGRESS_END": f"{float(p_end):.2f}" if has_progress else "0.00",
    }


class HyperFramesSceneAdapter:
    """Adapts Studio SceneSpec / PlannedScene entries into HyperFrames HTML sub-compositions."""

    def __init__(self, templates_dir: Path | None = None) -> None:
        self.templates_dir = templates_dir or TEMPLATES_DIR

    def adapt(
        self,
        *,
        planned: PlannedScene,
        staged_asset_map: dict[str, str],
        three_rel_path: str | None = None,
        resolved_assets: dict[str, ResolvedAsset] | None = None,
    ) -> HyperFramesSceneSpec:
        """Build a HyperFrames HTML template for `planned`."""
        scene = planned.scene
        w, h = planned.width, planned.height
        dur = planned.duration_seconds
        sid = _sanitize_dom_id(scene.scene_id)
        bg_css = _background_css(scene.background)
        accent = scene.background.accent_color
        trans_in = _transition_in_js(sid, scene.transition_in, w, h)
        trans_out = _transition_out_js(sid, scene.transition_out, dur, w, h)

        cap_text = html.escape(scene.caption_text.strip())
        caption_display = "" if cap_text else "display: none;"

        common: dict[str, str] = {
            "SID": sid,
            "SCENE_ID": html.escape(scene.scene_id),
            "WIDTH": str(w),
            "HEIGHT": str(h),
            "START_TIME": f"{planned.start_time_seconds:.4f}",
            "DURATION": f"{dur:.4f}",
            "ACTIVE_DUR": f"{max(0.2, dur - 0.05):.4f}",
            "BG_CSS": bg_css,
            "PRIMARY_COLOR": scene.background.primary_color,
            "SECONDARY_COLOR": scene.background.secondary_color,
            "ACCENT_COLOR": accent,
            "TRANSITION_IN_JS": trans_in,
            "TRANSITION_OUT_JS": trans_out,
            "TITLE": html.escape(scene.title),
            "CAPTION_TEXT": cap_text,
            "CAPTION_DISPLAY": caption_display,
            "TITLE_SIZE": str(max(20, round(w * 0.056))),
            "CAP_SIZE": str(max(13, round(w * 0.032))),
            "CAP_PAD_X": str(max(12, round(w * 0.028))),
            "CAP_PAD_Y": str(max(8, round(h * 0.011))),
            "CAP_RADIUS": str(max(8, round(w * 0.02))),
            **_build_overlay_payload(scene, w, h, sid),
        }

        if scene.scene_type == SceneType.TITLE_CARD:
            title_val = str(scene.visual_spec.get("title") or scene.title)
            subtitle_val = str(scene.visual_spec.get("subtitle") or scene.caption_text or "")
            eyebrow_val = str(scene.visual_spec.get("eyebrow") or "BEYOND THE UNKNOWN")
            html_out = _render_template(
                self.templates_dir / "scenes" / "title_card.html.tmpl",
                {
                    **common,
                    "TITLE": html.escape(title_val),
                    "SUBTITLE": html.escape(subtitle_val),
                    "EYEBROW": html.escape(eyebrow_val),
                    "PAD_X": str(round(w * 0.08)),
                    "PAD_Y": str(round(h * 0.12)),
                    "EYEBROW_SIZE": str(max(11, round(w * 0.025))),
                    "TITLE_SIZE": str(max(24, round(w * 0.072))),
                    "SUB_SIZE": str(max(14, round(w * 0.036))),
                    "RULE_W": str(max(60, round(w * 0.36))),
                    "RULE_H": str(max(3, round(h * 0.004))),
                    "GAP_SM": str(max(8, round(h * 0.012))),
                    "GAP_MD": str(max(12, round(h * 0.02))),
                    "REVEAL_DUR": f"{min(0.45, dur * 0.35):.3f}",
                    "TITLE_DUR": f"{min(0.55, dur * 0.42):.3f}",
                },
            )
            return HyperFramesSceneSpec(
                scene_id=scene.scene_id,
                dom_id=sid,
                order=scene.order,
                start_seconds=planned.start_time_seconds,
                duration_seconds=dur,
                width=w,
                height=h,
                html_content=html_out,
            )

        if scene.scene_type == SceneType.TEXT_SCENE:
            body_text = str(
                scene.visual_spec.get("body")
                or scene.narration_text
                or scene.caption_text
                or scene.title
            )
            highlights = {
                str(item).lower().strip(".,!?:;\"'")
                for item in scene.visual_spec.get("highlights", [])
            }
            word_spans = []
            for word in body_text.split():
                cleaned = word.lower().strip(".,!?:;\"'")
                is_hi = "1" if cleaned in highlights else "0"
                cls = f"{sid}-word is-highlight" if is_hi == "1" else f"{sid}-word"
                word_spans.append(
                    f'<span class="{cls}" data-highlight="{is_hi}">{html.escape(word)}</span>'
                )

            html_out = _render_template(
                self.templates_dir / "scenes" / "text_scene.html.tmpl",
                {
                    **common,
                    "HEADER": html.escape(scene.title),
                    "WORD_SPANS": " ".join(word_spans),
                    "PAD_TOP": str(round(h * 0.14)),
                    "PAD_BOT": str(round(h * 0.12)),
                    "PAD_X": str(round(w * 0.08)),
                    "HDR_SIZE": str(max(12, round(w * 0.026))),
                    "WORD_SIZE": str(max(18, round(w * 0.056))),
                    "WORD_GAP_X": str(max(6, round(w * 0.018))),
                    "WORD_GAP_Y": str(max(6, round(h * 0.01))),
                    "BAR_H": str(max(4, round(h * 0.004))),
                },
            )
            return HyperFramesSceneSpec(
                scene_id=scene.scene_id,
                dom_id=sid,
                order=scene.order,
                start_seconds=planned.start_time_seconds,
                duration_seconds=dur,
                width=w,
                height=h,
                html_content=html_out,
            )

        if scene.scene_type == SceneType.IMAGE_SCENE:
            asset_key = str(scene.visual_spec.get("image_path") or "")
            if not asset_key and scene.asset_refs:
                asset_key = scene.asset_refs[0]
            staged_src = staged_asset_map.get(asset_key)
            if not staged_src:
                raise HyperFramesSceneAdapterError(
                    f"Image scene '{scene.scene_id}' missing staged asset for key '{asset_key}'."
                )

            motion = scene.camera_motion.motion_type
            intensity = scene.camera_motion.intensity
            if motion == "zoom_out":
                kb_from = f"{{ scale: {1.18 + 0.10 * intensity:.3f}, xPercent: 0, yPercent: 0 }}"
                kb_to = f'{{ scale: 1.04, xPercent: 0, yPercent: 0, duration: {dur:.3f}, ease: "none" }}'
            elif motion == "pan":
                shift = round(5 * max(0.3, intensity), 2)
                kb_from = f"{{ scale: 1.18, xPercent: -{shift}, yPercent: 0 }}"
                kb_to = f'{{ scale: 1.18, xPercent: {shift}, yPercent: 0, duration: {dur:.3f}, ease: "none" }}'
            elif motion == "drift":
                kb_from = "{ scale: 1.10, xPercent: -3, yPercent: 2 }"
                kb_to = f'{{ scale: {1.18 + 0.08 * intensity:.3f}, xPercent: 3, yPercent: -2, duration: {dur:.3f}, ease: "sine.inOut" }}'
            else:
                # Default zoom_in Ken Burns
                kb_from = "{ scale: 1.03, xPercent: 0, yPercent: 0 }"
                kb_to = f'{{ scale: {1.14 + 0.12 * intensity:.3f}, xPercent: 0, yPercent: 0, duration: {dur:.3f}, ease: "none" }}'

            html_out = _render_template(
                self.templates_dir / "scenes" / "image_scene.html.tmpl",
                {
                    **common,
                    "IMAGE_SRC": html.escape(staged_src),
                    "KEN_BURNS_FROM": kb_from,
                    "KEN_BURNS_TO": kb_to,
                },
            )
            return HyperFramesSceneSpec(
                scene_id=scene.scene_id,
                dom_id=sid,
                order=scene.order,
                start_seconds=planned.start_time_seconds,
                duration_seconds=dur,
                width=w,
                height=h,
                html_content=html_out,
            )

        if scene.scene_type == SceneType.DIAGRAM_SCENE:
            if str(scene.visual_spec.get("variant") or "") == "custom_svg":
                svg_key = str(
                    scene.visual_spec.get("svg_asset")
                    or scene.visual_spec.get("svg_file")
                    or ""
                )
                if not svg_key and scene.asset_refs:
                    svg_key = scene.asset_refs[0]
                resolved_svg = (resolved_assets or {}).get(svg_key)
                if resolved_svg is None or not resolved_svg.absolute_path.exists():
                    raise HyperFramesSceneAdapterError(
                        f"Diagram SVG scene '{scene.scene_id}' missing resolved asset for '{svg_key}'."
                    )
                svg_inline = resolved_svg.absolute_path.read_text(encoding="utf-8")
                svg_inline = re.sub(r"^<\?xml[^>]*\?>\s*", "", svg_inline.strip())
                has_scanline = bool(scene.visual_spec.get("scanline", False))
                scanline_color = html.escape(
                    str(scene.visual_spec.get("scanline_color") or accent)
                )
                html_out = _render_template(
                    self.templates_dir / "scenes" / "diagram_svg_scene.html.tmpl",
                    {
                        **common,
                        "TITLE": html.escape(
                            str(scene.visual_spec.get("title") or scene.title)
                        ),
                        "PAD_TOP": str(round(h * 0.085)),
                        "PAD_X": str(round(w * 0.07)),
                        "GAP_SM": str(max(8, round(h * 0.012))),
                        "GAP_MD": str(max(14, round(h * 0.022))),
                        "CARD_PAD": str(max(12, round(w * 0.024))),
                        "CARD_RADIUS": str(max(12, round(w * 0.024))),
                        "CARD_BORDER": html.escape(
                            str(
                                scene.visual_spec.get("card_border")
                                or f"{accent}73"
                            )
                        ),
                        "HAS_SCANLINE": "true" if has_scanline else "false",
                        "SCANLINE_DISPLAY": "" if has_scanline else "display: none;",
                        "SCANLINE_COLOR": scanline_color,
                        "SCANLINE_TRAVEL": str(round(w * 0.56)),
                        "SVG_INLINE": svg_inline,
                        "CAP_WORD_SIZE": str(max(15, round(w * 0.036))),
                    },
                )
                return HyperFramesSceneSpec(
                    scene_id=scene.scene_id,
                    dom_id=sid,
                    order=scene.order,
                    start_seconds=planned.start_time_seconds,
                    duration_seconds=dur,
                    width=w,
                    height=h,
                    html_content=html_out,
                )

            raw_nodes: list[Any] = list(
                scene.visual_spec.get("nodes")
                or [
                    {"id": "n1", "label": "Signal"},
                    {"id": "n2", "label": "Analysis"},
                    {"id": "n3", "label": "Discovery"},
                ]
            )
            nodes_html: list[str] = []
            edge_w = max(24, round(w * 0.07))
            edge_h = max(28, round(h * 0.036))
            capped = raw_nodes[:5]
            for idx, item in enumerate(capped):
                label = (
                    str(item.get("label", f"Step {idx + 1}"))
                    if isinstance(item, dict)
                    else str(item)
                )
                nodes_html.append(
                    f'<div class="{sid}-node">{html.escape(label)}</div>'
                )
                if idx < len(capped) - 1:
                    nodes_html.append(
                        f'<svg class="{sid}-edge" viewBox="0 0 24 36" aria-hidden="true">'
                        f'<line class="{sid}-edge-line" x1="12" y1="2" x2="12" y2="30" '
                        f'pathLength="100" stroke="{accent}" stroke-width="3" '
                        f'stroke-dasharray="100 120" stroke-dashoffset="110" stroke-linecap="round" />'
                        f'<polygon points="12,35 6,25 18,25" fill="{accent}" />'
                        f"</svg>"
                    )

            html_out = _render_template(
                self.templates_dir / "scenes" / "diagram_scene.html.tmpl",
                {
                    **common,
                    "NODES_AND_EDGES_HTML": "\n          ".join(nodes_html),
                    "PAD_TOP": str(round(h * 0.12)),
                    "PAD_X": str(round(w * 0.08)),
                    "GAP_LG": str(max(16, round(h * 0.03))),
                    "NODE_PAD_X": str(max(14, round(w * 0.035))),
                    "NODE_PAD_Y": str(max(10, round(h * 0.018))),
                    "NODE_RADIUS": str(max(8, round(w * 0.022))),
                    "NODE_FONT": str(max(14, round(w * 0.036))),
                    "EDGE_W": str(edge_w),
                    "EDGE_H": str(edge_h),
                },
            )
            return HyperFramesSceneSpec(
                scene_id=scene.scene_id,
                dom_id=sid,
                order=scene.order,
                start_seconds=planned.start_time_seconds,
                duration_seconds=dur,
                width=w,
                height=h,
                html_content=html_out,
            )

        if scene.scene_type == SceneType.THREE_SCENE:
            if not three_rel_path:
                raise HyperFramesSceneAdapterError(
                    f"Three.js scene '{scene.scene_id}' requires local Three.js module staging."
                )
            variant = str(scene.visual_spec.get("variant", "orbital"))
            html_out = _render_template(
                self.templates_dir / "scenes" / "three_scene.html.tmpl",
                {
                    **common,
                    "TITLE": html.escape(
                        str(scene.visual_spec.get("title") or scene.title)
                    ),
                    "THREE_SRC": html.escape(three_rel_path),
                    "VARIANT": json.dumps(variant),
                    "CAMERA_MOTION": json.dumps(scene.camera_motion.motion_type),
                    "CAMERA_INTENSITY": f"{scene.camera_motion.intensity:.3f}",
                },
            )
            return HyperFramesSceneSpec(
                scene_id=scene.scene_id,
                dom_id=sid,
                order=scene.order,
                start_seconds=planned.start_time_seconds,
                duration_seconds=dur,
                width=w,
                height=h,
                html_content=html_out,
                uses_three=True,
            )

        # Default: procedural_scene
        seed = int(scene.visual_spec.get("seed", 42))
        particle_count = max(8, min(48, int(scene.visual_spec.get("particles", 24))))
        rng = random.Random(seed)
        particles_svg: list[str] = []
        for _ in range(particle_count):
            px = round(rng.uniform(0.08, 0.92) * w)
            py = round(rng.uniform(0.14, 0.86) * h)
            pr = max(2, round(rng.uniform(0.006, 0.018) * w))
            dx = round(rng.uniform(-0.12, 0.12) * w)
            dy = round(rng.uniform(-0.14, 0.14) * h)
            particles_svg.append(
                f'<circle class="{sid}-pt" cx="{px}" cy="{py}" r="{pr}" '
                f'fill="{accent}" data-dx="{dx}" data-dy="{dy}" />'
            )

        cx = w // 2
        cy = round(h * 0.45)
        r1 = round(w * 0.22)
        r2 = round(w * 0.31)
        r3 = round(w * 0.40)

        html_out = _render_template(
            self.templates_dir / "scenes" / "procedural_scene.html.tmpl",
            {
                **common,
                "GRID_LINE": f"{accent}44",
                "GRID_STEP": str(max(24, w // 12)),
                "CX": str(cx),
                "CY": str(cy),
                "R1": str(r1),
                "R2": str(r2),
                "R3": str(r3),
                "ORBIT_X": str(cx + r2),
                "DOT_R": str(max(5, round(w * 0.02))),
                "PARTICLES_SVG": "\n            ".join(particles_svg),
            },
        )
        return HyperFramesSceneSpec(
            scene_id=scene.scene_id,
            dom_id=sid,
            order=scene.order,
            start_seconds=planned.start_time_seconds,
            duration_seconds=dur,
            width=w,
            height=h,
            html_content=html_out,
        )
