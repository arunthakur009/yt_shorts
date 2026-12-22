---
name: storyboard-design
description: Converts approved Shorts scripts into structured, code-driven Storyboard and SceneSpec definitions.
---

# Storyboard Design Skill

Use this skill when translating a project's `script/` artifacts into `storyboard/storyboard.json` validated by `studio.schemas.Storyboard`.

## Code-Driven Visual Default

Beyond the Unknown Studio defaults to `visual_backend: code_driven` (`1080x1920`, `9:16`, `30` FPS, `30–60s` total duration). Design scenes for programmatic animation, typography, procedural charts, maps, timelines, and vector/shader compositions rather than generic AI video generation.

## Authoring Rules

1. Read the project's `project.yaml` (`studio show <project-id>`) to confirm `video.target_duration`, `video.fps`, `creative.visual_style`, `creative.captions`, and `production.renderer` (`code_driven` or `hyperframes`).
2. Produce sequential `SceneSpec` entries (`order = 1, 2, ...`) with unique `scene_id` values, contiguous `start_time` values (no gaps or overlaps), and durations summing to `total_duration` (within `<= 0.25s` tolerance).
3. Choose supported `scene_type` values (`title_card`, `text_scene`, `image_scene`, `procedural_scene`, `diagram_scene`, `three_scene`), configure `background` (`solid`, `gradient`, `radial`, `grid`) and `transition_in`/`transition_out` (`none`, `fade`, `crossfade`, `slide_left`, `slide_up`, `zoom`), and populate `visual_spec` deterministically (e.g., `eyebrow`/`subtitle` for `title_card`, `body`/`highlights` for `text_scene`, `nodes` for `diagram_scene`, `variant` for `procedural_scene`/`three_scene`).
4. Set `camera_motion` (`static`, `pan`, `zoom_in`, `zoom_out`, `orbit`, `drift`) and `audio_cues` (`narration`, `music`, `sfx`) with accurate offsets. For `image_scene`, register source images in `assets/asset_manifest.json` and reference them in `asset_refs`.
5. Validate `storyboard/storyboard.json` against `studio.schemas.Storyboard`, then test visually with `studio render <project-id> --preview [--renderer code_driven|hyperframes]`.
6. When targeting `hyperframes`, keep `visual_spec` declarative—`HyperFramesSceneAdapter` maps scenes into lint-clean GSAP / Three.js templates using local libraries without editing source assets.
