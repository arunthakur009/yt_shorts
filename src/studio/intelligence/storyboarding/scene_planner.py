"""Scene timeline normalization and Stage 2 renderer compatibility helpers."""

from __future__ import annotations

from pathlib import Path, PurePosixPath

from studio.intelligence.models import CreativeStoryboardPlan, PlannedSceneDetail, ScriptPlan
from studio.rendering.timeline import TimelineCalculator
from studio.schemas import SceneType, VideoConfig

SUPPORTED_SCENE_TYPES: tuple[SceneType, ...] = tuple(SceneType)


class StoryboardPlanningError(Exception):
    """Raised when a generated storyboard violates timeline or renderer rules."""


def validate_project_relative_ref(ref: str, *, project_dir: Path | None = None) -> None:
    """Reject empty, absolute, URI, or path-escaping references in storyboard plans."""
    cleaned = ref.strip()
    if not cleaned:
        raise StoryboardPlanningError("Storyboard asset reference cannot be blank.")
    if "://" in cleaned or cleaned.startswith(("/", "\\")) or ":" in cleaned.split("/", 1)[0]:
        raise StoryboardPlanningError(
            f"Storyboard asset reference must be a relative project path, got '{ref}'."
        )
    parts = PurePosixPath(cleaned.replace("\\", "/")).parts
    if ".." in parts:
        raise StoryboardPlanningError(
            f"Storyboard asset reference cannot traverse parent directories: '{ref}'."
        )
    if project_dir is not None:
        resolved_root = project_dir.resolve()
        resolved_target = (resolved_root / cleaned).resolve()
        try:
            resolved_target.relative_to(resolved_root)
        except ValueError as exc:
            raise StoryboardPlanningError(
                f"Storyboard asset reference escapes project workspace: '{ref}'."
            ) from exc


def normalize_and_validate_storyboard(
    *,
    plan: CreativeStoryboardPlan,
    script: ScriptPlan,
    video_config: VideoConfig,
    project_dir: Path | None = None,
) -> CreativeStoryboardPlan:
    """Normalize contiguous start times and verify Stage 2 TimelineCalculator compatibility."""
    ordered = sorted(plan.scenes, key=lambda s: s.order)
    if not ordered:
        raise StoryboardPlanningError("Storyboard must contain at least one scene.")

    cursor = 0.0
    fixed_scenes: list[PlannedSceneDetail] = []
    for idx, scene in enumerate(ordered, start=1):
        for ref in scene.asset_refs:
            validate_project_relative_ref(ref, project_dir=project_dir)
        image_path = scene.visual_spec.get("image_path")
        if isinstance(image_path, str) and image_path.strip():
            validate_project_relative_ref(image_path, project_dir=project_dir)
        dur = round(float(scene.duration), 3)
        if dur <= 0:
            raise StoryboardPlanningError(f"Scene '{scene.scene_id}' has non-positive duration {dur}.")
        # Clamp transitions so combined duration never exceeds scene duration
        t_in = scene.transition_in
        t_out = scene.transition_out
        if t_in.duration + t_out.duration > dur:
            scale = (dur * 0.8) / max(0.01, t_in.duration + t_out.duration)
            t_in = t_in.model_copy(update={"duration": round(t_in.duration * scale, 2)})
            t_out = t_out.model_copy(update={"duration": round(t_out.duration * scale, 2)})

        fixed_scenes.append(
            scene.model_copy(
                update={
                    "order": idx,
                    "start_time": round(cursor, 3),
                    "duration": dur,
                    "transition_in": t_in,
                    "transition_out": t_out,
                }
            )
        )
        cursor += dur

    target_dur = round(float(plan.total_duration), 3)
    diff = round(target_dur - cursor, 3)
    if abs(diff) > 0.5:
        raise StoryboardPlanningError(
            f"Scene durations sum to {cursor:.2f}s, diverging from target {target_dur:.2f}s."
        )
    if abs(diff) > 1e-4:
        last = fixed_scenes[-1]
        adjusted_dur = round(last.duration + diff, 3)
        if adjusted_dur <= 0.2:
            raise StoryboardPlanningError("Final scene duration collapsed after adjustment.")
        fixed_scenes[-1] = last.model_copy(update={"duration": adjusted_dur})

    normalized = plan.model_copy(
        update={
            "total_duration": target_dur,
            "scenes": fixed_scenes,
        }
    )
    stage2_sb = normalized.to_stage2_storyboard()
    # Verify Stage 2 TimelineCalculator accepts every scene_type and transition
    TimelineCalculator.build(stage2_sb, video_config)

    # Verify script segment scene references align if present
    valid_scene_ids = {s.scene_id for s in fixed_scenes}
    missing_refs = [
        seg.scene_id
        for seg in script.segments
        if seg.scene_id is not None and seg.scene_id not in valid_scene_ids
    ]
    if missing_refs:
        raise StoryboardPlanningError(
            f"Script references scene_id(s) absent from storyboard: {sorted(set(missing_refs))}"
        )

    return normalized
