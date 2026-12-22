"""Modular scene renderer registry mapping SceneType -> SceneRenderer."""

from __future__ import annotations

from studio.rendering.scenes.base import SceneRenderer, SceneRenderError
from studio.rendering.scenes.pillow_scenes import (
    DiagramSceneRenderer,
    ImageSceneRenderer,
    ProceduralSceneRenderer,
    TextSceneRenderer,
    TitleCardSceneRenderer,
)
from studio.rendering.scenes.three_scene import ThreeSceneRenderer
from studio.schemas import SceneType

DEFAULT_SCENE_RENDERERS: dict[SceneType, SceneRenderer] = {
    SceneType.TITLE_CARD: TitleCardSceneRenderer(),
    SceneType.TEXT_SCENE: TextSceneRenderer(),
    SceneType.IMAGE_SCENE: ImageSceneRenderer(),
    SceneType.PROCEDURAL_SCENE: ProceduralSceneRenderer(),
    SceneType.DIAGRAM_SCENE: DiagramSceneRenderer(),
    SceneType.THREE_SCENE: ThreeSceneRenderer(),
}


def resolve_scene_renderer(
    scene_type: SceneType,
    registry: dict[SceneType, SceneRenderer] | None = None,
) -> SceneRenderer:
    """Resolve the SceneRenderer implementation for `scene_type`."""
    mapping = registry or DEFAULT_SCENE_RENDERERS
    renderer = mapping.get(scene_type)
    if renderer is None:
        raise SceneRenderError(f"No scene renderer registered for type '{scene_type.value}'.")
    return renderer


__all__ = [
    "DEFAULT_SCENE_RENDERERS",
    "DiagramSceneRenderer",
    "ImageSceneRenderer",
    "ProceduralSceneRenderer",
    "SceneRenderError",
    "SceneRenderer",
    "TextSceneRenderer",
    "ThreeSceneRenderer",
    "TitleCardSceneRenderer",
    "resolve_scene_renderer",
]
