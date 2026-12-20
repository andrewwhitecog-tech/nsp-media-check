# nsp-media-check

**Free offline EBU R128 broadcast loudness, A/V sync, stream integrity, 5-keyframe contact sheet, and WCAG/BBC caption-accessibility auditor (MIT License, Python 3.10+ stdlib + local FFmpeg).**

Built for indie filmmakers, podcasters, educators, nonprofits, community broadcasters, and accessibility advocates who want studio-grade pre-flight quality checks without paying hundreds of dollars/month for proprietary QC software or uploading drafts to third-party servers.

## Features

1. **EBU R128 Loudness & True-Peak Metering**
   - Built-in presets for `youtube` / `streaming` (`-14 LUFS`), `podcast` (`-16 LUFS`), `broadcast` (`-23 LUFS`), and `music` (`-12 LUFS`), with `-1.0 dBFS` true-peak clipping protection.
   - Catches completely silent tracks (`-inf LUFS`), overly hot masters, and inter-sample true-peak clipping before upload.
2. **Stream Integrity & A/V Sync Audit**
   - Inspects container metadata, video resolution/codec/FPS, variable-frame-rate (VFR) drift, audio sample rate/channels, and video-vs-audio duration drift.
   - Optional `--deep-decode` runs strict packet-level decode verification (`ffmpeg -v error -xerror`) to catch corrupt trailing frames.
3. **WCAG / BBC Caption & Subtitle Accessibility Auditor (`captions`)**
   - Pure Python (works **even without FFmpeg**!).
   - Validates `.srt` and `.vtt` files (and automatically checks matching sidecars next to any inspected video): detects overlapping/inverted timestamps, empty cues, >2-line subtitle blocks, flash cues (`< 0.7s`), and reading speeds above the WCAG/BBC `21 chars/sec` readability guideline.
4. **5-Keyframe Contact Sheet & SHA-256 Receipts**
   - Generates a single horizontal 5-frame strip (`0%`, `25%`, `50%`, `75%`, `96%`) via `--contact-sheet` for rapid human visual inspection, plus JSON & Markdown QC receipts pinned to the file's full SHA-256 hash.

## Quick Start

### Install via Scoop (Windows)
```powershell
scoop bucket add northstarprime https://github.com/andrewwhitecog-tech/scoop-northstarprime
scoop install northstarprime/nsp-media-check
```

### Or Install via `pip` / Run Directly
```bash
pip install git+https://github.com/andrewwhitecog-tech/nsp-media-check.git
```

### Common Commands

```bash
# 1. Inspect a video/audio master against YouTube EBU R128 bounds + generate 5-frame contact sheet
media-check inspect ./episode01.mp4 --preset youtube --deep-decode --contact-sheet ./qc_strip.jpg --json-out ./qc.json --fail-on-error

# 2. Check a podcast episode against -16 LUFS broadcast standards
media-check inspect ./podcast_ep12.mp3 --preset podcast --md-out ./qc_report.md --fail-on-error

# 3. Audit an SRT or WebVTT caption file for deaf/hard-of-hearing readability (no FFmpeg required)
media-check captions ./lecture.vtt --max-cps 21 --fail-on-error

# 4. Require embedded or sidecar captions on educational/nonprofit videos
media-check inspect ./lesson.mp4 --require-captions --fail-on-error
```

## Requirements

- **Python 3.10+** (zero third-party Python packages — standard library only).
- **`ffmpeg` & `ffprobe`** on `PATH` for `inspect` (the `captions` subcommand needs only Python).

## Verification

```bash
python -m pytest -v
```

## License

MIT — free to use, modify, share, and bundle in personal, educational, nonprofit, or commercial pipelines.
