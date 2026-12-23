# Audio

```bash
studio audio doctor
studio audio voices --language en-US
studio audio generate <project-id> --subtitle-mode word_highlight
studio audio mix <project-id> --music /path/to/music.wav --music-loop --music-volume 0.25
studio audio inspect <project-id>
```

## Voices

### Edge TTS (default)

Needs an internet connection but no key or download. It is an unofficial interface to Microsoft's speech service, so it can be interrupted. If synthesis fails, the Studio reports it and never swaps in another voice.

### Kokoro (local)

Runs offline on the CPU after a one-time model download.

```bash
pip install -e ".[kokoro]"
studio audio setup-kokoro --variant int8
studio audio voices --provider kokoro
```

Models are stored in `~/.cache/beyond-the-unknown-studio/kokoro/`, or in `STUDIO_KOKORO_CACHE_DIR`.

## Narration script

`studio creative commit` creates the narration script for you. To use a different one, pass `--script-file`:

```json
{
  "script_id": "main_narration",
  "language": "en-US",
  "provider": "edge_tts",
  "voice": "en-US-AndrewNeural",
  "speed": 1.0,
  "segments": [
    {
      "id": "intro",
      "scene_id": "scene_01",
      "text": "In December 1872, a ship was found drifting in the Atlantic.",
      "pause_after_ms": 300
    }
  ]
}
```

Segment IDs must be unique, and each `scene_id` must exist in the storyboard. Generated segments are cached, so editing one line regenerates only that line.

## Captions

`generate` writes `subtitles.srt`, `subtitles.vtt`, and `subtitles.json` to `audio/subtitles/`. Choose `sentence`, `phrase` (default), or `word_highlight` with `--subtitle-mode`.

Edge TTS supplies real word timings. Kokoro does not, so its captions are timed per segment and no word timings are invented.

## Music and sound effects

- Use local MP3, WAV, FLAC, M4A, or AAC files. Nothing is downloaded for you, and you are responsible for the rights.
- Files are copied into the project and your originals are left alone.
- Music is lowered automatically under narration. Turn that off with `--no-ducking`.
- `--sfx` places an effect at the start of the video. For exact placement, edit `audio/mix_spec.json`.

The mix is saved as 48 kHz stereo WAV at `audio/mix/final_mix.wav`.

## Audio checks

After mixing, the Studio checks format, duration, clipping, long silences (2.5 seconds or more), and loudness. Results are in `quality/audio_qa_report.json`.
