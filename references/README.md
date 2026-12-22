# Beyond the Unknown Studio — Reference Library

Reusable workspace library storing reference video metadata, bounded frame samples,
contact sheets, transcripts (untrusted text), and structured production analyses.

- `manifest.json`: Schema-validated index of registered local and URL references.
- `videos/`: Project-local copies of user-supplied reference videos (original files preserved).
- `metadata/`: Per-reference immutable ingestion metadata snapshots.
- `extracted_frames/`: Bounded representative frame samples and PNG contact sheets.
- `transcripts/`: Optional extracted WAV audio or sanitized transcript text.
- `analyses/`: Validated `reference_analysis.json` and `reference_analysis.md` reports.

Reference material guides pacing, atmosphere, transitions, and visual direction—it is never
a source of footage, scripts, or branding to copy.
