# AGENTS.md — Repository Conventions for Beyond the Unknown Studio

This file defines mandatory conventions and architectural boundaries for coding agents working in this repository.

## 1. Authoritative Product Decisions

- **Product name**: Beyond the Unknown Studio (`studio` CLI).
- **Primary output**: YouTube Shorts (`youtube_short`).
- **Video defaults**: `9:16` aspect ratio, `1080 × 1920` resolution, `30` FPS, `30–60` second duration range.
- **Visual default**: `code_driven` animation and rendering.
- **Core stack**: Python (`>=3.11`, tested on `3.12.3`), Typer, Pydantic v2, PyYAML, SQLite, Pytest.
- **Agent-independent core**: The `studio` CLI, project engine, schemas, SQLite registry, lifecycle machine, and approval gates MUST work with zero LLM or coding-agent dependencies.
- **Publishing policy**: Explicit human approval required for both `final_video` and `metadata` (SHA-256 bound); default visibility is `private`.

## 2. Source of Truth & Persistence

- Project files under `projects/<project-id>/` (`project.yaml`, `project_manifest.json`, `assets/asset_manifest.json`, `approvals/approvals.json`, `brief/original_prompt.txt`) are the source of truth for creative content and artifacts.
- `state/studio.db` (SQLite) is the persistent project registry and lifecycle event index. Always keep disk files and SQLite synchronized through `ProjectEngine`, `LifecycleManager`, and `ProjectRegistry` transactions.
- Never overwrite or alter `creative.original_prompt` or `brief/original_prompt.txt`.

## 3. Repository Structure & Skills

- Domain schemas live in `src/studio/schemas/` using `StrictModel` (`extra="forbid"`).
- Provider protocols live in `src/studio/providers/`, `src/studio/rendering/`, `src/studio/quality/`, and `src/studio/publishing/`. Keep provider interfaces vendor-neutral and replaceable.
- Canonical Agent Skills live in `.agents/skills/` (`SKILL.md` with YAML frontmatter). Skills must reference actual CLI commands and Python modules, never hypothetical behavior.

## 4. Rendering Backends & Stage Boundaries

- Supported rendering backends behind `studio.rendering.Renderer`:
  - `code_driven` (default): Pillow + Three.js + FFmpeg (`studio.rendering.CodeDrivenRenderer`).
  - `hyperframes`: HTML/CSS/GSAP/Three.js compositions rendered via pinned `hyperframes@0.10.63` (`studio.rendering.HyperFramesRenderer`).
- Never modify `storyboard/storyboard.json` or `assets/` when adapting scenes for HyperFrames; write generated HTML/CSS/JS workspaces under `projects/<id>/production/hyperframes/`.
- HyperFrames templates must stay deterministic (no `Date.now()`, unseeded `Math.random()`, network fetches, or infinite repeats), use local `lib/gsap.min.js` / `lib/three.module.js`, and pass `hyperframes lint --json`.
- Do not add fake LLM, TTS, music generation, or YouTube upload stubs before their dedicated stages. Keep provider interfaces clean and replaceable.

## 5. Development & Verification Rules

- Work inside a Python virtual environment (`.venv`); never install packages globally.
- Always run `.venv/bin/pytest` after code or schema changes.
- Preserve existing unrelated files and Git history; never initialize nested Git repos.
