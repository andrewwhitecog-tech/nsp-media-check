"""Unit and real FFmpeg integration tests for nsp-media-check."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from nsp_media_check.captions import audit_captions
from nsp_media_check.cli import main
from nsp_media_check.probe import inspect_media

HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def test_captions_valid_srt_passes():
    srt = (
        "1\n"
        "00:00:00,500 --> 00:00:03,000\n"
        "Welcome to the community workshop.\n\n"
        "2\n"
        "00:00:03,200 --> 00:00:06,000\n"
        "Every lesson includes readable captions.\n"
    )
    rep = audit_captions(srt)
    assert rep["format"] == "srt"
    assert rep["cue_count"] == 2
    assert rep["passed"] is True
    assert rep["errors"] == 0
    assert rep["warnings"] == 0


def test_captions_webvtt_catches_overlap_fast_reading_and_lines():
    vtt = (
        "WEBVTT\n\n"
        "NOTE internal note ignored\n\n"
        "00:00.500 --> 00:02.000\n"
        "Line one\n"
        "Line two\n"
        "Line three\n\n"
        "00:01.500 --> 00:02.000\n"
        "This caption has way too many characters packed into half a second to read comfortably.\n"
    )
    rep = audit_captions(vtt)
    assert rep["format"] == "vtt"
    assert rep["passed"] is False
    codes = {iss["code"] for iss in rep["issues"]}
    assert "TIMESTAMP_OVERLAP" in codes
    assert "TOO_MANY_LINES" in codes
    assert "READING_SPEED_TOO_FAST" in codes


def test_captions_cli_exit_codes(tmp_path: Path):
    good = tmp_path / "good.srt"
    good.write_text("1\n00:00:00,000 --> 00:00:02,500\nClear accessible text.\n", encoding="utf-8")
    assert main(["captions", str(good), "--fail-on-error"]) == 0

    bad = tmp_path / "bad.srt"
    bad.write_text("1\n00:00:03,000 --> 00:00:01,000\nBackwards timing.\n", encoding="utf-8")
    assert main(["captions", str(bad), "--fail-on-error"]) == 2


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg/ffprobe not installed on PATH")
def test_ffmpeg_inspect_video_loudness_contact_sheet_and_captions(tmp_path: Path):
    mp4 = tmp_path / "sample_lesson.mp4"
    # Synthesize a real 3-second 320x180 H.264 video + 440Hz tone scaled near -14 LUFS
    res = subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "testsrc=duration=3:size=320x180:rate=24",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=3:sample_rate=48000",
            "-af", "volume=+6dB,aformat=channel_layouts=stereo",
            "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k",
            "-shortest",
            str(mp4),
        ],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stderr

    # Add a valid matching sidecar .srt
    (tmp_path / "sample_lesson.srt").write_text(
        "1\n00:00:00,200 --> 00:00:02,800\nAccessible lesson audio test.\n",
        encoding="utf-8",
    )

    sheet = tmp_path / "contact_sheet.jpg"
    json_out = tmp_path / "qc.json"
    md_out = tmp_path / "qc.md"

    rc = main([
        "inspect", str(mp4),
        "--preset", "youtube",
        "--deep-decode",
        "--contact-sheet", str(sheet),
        "--require-captions",
        "--json-out", str(json_out),
        "--md-out", str(md_out),
        "--fail-on-error",
    ])
    assert rc == 0
    assert sheet.is_file() and sheet.stat().st_size > 1000
    assert md_out.is_file()
    rep = json.loads(json_out.read_text(encoding="utf-8"))
    assert rep["passed"] is True
    assert len(rep["sha256"]) == 64
    assert rep["deep_decode"]["clean"] is True
    assert rep["captions"]["has_any_captions"] is True
    assert rep["loudness"]["integrated_lufs"] is not None
    assert -16.5 <= rep["loudness"]["integrated_lufs"] <= -10.0


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg/ffprobe not installed on PATH")
def test_ffmpeg_detects_silent_audio_as_error(tmp_path: Path):
    wav = tmp_path / "dead_air.wav"
    res = subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
            "-t", "2",
            str(wav),
        ],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stderr
    rep = inspect_media(wav, preset="podcast")
    assert rep["passed"] is False
    codes = {iss["code"] for iss in rep["issues"]}
    assert "SILENT_AUDIO" in codes
