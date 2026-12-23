---
name: video-production
description: End-to-end production lifecycle and agent interaction rules for Beyond the Unknown Studio.
---

# Video Production Skill

Use this skill when coordinating or advancing a YouTube Short through Beyond the Unknown Studio.

## Authoritative Production Sequence

Projects move strictly through these lifecycle stages:

`draft -> research -> script -> storyboard -> assets -> production -> audio_generation -> rendering -> quality_check -> review -> approved -> published`

- Default format: `youtube_short` (`9:16`, `1080x1920`, `30` FPS, `30-60` seconds).
- Supported visual backends: `code_driven` (default) or `hyperframes`.
- Audio & narration: `studio audio generate <id> --script-file narration.json`, `studio audio mix <id>`, and `studio render <id> --with-audio`.
- Delivery: production normally ends at `review`. The user collects the video from `renders/` and captions from `audio/subtitles/`, and uploads them manually. `approved` and `published` are used only by the optional YouTube add-on.

## How Agents Interact with the Studio

Do not invent files outside the project schema or skip lifecycle steps. Always use the implemented CLI and Python engine (`studio.project.ProjectEngine`, `studio.lifecycle.LifecycleManager`):

1. Verify environment readiness with `studio doctor [--json]`.
2. Initialize a project with `studio create "<prompt>" --json` (agent-assisted mode via `creative-intelligence` skill) or run standalone unattended planning with `studio create-from-prompt "<prompt>"` (requires optional `OPENROUTER_API_KEY`).
3. Inspect state before acting with `studio show <project-id> --json`, `studio status <project-id> --json`, and `studio inspect-creative <project-id> --json`.
4. Store stage outputs in the project's canonical directories (`research/`, `script/`, `storyboard/`, `assets/`, `production/`, `renders/`, `quality/`, `publishing/`).
5. Advance lifecycle stages only via `LifecycleManager.transition()`, which verifies completion evidence on disk before updating `project.yaml`, `project_manifest.json`, and SQLite.
6. Finish by telling the user where the finished files are. Do not start YouTube setup or uploads unprompted. If the user asks for the optional add-on (`docs/youtube-upload.md`), **never** bypass `ApprovalManager` or run `approve` / `upload` / `publish` / `schedule` without explicit human authorization (`private` by default; separate approvals for `public`, `unlisted`, or `schedule`).
7. Run `studio validate <project-id>` after modifying any project artifact.
