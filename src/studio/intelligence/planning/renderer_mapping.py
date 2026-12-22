"""Maps storyboard scenes and assets to executable production requirements."""

from __future__ import annotations

from pathlib import Path

from studio.intelligence.models import (
    CreativeStoryboardPlan,
    PlannedAssetItem,
    ProductionRisk,
)
from studio.rendering.assets import AssetResolver
from studio.schemas import SceneType


def analyze_scene_requirements(
    *,
    project_dir: Path,
    storyboard: CreativeStoryboardPlan,
) -> tuple[
    list[PlannedAssetItem],
    list[str],
    list[str],
    list[str],
    dict[str, SceneType],
    list[ProductionRisk],
]:
    """Inspect storyboard scenes and existing project assets to classify requirements."""
    existing_manifest = AssetResolver.load_manifest(project_dir, storyboard.project_id)
    existing_by_key = {a.asset_id: a for a in existing_manifest.assets}
    existing_by_path = {a.relative_path: a for a in existing_manifest.assets}

    required_assets: list[PlannedAssetItem] = []
    reusable_ids: list[str] = []
    imagery_scenes: list[str] = []
    procedural_scenes: list[str] = []
    scene_map: dict[str, SceneType] = {}
    risks: list[ProductionRisk] = []

    for scene in storyboard.scenes:
        scene_map[scene.scene_id] = scene.scene_type
        if scene.scene_type == SceneType.IMAGE_SCENE:
            imagery_scenes.append(scene.scene_id)
            keys = list(scene.asset_refs) or list(scene.asset_requirements) or [f"{scene.scene_id}_image"]
            for key in keys:
                existing = existing_by_key.get(key) or existing_by_path.get(key)
                if existing is not None:
                    reusable_ids.append(existing.asset_id)
                    required_assets.append(
                        PlannedAssetItem(
                            asset_key=key,
                            scene_id=scene.scene_id,
                            kind="image",
                            description=scene.visual_description,
                            reusable_existing_asset_id=existing.asset_id,
                            requires_generation_or_sourcing=False,
                        )
                    )
                else:
                    required_assets.append(
                        PlannedAssetItem(
                            asset_key=key,
                            scene_id=scene.scene_id,
                            kind="image",
                            description=scene.visual_description,
                            reusable_existing_asset_id=None,
                            requires_generation_or_sourcing=True,
                        )
                    )
                    risks.append(
                        ProductionRisk(
                            code="missing_image_asset",
                            severity="medium",
                            description=(
                                f"Scene '{scene.scene_id}' (image_scene) requires sourcing or generating '{key}'."
                            ),
                            mitigation="Supply and register asset in assets/asset_manifest.json before rendering.",
                        )
                    )
        else:
            procedural_scenes.append(scene.scene_id)
            kind = "3d_scene" if scene.scene_type == SceneType.THREE_SCENE else "procedural_graphic"
            required_assets.append(
                PlannedAssetItem(
                    asset_key=f"{scene.scene_id}_{scene.scene_type.value}",
                    scene_id=scene.scene_id,
                    kind=kind,  # type: ignore[arg-type]
                    description=scene.visual_description,
                    requires_generation_or_sourcing=False,
                )
            )
            if scene.scene_type == SceneType.THREE_SCENE:
                risks.append(
                    ProductionRisk(
                        code="cpu_threejs_render_time",
                        severity="low",
                        description=(
                            f"Scene '{scene.scene_id}' uses three_scene (SwiftShader WebGL on CPU)."
                        ),
                        mitigation="Use `studio render --preview` during iteration before final 1080x1920 render.",
                    )
                )

    return required_assets, sorted(set(reusable_ids)), imagery_scenes, procedural_scenes, scene_map, risks
