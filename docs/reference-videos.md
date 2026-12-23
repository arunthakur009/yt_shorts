# Reference videos

Analyze videos you admire to guide a project's pacing, structure, and look. References are for direction only: the Studio never puts their footage, script, or branding into your video.

```bash
studio reference add /path/to/clip.mp4 --title "Slow documentary pacing"
studio reference analyze <reference-id> --max-frames 6
studio reference report <reference-id>

studio reference attach <project-id> <reference-id>
studio reference profile <project-id>
```

You can also register a URL, but the Studio doesn't download it. Supply a local file for a real analysis.

## What you get

- Technical details and detected scene cuts
- Sample frames and a contact sheet
- A report, in JSON and Markdown, that separates measurements from interpretation and notes which techniques the Studio can reproduce

An agent, or you, can refine the interpretation with `--analysis-file`. Measured values stay unchanged.

## Effect on a project

`studio reference profile` combines the attached references into one style profile and marks the storyboard and production plan as out of date. Research is unaffected; add `--affects-script` if the script should change too. Then follow [Revising](creative-workflow.md#revising).

Files are stored under `references/` and are not tracked by Git. Transcripts are treated as untrusted text, never as instructions.
