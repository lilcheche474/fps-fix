"""Tests for fps-fix. Pure-function tests always run; the end-to-end
test generates a synthetic video with ffmpeg lavfi and is skipped when
ffmpeg/ffprobe are unavailable. No network required."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import fps_fix
from fps_fix import FpsFixError, atempo_chain, derive_factor, snap_factor

HAS_FFMPEG = shutil.which("ffmpeg") and shutil.which("ffprobe")


# --- pure functions -------------------------------------------------------

def test_snap_exact_common_factor():
    factor, why = snap_factor(2.0)
    assert factor == 2.0
    assert why is not None


def test_snap_within_tolerance():
    factor, _ = snap_factor(1.98)  # within 3% of 2.0
    assert factor == 2.0


def test_snap_outside_tolerance_keeps_raw():
    factor, why = snap_factor(1.7)
    assert factor == 1.7
    assert why is None


def test_snap_sample_rate_factor():
    factor, _ = snap_factor(1.088)
    assert factor == pytest.approx(48000 / 44100)


def test_snap_rejects_non_positive():
    with pytest.raises(FpsFixError):
        snap_factor(0)


def test_atempo_chain_single():
    assert atempo_chain(1.5) == "atempo=1.5"
    assert atempo_chain(0.5) == "atempo=0.5"
    assert atempo_chain(2.0) == "atempo=2"


def test_atempo_chain_large_factor():
    assert atempo_chain(4.0) == "atempo=2,atempo=2"
    assert atempo_chain(3.0) == "atempo=2,atempo=1.5"


def test_atempo_chain_small_factor():
    assert atempo_chain(0.25) == "atempo=0.5,atempo=0.5"


def test_atempo_chain_rejects_non_positive():
    with pytest.raises(FpsFixError):
        atempo_chain(-1)


def test_derive_factor_from_speed():
    assert derive_factor(2.0, None, None, None, 55.0) == 2.0


def test_derive_factor_from_fps_pair():
    assert derive_factor(None, 60, 30, None, 55.0) == 2.0
    assert derive_factor(None, 120, 30, None, 55.0) == 4.0


def test_derive_factor_from_target_duration():
    assert derive_factor(None, None, None, 27.5, 55.0) == 2.0


def test_derive_factor_errors():
    with pytest.raises(FpsFixError):
        derive_factor(None, None, None, None, 55.0)      # nothing given
    with pytest.raises(FpsFixError):
        derive_factor(2.0, 60, 30, None, 55.0)           # mutually exclusive
    with pytest.raises(FpsFixError):
        derive_factor(None, 60, None, None, 55.0)        # missing --to-fps
    with pytest.raises(FpsFixError):
        derive_factor(-2.0, None, None, None, 55.0)      # invalid speed
    with pytest.raises(FpsFixError):
        derive_factor(None, None, None, 0, 55.0)         # invalid target


# --- end to end -----------------------------------------------------------

def _make_video(path: Path, seconds: float = 4.0, fps: int = 60,
                with_audio: bool = True) -> None:
    cmd = ["ffmpeg", "-v", "error", "-y",
           "-f", "lavfi", "-i",
           f"testsrc=duration={seconds}:size=320x240:rate={fps}"]
    if with_audio:
        cmd += ["-f", "lavfi", "-i",
                f"sine=frequency=440:duration={seconds}",
                "-shortest"]
    cmd += ["-c:v", "libx264", "-preset", "ultrafast", str(path)]
    subprocess.run(cmd, check=True)


def _slow_down(src: Path, dst: Path, factor: float = 2.0) -> None:
    """Simulate the export bug: keep every frame, stretch timestamps."""
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", str(src),
         "-filter_complex",
         f"[0:v]setpts={factor}*PTS[v];"
         f"[0:a]atempo={1 / factor}[a]",
         "-map", "[v]", "-map", "[a]", "-r", "30",
         "-c:v", "libx264", "-preset", "ultrafast", str(dst)],
        check=True,
    )


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg/ffprobe not available")
def test_end_to_end_slowed_video_restored(tmp_path):
    original = tmp_path / "original.mp4"
    slowed = tmp_path / "slowed.mp4"
    _make_video(original, seconds=4.0, fps=60)
    _slow_down(original, slowed, factor=2.0)

    slowed_info = fps_fix.probe(slowed)
    assert slowed_info.duration == pytest.approx(8.0, abs=0.5)
    assert slowed_info.has_audio

    fixed = fps_fix.fix(slowed, 2.0)
    assert fixed.name == "slowed.fixed.mp4"
    fixed_info = fps_fix.probe(fixed)
    assert fixed_info.duration == pytest.approx(4.0, abs=0.5)


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg/ffprobe not available")
def test_auto_factor_snapping(tmp_path):
    original = tmp_path / "original.mp4"
    slowed = tmp_path / "slowed.mp4"
    _make_video(original, seconds=3.0, fps=60)
    _slow_down(original, slowed, factor=2.0)

    info = fps_fix.probe(slowed)
    raw = info.duration / 3.0
    factor, why = snap_factor(raw)
    assert factor == 2.0
    assert why is not None


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg/ffprobe not available")
def test_fix_without_audio_stream(tmp_path):
    silent = tmp_path / "silent.mp4"
    _make_video(silent, seconds=2.0, fps=30, with_audio=False)
    fixed = fps_fix.fix(silent, 2.0)
    info = fps_fix.probe(fixed)
    assert not info.has_audio
    assert info.duration == pytest.approx(1.0, abs=0.4)


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg/ffprobe not available")
def test_fix_never_overwrites_input(tmp_path):
    video = tmp_path / "clip.mp4"
    _make_video(video, seconds=1.0, fps=30)
    with pytest.raises(FpsFixError):
        fps_fix.fix(video, 2.0, output=video)


def test_probe_missing_file():
    with pytest.raises(FpsFixError):
        fps_fix.probe(Path("/nonexistent/definitely-not-here.mp4"))


def test_cli_probe_missing_file_returns_error(capsys):
    assert fps_fix.main(["probe", "/nonexistent/nope.mp4"]) == 1
    assert "error:" in capsys.readouterr().err
