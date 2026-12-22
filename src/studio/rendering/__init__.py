"""Code-driven rendering engine, HyperFrames backend, timeline planning, and assets."""

from studio.rendering.assets import (
    AssetResolutionError,
    AssetResolver,
    MissingAssetError,
    ResolvedAsset,
)
from studio.rendering.base import Renderer, RenderRequest, RenderResult
from studio.rendering.engine import CodeDrivenRenderer, RenderError
from studio.rendering.ffmpeg import FFmpegComposer, FFmpegError
from studio.rendering.hyperframes import (
    HyperFramesError,
    HyperFramesRenderer,
    HyperFramesRuntimeInfo,
    detect_hyperframes_runtime,
    find_chromium_executable,
)
from studio.rendering.timeline import (
    PREVIEW_RESOLUTION,
    PlannedScene,
    TimelineCalculator,
    TimelineError,
    TimelinePlan,
)

SUPPORTED_RENDERERS: tuple[str, ...] = ("code_driven", "hyperframes")


def resolve_renderer(name: str | None = None) -> Renderer:
    """Instantiate a rendering backend by name (defaults to 'code_driven')."""
    selected = (name or "code_driven").strip().lower()
    if selected == "code_driven":
        return CodeDrivenRenderer()
    if selected == "hyperframes":
        return HyperFramesRenderer()
    raise RenderError(
        f"Unsupported renderer '{name}'. Supported renderers: {', '.join(SUPPORTED_RENDERERS)}."
    )


__all__ = [
    "AssetResolutionError",
    "AssetResolver",
    "CodeDrivenRenderer",
    "FFmpegComposer",
    "FFmpegError",
    "HyperFramesError",
    "HyperFramesRenderer",
    "HyperFramesRuntimeInfo",
    "MissingAssetError",
    "PREVIEW_RESOLUTION",
    "PlannedScene",
    "RenderError",
    "RenderRequest",
    "RenderResult",
    "Renderer",
    "ResolvedAsset",
    "SUPPORTED_RENDERERS",
    "TimelineCalculator",
    "TimelineError",
    "TimelinePlan",
    "detect_hyperframes_runtime",
    "find_chromium_executable",
    "resolve_renderer",
]
