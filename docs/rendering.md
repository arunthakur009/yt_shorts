# Rendering

```bash
studio render <project-id> --preview                 # 360×640
studio render <project-id> --scene scene_02          # one scene
studio render <project-id> --with-audio              # final video
studio render <project-id> --renderer hyperframes --with-audio --output-version v2
studio inspect-render <project-id>
```

Useful options: `--overwrite` replaces an existing file, `--resume` reuses finished scene clips, and `--fps` overrides the frame rate.

## Engines

| Engine | Built with | Needs Node.js and Chrome |
|---|---|---|
| `code_driven` | Pillow, Three.js, FFmpeg | Only for `three_scene` |
| `hyperframes` | HTML, CSS, GSAP, Three.js | Yes |

The project's `production.renderer` setting is used unless you pass `--renderer`. Both engines read the same storyboard, but some options work in only one.

## Scene types

Each storyboard scene has a `scene_type` and a `visual_spec` with its settings.

| Type | Shows | Main `visual_spec` settings |
|---|---|---|
| `title_card` | Title with supporting lines | `title`, `eyebrow`, `subtitle` |
| `text_scene` | Animated text | `body`, `highlights` |
| `image_scene` | A still image with camera movement | `image_path` |
| `diagram_scene` | Steps revealed in order | `nodes` |
| `procedural_scene` | Generated particles and waves | `variant` (`constellation`, `waveform`), `particles`, `seed` |
| `three_scene` | 3D object | `variant` (`orbital`, `monolith`) |

In `hyperframes` only:

- `diagram_scene` with `variant: "custom_svg"` and `svg_asset` displays your own SVG diagram.
- `three_scene` also has the variants `bronze_lump`, `gear_train`, and `gear_halo`.
- `custom_svg` and `three_scene` support `callout`, progress bars (`progress_start`, `progress_end`), and word-by-word captions (`caption_timings`).

Backgrounds are `solid`, `gradient`, `radial`, or `grid`. Transitions are `none`, `fade`, `crossfade`, `slide_left`, `slide_up`, or `zoom`. Camera motion is `static`, `pan`, `zoom_in`, `zoom_out`, `orbit`, or `drift`.

Images must be inside the project's folder. Scenes must follow each other without gaps, and their durations must add up to the total.

## Quality checks

Each final render is checked for:

- resolution, frame rate, duration, H.264 codec, and pixel format
- black sections of 0.4 seconds or longer, and empty frames
- an audio track, when rendered with `--with-audio`

Results are in `quality/qa_report.json`. If a check fails, the project is marked `failed`. See [recovering a failed project](architecture.md#recovering-a-failed-project).

To avoid false black-frame failures, don't fade between scenes with near-black backgrounds.
