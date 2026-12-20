"""Pure-Python SRT & WebVTT caption parser and accessibility auditor.

Works 100% offline with zero external dependencies (does not even require FFmpeg).
Checks timestamp ordering, overlaps, empty cues, >2-line blocks, flash cues,
and reading speed (characters per second) against WCAG / BBC / Netflix guidelines.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_TS_RE = re.compile(
    r"(?:(?P<h>\d{1,2}):)?(?P<m>\d{2}):(?P<s>\d{2})[,.](?P<ms>\d{3})"
    r"\s*-->\s*"
    r"(?:(?P<h2>\d{1,2}):)?(?P<m2>\d{2}):(?P<s2>\d{2})[,.](?P<ms2>\d{3})"
)
_HTML_TAG_RE = re.compile(r"<[^>]+>")


@dataclass(frozen=True)
class CaptionCue:
    index: int
    start_s: float
    end_s: float
    lines: tuple[str, ...]

    @property
    def duration_s(self) -> float:
        return self.end_s - self.start_s

    @property
    def plain_text(self) -> str:
        joined = " ".join(ln.strip() for ln in self.lines if ln.strip())
        return re.sub(r"\s+", " ", _HTML_TAG_RE.sub("", joined)).strip()

    @property
    def chars_per_second(self) -> float:
        if self.duration_s <= 0:
            return float("inf")
        return len(self.plain_text) / self.duration_s


def _to_seconds(h: str | None, m: str, s: str, ms: str) -> float:
    return (int(h or 0) * 3600) + (int(m) * 60) + int(s) + (int(ms) / 1000.0)


def parse_captions(text: str, fmt: str = "auto") -> tuple[str, list[CaptionCue], list[str]]:
    """Parse SRT or WebVTT text into CaptionCue objects plus parse errors."""
    clean = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    lines = clean.split("\n")
    detected = fmt
    if detected == "auto":
        first_nonempty = next((ln.strip() for ln in lines if ln.strip()), "")
        detected = "vtt" if first_nonempty.upper().startswith("WEBVTT") else "srt"

    cues: list[CaptionCue] = []
    parse_errors: list[str] = []

    i = 0
    n = len(lines)
    if detected == "vtt":
        # Skip WEBVTT header until first blank line
        while i < n and lines[i].strip() != "":
            i += 1

    cue_idx = 0
    while i < n:
        while i < n and lines[i].strip() == "":
            i += 1
        if i >= n:
            break

        block: list[str] = []
        while i < n and lines[i].strip() != "":
            block.append(lines[i])
            i += 1

        if not block:
            continue

        # Skip WebVTT NOTE / STYLE / REGION blocks
        first_upper = block[0].strip().upper()
        if detected == "vtt" and (
            first_upper.startswith("NOTE")
            or first_upper.startswith("STYLE")
            or first_upper.startswith("REGION")
        ):
            continue

        ts_line_idx = -1
        ts_match = None
        for idx, bl in enumerate(block[:2]):
            m = _TS_RE.search(bl)
            if m:
                ts_line_idx = idx
                ts_match = m
                break

        if ts_match is None:
            parse_errors.append(f"Unrecognized caption block near cue #{cue_idx + 1}: {block[0][:60]!r}")
            continue

        cue_idx += 1
        start_s = _to_seconds(ts_match.group("h"), ts_match.group("m"), ts_match.group("s"), ts_match.group("ms"))
        end_s = _to_seconds(ts_match.group("h2"), ts_match.group("m2"), ts_match.group("s2"), ts_match.group("ms2"))
        text_lines = tuple(block[ts_line_idx + 1 :])
        cues.append(CaptionCue(index=cue_idx, start_s=start_s, end_s=end_s, lines=text_lines))

    return detected, cues, parse_errors


def audit_captions(
    text: str,
    *,
    fmt: str = "auto",
    max_cps: float = 21.0,
    max_lines: int = 2,
    min_duration_s: float = 0.7,
    max_duration_s: float = 7.0,
) -> dict[str, Any]:
    """Audit SRT/WebVTT captions for timing, overlap, line-count, and reading-speed accessibility."""
    detected, cues, parse_errors = parse_captions(text, fmt=fmt)
    issues: list[dict[str, Any]] = []

    for err in parse_errors:
        issues.append({"severity": "ERROR", "code": "PARSE_ERROR", "cue": 0, "message": err})

    if not cues:
        issues.append({
            "severity": "ERROR",
            "code": "NO_CUES",
            "cue": 0,
            "message": "No valid subtitle cues found.",
        })

    prev_end: float | None = None
    cps_values: list[float] = []

    for cue in cues:
        if cue.end_s <= cue.start_s:
            issues.append({
                "severity": "ERROR",
                "code": "NON_POSITIVE_DURATION",
                "cue": cue.index,
                "message": f"Cue #{cue.index} ends ({cue.end_s:.3f}s) at or before start ({cue.start_s:.3f}s).",
            })
        if prev_end is not None and cue.start_s < prev_end - 0.001:
            issues.append({
                "severity": "ERROR",
                "code": "TIMESTAMP_OVERLAP",
                "cue": cue.index,
                "message": f"Cue #{cue.index} starts ({cue.start_s:.3f}s) before previous cue ended ({prev_end:.3f}s).",
            })
        prev_end = max(prev_end or 0.0, cue.end_s)

        plain = cue.plain_text
        if not plain:
            issues.append({
                "severity": "ERROR",
                "code": "EMPTY_CUE",
                "cue": cue.index,
                "message": f"Cue #{cue.index} has empty caption text.",
            })
            continue

        non_empty_lines = [ln for ln in cue.lines if ln.strip()]
        if len(non_empty_lines) > max_lines:
            issues.append({
                "severity": "WARN",
                "code": "TOO_MANY_LINES",
                "cue": cue.index,
                "message": f"Cue #{cue.index} has {len(non_empty_lines)} lines (recommended <= {max_lines}).",
            })

        if 0 < cue.duration_s < min_duration_s:
            issues.append({
                "severity": "WARN",
                "code": "FLASH_CUE",
                "cue": cue.index,
                "message": f"Cue #{cue.index} lasts {cue.duration_s:.2f}s (shorter than {min_duration_s:.1f}s readability floor).",
            })
        elif cue.duration_s > max_duration_s:
            issues.append({
                "severity": "WARN",
                "code": "LONG_CUE",
                "cue": cue.index,
                "message": f"Cue #{cue.index} lasts {cue.duration_s:.2f}s (longer than {max_duration_s:.1f}s recommendation).",
            })

        if cue.duration_s > 0:
            cps = cue.chars_per_second
            cps_values.append(cps)
            if cps > max_cps + 7.0:
                issues.append({
                    "severity": "ERROR",
                    "code": "READING_SPEED_TOO_FAST",
                    "cue": cue.index,
                    "message": f"Cue #{cue.index} reading speed is {cps:.1f} chars/sec (hard ceiling {max_cps + 7.0:.1f} cps).",
                })
            elif cps > max_cps:
                issues.append({
                    "severity": "WARN",
                    "code": "READING_SPEED_HIGH",
                    "cue": cue.index,
                    "message": f"Cue #{cue.index} reading speed is {cps:.1f} chars/sec (WCAG/BBC target <= {max_cps:.1f} cps).",
                })

    error_count = sum(1 for x in issues if x["severity"] == "ERROR")
    warn_count = sum(1 for x in issues if x["severity"] == "WARN")

    return {
        "format": detected,
        "cue_count": len(cues),
        "avg_cps": round(sum(cps_values) / len(cps_values), 2) if cps_values else 0.0,
        "max_cps_observed": round(max(cps_values), 2) if cps_values else 0.0,
        "errors": error_count,
        "warnings": warn_count,
        "passed": error_count == 0,
        "issues": issues,
    }


def find_sidecar_captions(media_path: Path) -> list[Path]:
    """Find matching .srt or .vtt sidecar files next to a media file."""
    found: list[Path] = []
    stem = media_path.stem
    parent = media_path.parent
    for ext in (".srt", ".vtt"):
        direct = parent / f"{stem}{ext}"
        if direct.is_file():
            found.append(direct)
        for cand in sorted(parent.glob(f"{stem}.*{ext}")):
            if cand.is_file() and cand not in found:
                found.append(cand)
    return found
