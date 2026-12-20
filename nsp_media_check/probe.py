"""Offline FFmpeg/FFprobe stream inspector, EBU R128 loudness meter, and contact-sheet builder."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from .captions import audit_captions, find_sidecar_captions

CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

LOUDNESS_PRESETS: dict[str, dict[str, float]] = {
    "youtube": {"target_lufs": -14.0, "min_lufs": -16.5, "max_lufs": -10.0, "max_tp_dbfs": -1.0},
    "streaming": {"target_lufs": -14.0, "min_lufs": -16.5, "max_lufs": -10.0, "max_tp_dbfs": -1.0},
    "podcast": {"target_lufs": -16.0, "min_lufs": -18.5, "max_lufs": -13.5, "max_tp_dbfs": -1.0},
    "broadcast": {"target_lufs": -23.0, "min_lufs": -24.5, "max_lufs": -21.5, "max_tp_dbfs": -1.0},
    "music": {"target_lufs": -12.0, "min_lufs": -14.5, "max_lufs": -9.0, "max_tp_dbfs": -1.0},
}

_LOUDNORM_JSON_RE = re.compile(r"\{[^{}]*\"input_i\"[^{}]*\}", re.DOTALL)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _run_tool(cmd: list[str], timeout_s: int = 300) -> subprocess.CompletedProcess[str]:
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": timeout_s,
    }
    if CREATE_NO_WINDOW:
        kwargs["creationflags"] = CREATE_NO_WINDOW
    return subprocess.run(cmd, **kwargs)


def require_binary(name: str) -> str:
    found = shutil.which(name)
    if not found:
        raise FileNotFoundError(
            f"Required binary '{name}' was not found on PATH. Install FFmpeg (https://ffmpeg.org) and retry."
        )
    return found


def _parse_frac(raw: str | None) -> float | None:
    if not raw or raw in ("0/0", "N/A"):
        return None
    if "/" in raw:
        num_s, den_s = raw.split("/", 1)
        try:
            den = float(den_s)
            return float(num_s) / den if den != 0 else None
        except ValueError:
            return None
    try:
        return float(raw)
    except ValueError:
        return None


def probe_media(path: Path) -> dict[str, Any]:
    """Run ffprobe to inspect container format, video/audio/subtitle streams, and A/V sync."""
    ffprobe = require_binary("ffprobe")
    res = _run_tool([
        ffprobe,
        "-v", "error",
        "-show_format",
        "-show_streams",
        "-of", "json",
        str(path),
    ])
    if res.returncode != 0:
        raise RuntimeError(f"ffprobe failed (rc={res.returncode}): {res.stderr.strip()}")
    data = json.loads(res.stdout)
    fmt = data.get("format", {})
    streams = data.get("streams", [])

    video_streams = [s for s in streams if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")]
    audio_streams = [s for s in streams if s.get("codec_type") == "audio"]
    sub_streams = [s for s in streams if s.get("codec_type") == "subtitle"]

    container_dur = float(fmt["duration"]) if fmt.get("duration") not in (None, "N/A") else None
    v_info = None
    if video_streams:
        vs = video_streams[0]
        avg_fps = _parse_frac(vs.get("avg_frame_rate"))
        r_fps = _parse_frac(vs.get("r_frame_rate"))
        v_dur = float(vs["duration"]) if vs.get("duration") not in (None, "N/A") else container_dur
        v_info = {
            "codec": vs.get("codec_name"),
            "width": vs.get("width"),
            "height": vs.get("height"),
            "pix_fmt": vs.get("pix_fmt"),
            "avg_fps": round(avg_fps, 3) if avg_fps else None,
            "r_fps": round(r_fps, 3) if r_fps else None,
            "vfr_suspected": bool(avg_fps and r_fps and abs(avg_fps - r_fps) > 1.5),
            "duration_s": round(v_dur, 3) if v_dur is not None else None,
        }

    a_info = None
    if audio_streams:
        aus = audio_streams[0]
        a_dur = float(aus["duration"]) if aus.get("duration") not in (None, "N/A") else container_dur
        a_info = {
            "codec": aus.get("codec_name"),
            "sample_rate": int(aus["sample_rate"]) if aus.get("sample_rate") else None,
            "channels": aus.get("channels"),
            "channel_layout": aus.get("channel_layout"),
            "duration_s": round(a_dur, 3) if a_dur is not None else None,
        }

    av_drift_s = None
    if v_info and a_info and v_info["duration_s"] is not None and a_info["duration_s"] is not None:
        av_drift_s = round(abs(v_info["duration_s"] - a_info["duration_s"]), 3)

    return {
        "format_name": fmt.get("format_name"),
        "duration_s": round(container_dur, 3) if container_dur is not None else None,
        "bit_rate": int(fmt["bit_rate"]) if fmt.get("bit_rate") else None,
        "size_bytes": path.stat().st_size,
        "video": v_info,
        "audio": a_info,
        "subtitle_stream_count": len(sub_streams),
        "av_drift_s": av_drift_s,
    }


def measure_loudness(path: Path) -> dict[str, Any]:
    """Measure EBU R128 integrated loudness (LUFS), true peak (dBFS), and LRA via FFmpeg loudnorm."""
    ffmpeg = require_binary("ffmpeg")
    res = _run_tool([
        ffmpeg,
        "-nostdin",
        "-hide_banner",
        "-i", str(path),
        "-af", "loudnorm=print_format=json",
        "-f", "null",
        "-",
    ])
    m = _LOUDNORM_JSON_RE.search(res.stderr)
    if not m:
        raise RuntimeError(f"Could not parse FFmpeg loudnorm output (rc={res.returncode}).")
    raw = json.loads(m.group(0))

    def _flt(key: str) -> float | None:
        v = raw.get(key)
        if v is None or str(v).lower() in ("-inf", "inf", "nan"):
            return None
        return float(v)

    return {
        "integrated_lufs": _flt("input_i"),
        "true_peak_dbfs": _flt("input_tp"),
        "lra_lu": _flt("input_lra"),
        "threshold_lufs": _flt("input_thresh"),
        "raw_input_i": raw.get("input_i"),
        "raw_input_tp": raw.get("input_tp"),
    }


def deep_decode_check(path: Path) -> dict[str, Any]:
    """Run a strict full-file FFmpeg decode check (-v error -xerror) to detect corrupt packets."""
    ffmpeg = require_binary("ffmpeg")
    res = _run_tool([
        ffmpeg,
        "-nostdin",
        "-v", "error",
        "-xerror",
        "-i", str(path),
        "-f", "null",
        "-",
    ])
    err_lines = [ln.strip() for ln in res.stderr.splitlines() if ln.strip()]
    return {
        "clean": res.returncode == 0 and len(err_lines) == 0,
        "exit_code": res.returncode,
        "error_lines": err_lines[:20],
    }


def build_contact_sheet(path: Path, out_image: Path, duration_s: float) -> Path:
    """Extract 5 evenly spaced keyframes (0%, 25%, 50%, 75%, 96%) into a 5x1 horizontal strip."""
    ffmpeg = require_binary("ffmpeg")
    out_image.parent.mkdir(parents=True, exist_ok=True)
    dur = max(duration_s, 0.5)
    stamps = [0.0, dur * 0.25, dur * 0.50, dur * 0.75, max(0.0, dur * 0.96)]

    # Build a clean single-command FFmpeg filtergraph using 5 fast seeks
    cmd: list[str] = [ffmpeg, "-nostdin", "-y", "-v", "error"]
    for t in stamps:
        cmd.extend(["-ss", f"{t:.3f}", "-i", str(path)])
    filter_parts = [f"[{i}:v]scale=320:-2,setsar=1[v{i}]" for i in range(5)]
    hstack = "".join(f"[v{i}]" for i in range(5)) + "hstack=inputs=5[out]"
    cmd.extend([
        "-filter_complex", ";".join(filter_parts) + ";" + hstack,
        "-map", "[out]",
        "-frames:v", "1",
        str(out_image),
    ])
    res = _run_tool(cmd)
    if res.returncode != 0 or not out_image.exists():
        raise RuntimeError(f"Contact sheet generation failed: {res.stderr.strip()}")
    return out_image


def inspect_media(
    path: Path,
    *,
    preset: str = "youtube",
    deep_decode: bool = False,
    contact_sheet: Path | None = None,
    require_captions: bool = False,
    max_cps: float = 21.0,
) -> dict[str, Any]:
    """Run full offline media QC audit (streams, EBU R128 loudness, sync, captions, optional decode & contact sheet)."""
    if preset not in LOUDNESS_PRESETS:
        raise ValueError(f"Unknown loudness preset {preset!r}; choose from {sorted(LOUDNESS_PRESETS)}")
    path = path.resolve()
    spec = LOUDNESS_PRESETS[preset]

    probe = probe_media(path)
    issues: list[dict[str, str]] = []

    loudness = None
    if probe["audio"] is not None:
        loudness = measure_loudness(path)
        lufs = loudness["integrated_lufs"]
        tp = loudness["true_peak_dbfs"]
        if lufs is None:
            issues.append({
                "severity": "ERROR",
                "code": "SILENT_AUDIO",
                "message": "Audio stream measured as complete silence (-inf LUFS).",
            })
        else:
            if lufs < spec["min_lufs"]:
                issues.append({
                    "severity": "WARN",
                    "code": "AUDIO_TOO_QUIET",
                    "message": f"Integrated loudness {lufs:.1f} LUFS is quieter than {preset} floor ({spec['min_lufs']:.1f} LUFS).",
                })
            elif lufs > spec["max_lufs"]:
                issues.append({
                    "severity": "ERROR",
                    "code": "AUDIO_TOO_LOUD",
                    "message": f"Integrated loudness {lufs:.1f} LUFS exceeds {preset} ceiling ({spec['max_lufs']:.1f} LUFS).",
                })
        if tp is not None and tp > spec["max_tp_dbfs"]:
            issues.append({
                "severity": "ERROR",
                "code": "TRUE_PEAK_CLIPPING",
                "message": f"True peak {tp:.2f} dBFS exceeds {spec['max_tp_dbfs']:.1f} dBFS ceiling (distortion/clipping risk).",
            })
    else:
        issues.append({
            "severity": "WARN",
            "code": "NO_AUDIO_STREAM",
            "message": "No audio stream present in media file.",
        })

    if probe["av_drift_s"] is not None and probe["av_drift_s"] > 0.35:
        issues.append({
            "severity": "WARN",
            "code": "AV_DURATION_DRIFT",
            "message": f"Video and audio stream durations differ by {probe['av_drift_s']:.3f}s.",
        })

    if probe["video"] and probe["video"].get("vfr_suspected"):
        issues.append({
            "severity": "WARN",
            "code": "VFR_SUSPECTED",
            "message": f"Variable frame rate suspected (avg {probe['video']['avg_fps']} fps vs nominal {probe['video']['r_fps']} fps).",
        })

    decode_rep = None
    if deep_decode:
        decode_rep = deep_decode_check(path)
        if not decode_rep["clean"]:
            issues.append({
                "severity": "ERROR",
                "code": "DECODE_ERROR",
                "message": f"Strict FFmpeg decode check failed ({len(decode_rep['error_lines'])} errors).",
            })

    # Caption accessibility check (embedded streams + sidecar .srt/.vtt)
    sidecars = find_sidecar_captions(path)
    caption_audits: list[dict[str, Any]] = []
    for sc in sidecars:
        audit = audit_captions(sc.read_text(encoding="utf-8", errors="replace"), max_cps=max_cps)
        audit["file"] = sc.name
        caption_audits.append(audit)
        if not audit["passed"]:
            issues.append({
                "severity": "ERROR",
                "code": "CAPTION_ACCESSIBILITY_ERROR",
                "message": f"Sidecar captions {sc.name} failed accessibility check ({audit['errors']} errors).",
            })

    has_any_captions = probe["subtitle_stream_count"] > 0 or len(sidecars) > 0
    if require_captions and not has_any_captions:
        issues.append({
            "severity": "ERROR",
            "code": "MISSING_CAPTIONS",
            "message": "No embedded subtitle track or matching .srt/.vtt sidecar found (--require-captions).",
        })

    sheet_path_str = None
    if contact_sheet is not None and probe["video"] is not None and probe["duration_s"]:
        built = build_contact_sheet(path, contact_sheet, probe["duration_s"])
        sheet_path_str = built.name

    error_count = sum(1 for x in issues if x["severity"] == "ERROR")
    warn_count = sum(1 for x in issues if x["severity"] == "WARN")

    return {
        "schema": "nsp-media-check.inspect.v1",
        "timestamp_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "file_name": path.name,
        "sha256": sha256_file(path),
        "preset": preset,
        "preset_bounds": spec,
        "passed": error_count == 0,
        "errors": error_count,
        "warnings": warn_count,
        "probe": probe,
        "loudness": loudness,
        "deep_decode": decode_rep,
        "captions": {
            "embedded_tracks": probe["subtitle_stream_count"],
            "sidecars_checked": caption_audits,
            "has_any_captions": has_any_captions,
        },
        "contact_sheet": sheet_path_str,
        "issues": issues,
    }


def render_markdown_report(rep: dict[str, Any]) -> str:
    """Render a concise Markdown QC receipt."""
    status = "PASS" if rep["passed"] else "FAIL"
    p = rep["probe"]
    ld = rep.get("loudness") or {}
    lines = [
        f"# Media QC Report: `{rep['file_name']}` — **{status}**",
        "",
        f"- **Timestamp (UTC):** `{rep['timestamp_utc']}`",
        f"- **SHA-256:** `{rep['sha256']}`",
        f"- **Preset:** `{rep['preset']}` | **Errors:** `{rep['errors']}` | **Warnings:** `{rep['warnings']}`",
        f"- **Duration:** `{p.get('duration_s')} s` | **Size:** `{p.get('size_bytes')} B`",
    ]
    if p.get("video"):
        v = p["video"]
        lines.append(f"- **Video:** `{v['codec']}` `{v['width']}x{v['height']}` @ `{v['avg_fps']} fps`")
    if p.get("audio"):
        a = p["audio"]
        lines.append(f"- **Audio:** `{a['codec']}` `{a['sample_rate']} Hz` `{a['channels']} ch`")
    if ld:
        lines.append(
            f"- **EBU R128 Loudness:** `{ld.get('integrated_lufs')} LUFS` | "
            f"**True Peak:** `{ld.get('true_peak_dbfs')} dBFS` | **LRA:** `{ld.get('lra_lu')} LU`"
        )
    lines.append("")
    if rep["issues"]:
        lines.append("## Findings")
        lines.append("")
        for iss in rep["issues"]:
            lines.append(f"- **[{iss['severity']}]** `{iss['code']}` — {iss['message']}")
    else:
        lines.append("All checked audio, stream, and caption gates passed cleanly.")
    lines.append("")
    return "\n".join(lines)
