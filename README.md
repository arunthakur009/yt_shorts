# Beyond the Unknown Studio

A local, AI-assisted production studio for creating cinematic, research-driven historical videos and YouTube Shorts.

You start with an idea. The Studio gives you a structured path from research to a finished vertical video: sourced claims, a timed script, a storyboard, synthesized narration, captions, a mixed soundtrack, and an MP4 that has passed technical checks. Everything runs from the `studio` command line and is stored as plain files on your machine.

## What it does

- **Research and evidence tracking.** Search the web (optional), store sources, and tie each historical claim to them. Claims without a stored source are downgraded to unverified.
- **Script timing.** Calculates how many words fit your duration for a given voice, and rejects scripts that run too long.
- **Storyboards rendered from code.** Title cards, animated text, still images, diagrams, procedural animation, and 3D scenes, described in JSON.
- **Narration and captions.** Edge TTS (online, no key) or Kokoro (local, CPU), with SRT, WebVTT, and JSON subtitles.
- **Soundtrack mixing.** Your own music and sound effects, with ducking under narration and loudness normalization.
- **Two rendering engines.** `code_driven` (Pillow, Three.js, FFmpeg) and `hyperframes` (HTML, GSAP, Three.js).
- **Quality checks.** Resolution, frame rate, duration, codecs, black frames, silence, clipping, and loudness.
- **Selective revision.** Change one part and see exactly which later parts need redoing.
- **Reference analysis.** Measure the pacing and look of videos you supply, and use the findings to guide a project.

### Example uses

- A 45-second Short on an unexplained disappearance, with every claim traceable to a source
- An explainer of an ancient device, using diagrams and 3D scenes
- A series with a consistent look, guided by a shared reference profile

## How it works

```text
 idea ─▶ brief ─▶ research ─▶ script ─▶ storyboard ─▶ production plan
                                                           │  you review
                                                           ▼
 finished MP4 ◀─ quality checks ◀─ render ◀─ mix ◀─ narration + captions
```

The Studio validates, times, renders, and checks. The creative writing comes from one of three places:

| Mode | Who writes the brief, script, and storyboard | Needs an LLM API key |
|---|---|---|
| Coding agent | An AI coding agent that runs `studio` commands for you | No |
| By hand | You, as JSON files | No |
| Standalone | An LLM through OpenRouter, with one command | Yes |

## Requirements

| Tool | Needed for |
|---|---|
| Python 3.11+ | Everything |
| FFmpeg and FFprobe | Audio, rendering, quality checks |
| Node.js 22.19+ | 3D scenes (`three_scene`) and the `hyperframes` engine |
| Chrome or Chromium | Same as Node.js |

Python 3.12, FFmpeg 6.1, and Node.js 26 on Linux are the tested versions.

## Installation

Run these from the repository root. The Studio uses the repository folder as its workspace, so install it in editable mode (`-e`).

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .

# Only for 3D scenes and the hyperframes engine
PUPPETEER_SKIP_DOWNLOAD=1 npm install --prefix src/studio/rendering/node

studio doctor
```

`studio doctor` reports what is ready. Warnings about OpenRouter and web search are fine if you don't plan to use them.

## Quick start

This makes a 17-second video from the ready-made files in [`examples/mary-celeste`](examples/mary-celeste). It needs an internet connection for Edge TTS, but no API keys and no Node.js.

**1. Create a project.** Note the project ID it prints, and use it in place of `<project-id>` below.

```bash
studio create "The mystery of the Mary Celeste, the ship found sailing without her crew" \
  --template documentary --duration 17
```

**2. Add the creative package and review it.**

```bash
studio creative commit <project-id> \
  --brief-file examples/mary-celeste/brief.json \
  --research-file examples/mary-celeste/research.json \
  --script-file examples/mary-celeste/script.json \
  --storyboard-file examples/mary-celeste/storyboard.json

studio inspect-creative <project-id>
```

**3. Create narration, captions, and the audio mix.**

```bash
studio audio generate <project-id>
studio audio mix <project-id>
```

**4. Render.** Try a small preview first, then the full-size video.

```bash
studio render <project-id> --preview
studio render <project-id> --with-audio
```

**5. Check the result.**

```bash
studio inspect-render <project-id>
studio validate <project-id>
```

Your video is `projects/<project-id>/renders/final_v1.mp4`.

To make your own, copy the example files and edit them, or ask a coding agent to write them. See the [creative workflow guide](docs/creative-workflow.md).

## Exporting your video

There is no separate export step. Finished files are ordinary files in the project folder, ready to copy or upload:

| File | Contents |
|---|---|
| `renders/final_v1.mp4` | Final 1080×1920 video (H.264, AAC) |
| `audio/subtitles/subtitles.srt`, `.vtt` | Captions to upload alongside the video |
| `audio/mix/final_mix.wav` | Soundtrack only |
| `script/script.md`, `research/research_report.md` | Script and sources, useful for the description |

After quality checks pass, the project status is `review`. Watch the video, then upload it wherever you like.

## Commands

| Command | Purpose |
|---|---|
| `studio create` | Start a project from a prompt or text file |
| `studio create-from-prompt` | Generate the whole creative package with an LLM |
| `studio list`, `show`, `status` | Find and inspect projects |
| `studio validate` | Check a project's files and consistency |
| `studio creative research` | Search the web and store sources |
| `studio creative budget` | Calculate the word budget for a voice and duration |
| `studio creative commit` | Validate and save the brief, script, and storyboard |
| `studio inspect-creative` | Read the creative package and see what is out of date |
| `studio revise` | Change one creative artifact |
| `studio creative plan`, `contract`, `regenerate` | Redo only what a change affects |
| `studio reference ...` | Analyze reference videos |
| `studio audio voices`, `generate`, `mix`, `inspect` | Produce and check audio |
| `studio render` | Render a preview, one scene, or the final video |
| `studio inspect-render` | Show stream details and quality results |
| `studio doctor`, `studio audio doctor` | Check your setup |

Add `--help` to any command for its options. Most project, creative, and reference commands accept `--json` for scripting.

### Rendering options

```bash
studio render <project-id> --renderer hyperframes --with-audio
studio render <project-id> --scene scene_02
studio render <project-id> --with-audio --output-version v2
```

Existing renders are never replaced unless you pass `--overwrite`. Without `--with-audio` the video is silent.

## Configuration

No configuration is required. Optional settings are environment variables; [`.env.example`](.env.example) lists them all. The Studio does not read `.env` files by itself, so load yours first:

```bash
cp .env.example .env
set -a; source .env; set +a
```

| Variable | Purpose |
|---|---|
| `TAVILY_API_KEY` or `BRAVE_API_KEY` | Web research |
| `OPENROUTER_API_KEY` | `studio create-from-prompt` |
| `STUDIO_CHROMIUM_PATH` | Chrome or Chromium, if not found automatically |
| `STUDIO_KOKORO_CACHE_DIR` | Where local voice models are stored |
| `STUDIO_PROJECTS_DIR`, `STUDIO_STATE_DIR` | Store projects or the database elsewhere |

Per-video settings such as size, frame rate, duration, style, and renderer live in each project's `project.yaml`. Starting values come from `templates/shorts/`.

## Quality checks

Audio is checked after mixing and video after the final render. Reports are saved in the project's `quality/` folder. A final render that fails its checks does not reach `review`.

These checks are technical. They can't judge whether the narration sounds natural, the story works, or the history is right: that review is yours.

## Repository layout

```text
src/studio/     Application code and the studio command
docs/           Guides and technical documentation
examples/       Ready-made creative packages to learn from
templates/      Starting settings for new projects
tests/          Automated tests
scripts/        Maintenance scripts
.agents/        Instructions for AI coding agents that operate the Studio
projects/       Your videos (not tracked by Git)
references/     Your reference videos and analyses (not tracked by Git)
state/          Local project database (not tracked by Git)
```

## Documentation

- [Creative workflow](docs/creative-workflow.md): briefs, research, scripts, storyboards, and revisions
- [Audio](docs/audio.md): voices, captions, music, and sound effects
- [Rendering](docs/rendering.md): engines, scene types, and quality checks
- [Reference videos](docs/reference-videos.md): analyzing pacing and style
- [Architecture](docs/architecture.md): how the parts fit together
- [Development](docs/development.md): tests and contribution rules
- [YouTube upload add-on](docs/youtube-upload.md): optional, not needed to make videos

## Troubleshooting

| Problem | What to do |
|---|---|
| Edge TTS fails | Check your connection and the voice name with `studio audio voices`. For offline use, [set up Kokoro](docs/audio.md#kokoro-local). |
| Audio check fails on long silence | Narration is much shorter than the video. Shorten scenes or add narration. |
| Narration is longer than the video | Trim the script or lengthen scenes. Narration is never cut silently. |
| Video check fails on black frames | Very dark scenes that fade into each other read as black. Use lighter backgrounds or another transition. |
| "Output video already exists" | Use `--output-version v2`, or `--overwrite`. |
| Project status is `failed` | Fix the cause, then [resume the project](docs/architecture.md#recovering-a-failed-project). |
| 3D or `hyperframes` render fails | Run `studio doctor` and check the Node.js and HyperFrames rows. |

## Limitations

- Output is vertical 9:16 video, 10 to 60 seconds long.
- The Studio does not generate images, music, or video footage. Supply your own, or use code-rendered scenes.
- Captions are separate files. On-screen text is part of the scene design; word-by-word highlighting is available only in some `hyperframes` scenes.
- Edge TTS is an unofficial interface to a Microsoft service and can change or stop working without notice.
- Web research and standalone LLM mode depend on third-party services with their own keys and costs.
