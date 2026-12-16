# Changelog

## v0.1.0 — 2026-12-17

Initial release.

- `fps-fix probe`: inspect duration, fps, resolution, frame count and
  audio sample rate; list likely frame-rate/sample-rate mismatch factors
  with corrected durations.
- `fps-fix fix`: re-time video and audio by `--speed`, by
  `--from-fps`/`--to-fps`, or to a `--target-duration`. Audio uses chained
  `atempo` filters so factors beyond 0.5–2.0 work.
- `fps-fix auto`: derive the factor from the expected (editor timeline)
  duration, snapping to common mismatch factors within 3%.
- Stdlib only; requires `ffmpeg`/`ffprobe` on PATH. Never overwrites input.
