# Beyond the Unknown Studio

**Beyond the Unknown Studio** is a prompt-driven, code-first YouTube Shorts production engine built in Python.

- **Stage 1**: Agent-independent project foundation (`studio` CLI, strict Pydantic schemas, SQLite registry, lifecycle state machine, SHA-256-bound approvals).
- **Stage 2 / 2.1**: Deterministic video rendering (`code_driven` Pillow + Three.js + FFmpeg, plus optional `hyperframes@0.10.63` HTML/CSS/GSAP/Three.js backend) and FFprobe QA.
- **Stage 3**: Modular **Audio & Narration Engine** (Edge TTS primary provider, optional local CPU Kokoro ONNX provider, segment-level SHA-256 caching, SRT/WebVTT/JSON subtitles, project-local music/SFX library, FFmpeg audio mixing + ducking + loudnorm, `AudioQualityAuditor`, and `-c:v copy` audiovisual muxing).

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
  - Subtitle files are generated as independent `.srt`/`.vtt`/`.json` artifacts; automatic video burn-in and automated LLM scripting/YouTube upload belong to later stages.

---

## Running Tests

```bash
.venv/bin/pytest -v
```
