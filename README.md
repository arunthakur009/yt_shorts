# Beyond the Unknown Studio

**Beyond the Unknown Studio** is a prompt-driven, code-first YouTube Shorts production engine built in Python.

- **Stage 1**: Agent-independent project foundation (`studio` CLI, strict Pydantic schemas, SQLite registry, lifecycle state machine, SHA-256-bound approvals).
- **Stage 2 / 2.1**: Deterministic video rendering (`code_driven` Pillow + Three.js + FFmpeg, plus optional `hyperframes@0.10.63` HTML/CSS/GSAP/Three.js backend) and FFprobe QA.
- **Stage 3**: Modular **Audio & Narration Engine** (Edge TTS primary provider, optional local CPU Kokoro ONNX provider, segment-level SHA-256 caching, SRT/WebVTT/JSON subtitles, project-local music/SFX library, FFmpeg audio mixing + ducking + loudnorm, `AudioQualityAuditor`, and `-c:v copy` audiovisual muxing).
- **Stage 4 / 4.1**: **Coding-Agent-First Creative Intelligence Engine** supporting both **agent-assisted production** (`studio create` + `studio creative research/budget/commit` + `--json` outputs, requiring zero LLM API keys) and optional **standalone LLM production** (`studio create-from-prompt` with optional OpenRouter + Tavily/Brave search), complete with evidence verification, voice-timed budgets, Stage-2 storyboard validation, `ProductionPlanner`, artifact versioning, and selective dependency invalidation.

---

## Creative Intelligence Engine (Stage 4 / 4.1)

Beyond the Unknown Studio separates three distinct roles:
1. **Development Agent**: Builds, tests, and maintains the codebase.
2. **Creative Production Operator (Coding-Agent-First)**: Drives the deterministic studio CLI (`--json` mode) to research topics, respect voice timing budgets, author validated `CreativeBriefSpec` / `ResearchReport` / `ScriptPlan` / `CreativeStoryboardPlan` JSON files, commit via `studio creative commit`, and stop at `storyboard` for human review—without needing `OPENROUTER_API_KEY`.
3. **Independent Standalone Runtime**: Runs without any coding agent installed—via manual CLI workflows or optional OpenRouter execution (`studio create-from-prompt`).

```text
User Prompt
    │
    ├──[Agent-Assisted (Default, Zero LLM API Key)]──▶ studio create --json
    │       ──▶ studio creative research (Tavily/Brave)
    │       ──▶ studio creative budget (WordBudget)
    │       ──▶ Agent authors brief/research/script/storyboard JSON
    │       ──▶ studio creative commit (verify, validate TimelineCalculator, ProductionPlanner)
    │
    └──[Standalone LLM Mode (Optional OpenRouter)]───▶ studio create-from-prompt
    │
    ▼
Human Review Gate (Paused at lifecycle stage: storyboard)
```

### Configuration (Optional External Providers)

- **No LLM API key is required** when operating via a coding agent or authoring project artifacts manually.
- Optional environment variables for external search or unattended LLM generation (never saved in project files or logs):

```bash
export OPENROUTER_API_KEY="sk-or-..."   # Optional: only for standalone 'studio create-from-prompt'
export TAVILY_API_KEY="tvly-..."        # Optional web search provider (or BRAVE_API_KEY)
```

Pass `--no-research` when running standalone without search credentials. Check readiness anytime via `studio doctor` (or `studio doctor --json`).

### Agent-Assisted CLI Workflow (Zero LLM API Key)

```bash
# 1. Initialize project cleanly
studio create "Create a mysterious documentary Short about unexplained signals from space." --json

# 2. Optional evidence gathering via configured web search provider
studio creative research <project-id> --query "fast radio bursts unexplained space signals" --json

# 3. Compute exact spoken-word timing budget for the chosen voice & duration
studio creative budget <project-id> --duration 30 --voice en-US-AndrewNeural --json

# 4. Deterministically verify research citations, script timings, Stage 2 storyboard & ProductionPlan
studio creative commit <project-id> \
  --brief-file brief.json --script-file script.json --storyboard-file storyboard.json \
  [--research-file research.json] --operator coding_agent --json

# 5. Inspect, revise selectively, & coordinate minimal dependency-aware regeneration
studio inspect-creative <project-id> --json
studio revise <project-id> --artifact brief --renderer code_driven --json
studio creative plan <project-id> --json
studio creative contract <project-id> production_plan --json
studio creative regenerate <project-id> --auto-plan --json
studio creative regenerate <project-id> --check-only --json
studio validate <project-id> --json
```

`studio creative regenerate` uses deterministic exit codes: `0` (coherent/committed), `1` (missing metadata/internal error), `2` (validation failure), `3` (missing required drafts or pending stale work in `--check-only`), `4` (stale dependency conflict), `5` (project not found).

### Standalone CLI Workflow (Optional OpenRouter Mode)

```bash
studio create-from-prompt "Create a mysterious documentary Short about unexplained signals from space." \
  --duration 45 --style documentary --renderer hyperframes [--no-research] [--json]
```

- All Stage 4 JSON files and prior versions live under `projects/<id>/creative/` (`creative/history/` archives superseded revisions).
- Editing `brief.renderer_preference` invalidates only `production_plan`; editing `visual_direction` invalidates `storyboard` + `production_plan` without regenerating research or script.
- Skill portability note: `.agents/skills/<name>/SKILL.md` uses standard YAML-frontmatter Markdown verified with Antigravity discovery and readable directly by other shell-capable coding agents; no proprietary agent SDK is required by the Python package.
- Current Stage 4.2/4.3 boundaries: AI image/music/video asset generation and YouTube publishing belong to later stages.

---

## Reference Video Intelligence & Style Extraction (Stage 4.3)

Reusable reference videos live in `references/` (`manifest.json`, `videos/`, `metadata/`, `extracted_frames/`, `transcripts/`, `analyses/`):

```bash
# 1. Register local reference clip(s) or URL metadata (never downloads remote URLs automatically)
studio reference add /path/to/reference.mp4 --title "Cosmic Telemetry Pacing" --json

# 2. Sample frames, build PNG contact sheet, detect scene cuts, & run FFprobe/Pillow analysis
studio reference analyze <reference-id> --max-frames 6 --json

# 3. Inspect JSON & Markdown reports cleanly
studio reference report <reference-id> --json

# 4. Attach to project & build a conflict-resolved ReferenceStyleProfile
studio reference attach <project-id> <reference-id> --json
studio reference profile <project-id> --json

# 5. Regenerate ONLY affected creative artifacts (research stays fresh!)
studio creative plan <project-id> --json
studio creative contract <project-id> storyboard --json
studio creative regenerate <project-id> --draft storyboard=sb.json --auto-plan --json
```

- Every characteristic explicitly separates **observations** (`measured_metadata`, `sampled_frames`, `scene_cut_detection`) from **interpretations** and maps techniques to existing studio capabilities (`title_card`, `text_scene`, `image_scene`, `procedural_scene`, `diagram_scene`, `three_scene`, `hyperframes`, `audio_engine`).
- Reference source SHA-256 and analyzer/schema versions participate in dependency tracking: re-analyzing or changing an attached reference marks downstream `storyboard` and `production_plan` stale without invalidating `research`.

---

## Audio Architecture

```text
narration_script.json + storyboard.json
        │
        ▼
TTSProvider (edge_tts | kokoro) + NarrationCache (SHA-256 keyed segments)
        │
        ├──▶ Timed Subtitles (subtitles.srt, subtitles.vtt, subtitles.json)
        │
        ▼
AudioTimelineBuilder + AudioAssetManager (local music & SFX, provenance + SHA-256)
        │
        ▼
FFmpegAudioMixer ──▶ 48 kHz stereo PCM WAV (audio/mix/final_mix.wav)
        │                (adelay, fades, sidechaincompress ducking, loudnorm)
        ▼
AudioQualityAuditor ──▶ FFprobe + volumedetect + silencedetect + ebur128
        │
        ▼
FFmpegComposer.mux_audio_video ──▶ renders/final_v1.mp4 (-c:v copy -c:a aac)
```

---

## Dependencies & Provider Setup

### Core Python & System Dependencies

- Python `3.12.3` (`typer`, `pydantic`, `PyYAML`, `Pillow`, `edge-tts`, `pytest`)
- FFmpeg `6.1.1` & FFprobe `6.1.1` on `PATH`
- Node.js `v26.15.0` with pinned `hyperframes@0.10.63`, `gsap@3.15.1`, `three@0.174.0`, `playwright-core@1.49.1` under `src/studio/rendering/node/`

```bash
uv venv --python /usr/bin/python3 .venv
source .venv/bin/activate
uv pip install -e ".[dev]"
PUPPETEER_SKIP_DOWNLOAD=1 npm install --prefix src/studio/rendering/node
```

### Edge TTS (Primary Provider)

- Uses the Python `edge-tts` package (`>=7.0,<8.0`), requiring **no API key** and **no model downloads**.
- **Important limitation**: `edge-tts` is an unofficial interface to Microsoft's online speech service, not an official commercial SLA API. Network outages or upstream service changes can interrupt synthesis; the studio never silently swaps your requested voice when synthesis fails.

### Kokoro ONNX (Optional Local CPU Provider)

- Keeps Edge TTS completely independent from Kokoro dependencies.
- Install optional Kokoro packages and explicitly download & cache the CPU-friendly `int8` (or `fp32`) ONNX model + voices binary:

```bash
uv pip install -e ".[kokoro]"
studio audio setup-kokoro --variant int8
studio audio doctor
```

Model files cache under `~/.cache/beyond-the-unknown-studio/kokoro/` (override with `STUDIO_KOKORO_CACHE_DIR`). Kokoro loads the ONNX session once per synthesis run and executes on CPU without CUDA.

---

## Voice Selection & Narration Script Format

Inspect available voices:

```bash
studio audio voices --provider edge_tts --language en-US
studio audio voices --provider kokoro
```

Author a narration script JSON (e.g., `narration.json`):

```json
{
  "script_id": "main_narration",
  "language": "en-US",
  "provider": "edge_tts",
  "voice": "en-US-AriaNeural",
  "speed": 1.0,
  "pitch": "+0Hz",
  "volume": 1.0,
  "segments": [
    {
      "id": "intro",
      "scene_id": "scene_01",
      "text": "Something strange happened in the Atlantic Ocean.",
      "pause_after_ms": 300
    },
    {
      "id": "reveal",
      "scene_id": "scene_02",
      "text": "A ship was discovered completely abandoned.",
      "pause_after_ms": 500
    }
  ]
}
```

- Every segment `id` must be unique; `scene_id` values are validated against `storyboard/storyboard.json` when present.
- `NarrationCache` stores synthesized segment files under `projects/<id>/audio/narration/cache/` keyed by exact text, provider, voice, language, speed, pitch, volume, model version, and pronunciation overrides. Changing one segment regenerates only that segment without deleting previous versions.

---

## Subtitle Generation

Running `studio audio generate` outputs three UTF-8 subtitle artifacts under `projects/<id>/audio/subtitles/`:

- `subtitles.srt` (SubRip)
- `subtitles.vtt` (WebVTT)
- `subtitles.json` (`SubtitleDocument` with style metadata & provenance)

Modes (`--subtitle-mode`): `sentence`, `phrase` *(default)*, `word_highlight`.
- With `edge_tts`, real `WordBoundary` timestamps from the service populate word timings (`timing_source: "provider_word_boundary"`).
- With providers without word boundaries (such as `kokoro`), cues use measured segment audio durations (`timing_source: "measured_segment_duration"`) and never fabricate fake per-word timestamps.

---

## Audio Assets, Music & SFX Mixing

- Supported local formats: `.mp3`, `.wav`, `.flac`, `.m4a`, `.aac`.
- Original audio files are never modified; `AudioAssetManager` copies local files into `projects/<id>/audio/assets/` and records SHA-256, source, licence, attribution, sample rate, and duration in `audio/audio_assets.json`.
- Copyrighted audio is never downloaded automatically.
- `FFmpegAudioMixer` builds `projects/<id>/audio/mix/final_mix.wav` (`48 kHz`, stereo `pcm_s16le`) with segment positioning, fade-in/out, optional looping, `sidechaincompress` music ducking during narration, and EBU R128 `loudnorm`.
- Advanced per-scene SFX offsets and volume automation are configured in `projects/<id>/audio/mix_spec.json` (`AudioMixSpec`).

---

## Audio QA & Audiovisual Rendering

`AudioQualityAuditor` writes `projects/<id>/quality/audio_qa_report.json`, verifying file presence, `ffprobe` stream format (`48000 Hz`, `2` channels), duration tolerance, clipping (`volumedetect`), unintended long silence (`silencedetect`), and loudness (`ebur128`). Technical QA explicitly distinguishes technical encoding compliance from subjective voice naturalness.

### CLI Workflow

```bash
# 1. Check audio & video environments
studio doctor
studio audio doctor

# 2. Generate narration + subtitles
studio audio generate <project-id> --script-file narration.json --subtitle-mode word_highlight

# 3. Mix narration + optional local music & SFX
studio audio mix <project-id> --music /path/to/music.wav --music-loop --music-volume 0.25

# 4. Inspect audio manifest & QA report
studio audio inspect <project-id>

# 5. Render audiovisual vertical MP4 with either backend (-c:v copy + AAC 48kHz stereo)
studio render <project-id> --renderer code_driven --with-audio
studio render <project-id> --renderer hyperframes --with-audio

# 6. Inspect final MP4 & QA
studio inspect-render <project-id>
```

---

## Lifecycle & Approval Policies

```text
draft ──▶ research ──▶ script ──▶ storyboard ──▶ assets ──▶ production ──▶ audio_generation ──▶ rendering ──▶ quality_check ──▶ review ──▶ approved ──▶ published
```

- Narration exceeding video duration fails explicitly (`AudioDurationMismatchError`); narration is never silently truncated.
- Any modification to narration segments, music, SFX, subtitles, or `final_mix.wav` automatically invalidates any prior `final_video` approval in `approvals/approvals.json`.

---

## Troubleshooting & Current Limitations

- **Edge TTS network errors**: Verify internet connectivity and voice spelling via `studio audio voices --provider edge_tts`.
- **Kokoro unavailable**: Run `uv pip install -e ".[kokoro]"` and `studio audio setup-kokoro`.
- **Narration longer than video**: Shorten narration text/pauses or extend scene durations in `storyboard/storyboard.json`.
- **Known limitations**:
  - `edge-tts` relies on an unofficial online endpoint; use `kokoro` for offline deterministic synthesis.
  - Subtitle files are generated as independent `.srt`/`.vtt`/`.json` artifacts; automatic video burn-in and AI image/music generation or YouTube uploads belong to later stages.
  - Standalone unattended `studio create-from-prompt` requires `OPENROUTER_API_KEY` (and `TAVILY_API_KEY` or `BRAVE_API_KEY` unless `--no-research` is set); coding-agent mode (`studio create` + `studio creative ...`) requires **no LLM API key**, and all creative tests run deterministically offline.

---

## Running Tests

```bash
.venv/bin/pytest -v
```
