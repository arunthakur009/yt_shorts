"""Asset synchronization and local library staging for HyperFrames workspaces."""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path

from studio.rendering.assets import ResolvedAsset

NODE_MODULES_DIR = Path(__file__).resolve().parent.parent / "node" / "node_modules"
GSAP_MIN_JS = NODE_MODULES_DIR / "gsap" / "dist" / "gsap.min.js"
THREE_MODULE_JS = NODE_MODULES_DIR / "three" / "build" / "three.module.js"
THREE_CORE_JS = NODE_MODULES_DIR / "three" / "build" / "three.core.js"


class HyperFramesAssetError(Exception):
    """Raised when required assets or local JS libraries cannot be staged."""


@dataclass(frozen=True)
class StagedHyperFramesAssets:
    """Paths staged inside a project-local HyperFrames workspace."""

    asset_map: dict[str, str]
    gsap_rel_path: str
    three_rel_path: str | None


class HyperFramesAssetSync:
    """Copies verified project assets and local JS libraries into an isolated workspace."""

    @classmethod
    def stage(
        cls,
        *,
        workspace_dir: Path,
        resolved_assets: dict[str, ResolvedAsset],
        include_three: bool = False,
    ) -> StagedHyperFramesAssets:
        """Stage project-local assets and pinned JS runtime libraries read-only."""
        lib_dir = workspace_dir / "lib"
        lib_dir.mkdir(parents=True, exist_ok=True)

        if not GSAP_MIN_JS.is_file():
            raise HyperFramesAssetError(
                f"Local GSAP runtime missing at {GSAP_MIN_JS}. "
                "Run 'npm install --prefix src/studio/rendering/node'."
            )
        shutil.copy2(GSAP_MIN_JS, lib_dir / "gsap.min.js")

        three_rel: str | None = None
        if include_three:
            if not THREE_MODULE_JS.is_file():
                raise HyperFramesAssetError(
                    f"Local Three.js module missing at {THREE_MODULE_JS}. "
                    "Run 'npm install --prefix src/studio/rendering/node'."
                )
            shutil.copy2(THREE_MODULE_JS, lib_dir / "three.module.js")
            if THREE_CORE_JS.is_file():
                shutil.copy2(THREE_CORE_JS, lib_dir / "three.core.js")
            three_rel = "lib/three.module.js"

        asset_map: dict[str, str] = {}
        assets_root = workspace_dir / "assets"
        assets_root.mkdir(parents=True, exist_ok=True)

        for key, asset in resolved_assets.items():
            # Preserve relative path under workspace/assets/ without modifying source
            rel_under_assets = (
                asset.relative_path[len("assets/") :]
                if asset.relative_path.startswith("assets/")
                else asset.relative_path
            )
            dest = (assets_root / rel_under_assets).resolve()
            try:
                dest.relative_to(assets_root.resolve())
            except ValueError as exc:
                raise HyperFramesAssetError(
                    f"Staged asset escapes HyperFrames assets directory: {rel_under_assets}"
                ) from exc
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(asset.absolute_path, dest)
            asset_map[key] = f"assets/{rel_under_assets}"

        return StagedHyperFramesAssets(
            asset_map=asset_map,
            gsap_rel_path="lib/gsap.min.js",
            three_rel_path=three_rel,
        )
