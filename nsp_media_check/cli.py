"""Command-line interface for nsp-media-check."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .captions import audit_captions
from .probe import LOUDNESS_PRESETS, inspect_media, render_markdown_report


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="nsp-media-check",
        description=(
            "Free offline broadcast loudness (EBU R128), A/V sync, stream integrity, "
            "5-keyframe contact sheet, and SRT/VTT caption-accessibility auditor."
        ),
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_ins = sub.add_parser("inspect", help="Inspect an audio or video file with FFprobe/FFmpeg.")
    p_ins.add_argument("media", type=Path, help="Path to audio or video file.")
    p_ins.add_argument(
        "--preset",
        choices=sorted(LOUDNESS_PRESETS),
        default="youtube",
        help="Loudness preset (default: youtube).",
    )
    p_ins.add_argument("--deep-decode", action="store_true", help="Run full strict decode (-xerror) for corrupt packets.")
    p_ins.add_argument("--contact-sheet", type=Path, default=None, help="Save 5-keyframe (0/25/50/75/96%%) strip image.")
    p_ins.add_argument("--require-captions", action="store_true", help="Fail if no embedded or sidecar (.srt/.vtt) captions exist.")
    p_ins.add_argument("--max-cps", type=float, default=21.0, help="Target caption reading speed ceiling in chars/sec (default: 21).")
    p_ins.add_argument("--json-out", type=Path, default=None, help="Write full JSON QC receipt to path.")
    p_ins.add_argument("--md-out", type=Path, default=None, help="Write Markdown QC receipt to path.")
    p_ins.add_argument("--json", action="store_true", help="Print JSON QC receipt to stdout.")
    p_ins.add_argument("--fail-on-error", action="store_true", help="Exit with code 2 when any ERROR finding occurs.")

    p_cap = sub.add_parser("captions", help="Audit an .srt or .vtt caption file for WCAG/BBC accessibility (no FFmpeg needed).")
    p_cap.add_argument("caption_file", type=Path, help="Path to .srt or .vtt file.")
    p_cap.add_argument("--max-cps", type=float, default=21.0, help="Target reading speed ceiling in chars/sec (default: 21).")
    p_cap.add_argument("--max-lines", type=int, default=2, help="Maximum lines per cue (default: 2).")
    p_cap.add_argument("--json", action="store_true", help="Print JSON report to stdout.")
    p_cap.add_argument("--fail-on-error", action="store_true", help="Exit with code 2 when any ERROR finding occurs.")

    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command == "captions":
        if not args.caption_file.is_file():
            print(f"Error: caption file not found: {args.caption_file}", file=sys.stderr)
            return 1
        rep = audit_captions(
            args.caption_file.read_text(encoding="utf-8", errors="replace"),
            max_cps=args.max_cps,
            max_lines=args.max_lines,
        )
        rep["file_name"] = args.caption_file.name
        if args.json:
            print(json.dumps(rep, indent=2))
        else:
            status = "PASS" if rep["passed"] else "FAIL"
            print(
                f"Caption Audit ({rep['format'].upper()}): {rep['file_name']} — {status} "
                f"| cues={rep['cue_count']} avg={rep['avg_cps']} cps max={rep['max_cps_observed']} cps "
                f"| errors={rep['errors']} warnings={rep['warnings']}"
            )
            for iss in rep["issues"]:
                print(f"  [{iss['severity']}] {iss['code']} — {iss['message']}")
        if args.fail_on_error and not rep["passed"]:
            return 2
        return 0

    if args.command == "inspect":
        if not args.media.is_file():
            print(f"Error: media file not found: {args.media}", file=sys.stderr)
            return 1
        try:
            rep = inspect_media(
                args.media,
                preset=args.preset,
                deep_decode=args.deep_decode,
                contact_sheet=args.contact_sheet,
                require_captions=args.require_captions,
                max_cps=args.max_cps,
            )
        except (FileNotFoundError, RuntimeError, ValueError) as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1

        if args.json_out:
            args.json_out.parent.mkdir(parents=True, exist_ok=True)
            args.json_out.write_text(json.dumps(rep, indent=2), encoding="utf-8")
        if args.md_out:
            args.md_out.parent.mkdir(parents=True, exist_ok=True)
            args.md_out.write_text(render_markdown_report(rep), encoding="utf-8")

        if args.json:
            print(json.dumps(rep, indent=2))
        else:
            print(render_markdown_report(rep))
        if args.fail_on_error and not rep["passed"]:
            return 2
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
