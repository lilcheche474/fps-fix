#!/usr/bin/env python3
"""fps-fix: detect and repair videos slowed down (or sped up) by
frame-rate mismatch during export.

A common real-world failure: footage shot at 60 fps is exported from a
mobile editor (CapCut / 剪映 and friends) with a 30 fps export setting
that keeps every frame instead of dropping half of them. The result is a
file that plays at half speed: duration doubles, speech drags and drops
in pitch, even though the preview inside the editor looked normal.

fps-fix probes such files, explains the likely mismatch factor, and
re-times video (setpts) and audio (atempo) back to real speed.

Stdlib only. Requires ffmpeg and ffprobe on PATH.
"""

from __future__ import annotations

import argparse
import json
import math
import shutil
import subprocess
import sys
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

__version__ = "0.1.0"

# Common slowdown factors caused by fps / sample-rate mismatches, as
# (factor, plain-language explanation). Factor > 1 means the file plays
# slower than real time and must be sped up by that factor.
COMMON_FACTORS = [
    (4.0, "120fps slow-motion footage exported frame-by-frame at 30fps "
          "(or 60fps exported at 15fps): 4x too slow"),
    (2.0, "60fps footage exported frame-by-frame at 30fps "
          "(or 30fps at 15fps): 2x too slow"),
    (1.25, "30fps footage interpreted as 24fps: 25% too slow"),
    (48000 / 44100, "48kHz audio mislabelled/played as 44.1kHz: "
                    "~8.8% too slow, pitch drops"),
    (25 / 24, "25fps footage interpreted as 24fps: ~4.2% too slow"),
    (0.5, "30fps footage exported frame-by-frame at 60fps: 2x too fast"),
    (0.8, "24fps footage interpreted as 30fps: 25% too fast"),
    (44100 / 48000, "44.1kHz audio mislabelled/played as 48kHz: "
                    "~8.1% too fast, pitch rises"),
    (24 / 25, "24fps footage interpreted as 25fps: ~4% too fast"),
]


class FpsFixError(Exception):
    """User-facing error; message is printed without a traceback."""


@dataclass
class ProbeResult:
    path: Path
    duration: float
    width: int | None
    height: int | None
    avg_fps: float | None
    r_fps: float | None
    frame_count: int | None
    has_audio: bool
    sample_rate: int | None
    channels: int | None
    video_codec: str | None
    audio_codec: str | None


def require_tools() -> None:
    missing = [t for t in ("ffmpeg", "ffprobe") if shutil.which(t) is None]
    if missing:
        raise FpsFixError(
            f"required tool(s) not found on PATH: {', '.join(missing)}. "
            "Install ffmpeg (https://ffmpeg.org/download.html) and retry."
        )


def _parse_rate(value: str | None) -> float | None:
    if not value:
        return None
    try:
        frac = Fraction(value)
    except (ValueError, ZeroDivisionError):
        return None
    return float(frac) if frac else None


def probe(path: Path) -> ProbeResult:
    """Run ffprobe on *path* and return the fields fps-fix cares about."""
    if not path.is_file():
        raise FpsFixError(f"file not found: {path}")
    require_tools()
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries",
        "stream=codec_type,codec_name,width,height,r_frame_rate,"
        "avg_frame_rate,sample_rate,channels,nb_frames,duration",
        "-show_entries", "format=duration",
        "-of", "json",
        str(path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise FpsFixError(
            f"ffprobe failed for {path}: {proc.stderr.strip() or 'unknown error'}"
        )
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise FpsFixError(f"could not parse ffprobe output for {path}: {exc}")

    video = next((s for s in data.get("streams", [])
                  if s.get("codec_type") == "video"), None)
    audio = next((s for s in data.get("streams", [])
                  if s.get("codec_type") == "audio"), None)
    if video is None:
        raise FpsFixError(f"no video stream found in {path}")

    duration = None
    fmt_duration = data.get("format", {}).get("duration")
    for candidate in (fmt_duration, video.get("duration")):
        if candidate is not None:
            try:
                duration = float(candidate)
                break
            except (TypeError, ValueError):
                continue
    if duration is None or duration <= 0:
        raise FpsFixError(f"could not determine duration of {path}")

    frame_count = None
    if video.get("nb_frames") is not None:
        try:
            frame_count = int(video["nb_frames"])
        except (TypeError, ValueError):
            frame_count = None

    sample_rate = None
    channels = None
    if audio is not None:
        if audio.get("sample_rate") is not None:
            try:
                sample_rate = int(audio["sample_rate"])
            except (TypeError, ValueError):
                sample_rate = None
        if audio.get("channels") is not None:
            try:
                channels = int(audio["channels"])
            except (TypeError, ValueError):
                channels = None

    return ProbeResult(
        path=path,
        duration=duration,
        width=video.get("width"),
        height=video.get("height"),
        avg_fps=_parse_rate(video.get("avg_frame_rate")),
        r_fps=_parse_rate(video.get("r_frame_rate")),
        frame_count=frame_count,
        has_audio=audio is not None,
        sample_rate=sample_rate,
        channels=channels,
        video_codec=video.get("codec_name"),
        audio_codec=audio.get("codec_name") if audio else None,
    )


def snap_factor(factor: float, tolerance: float = 0.03) -> tuple[float, str | None]:
    """Snap *factor* to the nearest common mismatch factor.

    Returns (factor_to_use, explanation_or_None). Snapping happens only
    when the relative difference is within *tolerance* (default 3%).
    """
    if factor <= 0:
        raise FpsFixError(f"speed factor must be positive, got {factor}")
    best = min(COMMON_FACTORS, key=lambda item: abs(item[0] - factor) / item[0])
    if abs(best[0] - factor) / best[0] <= tolerance:
        return best[0], best[1]
    return factor, None


def atempo_chain(factor: float) -> str:
    """Build an ffmpeg atempo filter chain for an arbitrary factor.

    A single atempo filter only accepts 0.5-2.0, so larger factors are
    split into a chain, e.g. 4.0 -> "atempo=2.0,atempo=2.0".
    """
    if factor <= 0:
        raise FpsFixError(f"speed factor must be positive, got {factor}")
    parts: list[float] = []
    remaining = factor
    while remaining > 2.0:
        parts.append(2.0)
        remaining /= 2.0
    while remaining < 0.5:
        parts.append(0.5)
        remaining /= 0.5
    parts.append(remaining)
    return ",".join(f"atempo={p:.6g}" for p in parts)


def derive_factor(
    speed: float | None,
    from_fps: float | None,
    to_fps: float | None,
    target_duration: float | None,
    actual_duration: float,
) -> float:
    """Resolve the speed factor from the mutually exclusive CLI options."""
    given = sum(x is not None for x in (speed, from_fps, target_duration))
    if given == 0:
        raise FpsFixError(
            "specify one of --speed, --from-fps/--to-fps, or --target-duration"
        )
    if given > 1:
        raise FpsFixError(
            "--speed, --from-fps/--to-fps and --target-duration are "
            "mutually exclusive"
        )
    if speed is not None:
        if speed <= 0 or not math.isfinite(speed):
            raise FpsFixError(f"invalid --speed value: {speed}")
        return speed
    if from_fps is not None:
        if to_fps is None:
            raise FpsFixError("--from-fps requires --to-fps")
        if from_fps <= 0 or to_fps <= 0:
            raise FpsFixError("--from-fps and --to-fps must be positive")
        # Footage shot at from_fps but exported frame-by-frame at to_fps
        # plays from_fps/to_fps times too slow.
        return from_fps / to_fps
    assert target_duration is not None
    if target_duration <= 0:
        raise FpsFixError("--target-duration must be positive")
    return actual_duration / target_duration


def fix(
    path: Path,
    factor: float,
    output: Path | None = None,
    out_fps: float | None = None,
    crf: int = 20,
    preset: str = "medium",
) -> Path:
    """Re-time *path* by *factor* (>1 speeds up) and return output path."""
    if factor <= 0 or not math.isfinite(factor):
        raise FpsFixError(f"invalid speed factor: {factor}")
    info = probe(path)
    if output is None:
        output = path.with_name(path.stem + ".fixed.mp4")
    if output.resolve() == path.resolve():
        raise FpsFixError("output path must differ from input (never overwrite)")

    video_filter = f"setpts={1.0 / factor:.8g}*PTS"
    cmd = ["ffmpeg", "-v", "error", "-y", "-i", str(path)]
    if info.has_audio:
        filter_complex = (
            f"[0:v]{video_filter}[v];[0:a]{atempo_chain(factor)}[a]"
        )
        cmd += ["-filter_complex", filter_complex,
                "-map", "[v]", "-map", "[a]"]
    else:
        cmd += ["-filter_complex", f"[0:v]{video_filter}[v]",
                "-map", "[v]", "-an"]
    if out_fps is not None:
        if out_fps <= 0:
            raise FpsFixError("--fps must be positive")
        cmd += ["-r", f"{out_fps:g}"]
    cmd += ["-c:v", "libx264", "-preset", preset, "-crf", str(crf)]
    if info.has_audio:
        cmd += ["-c:a", "aac", "-b:a", "128k"]
    cmd += [str(output)]

    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise FpsFixError(
            f"ffmpeg failed: {proc.stderr.strip() or 'unknown error'}"
        )
    return output


def format_probe(info: ProbeResult) -> str:
    lines = [
        f"file:        {info.path}",
        f"duration:    {info.duration:.3f}s",
        f"resolution:  {info.width}x{info.height}"
        if info.width and info.height else "resolution:  unknown",
        f"video codec: {info.video_codec or 'unknown'}",
        "fps (avg):   " + (f"{info.avg_fps:.3f}" if info.avg_fps else "unknown"),
        "fps (r):     " + (f"{info.r_fps:.3f}" if info.r_fps else "unknown"),
        "frames:      " + (str(info.frame_count)
                           if info.frame_count is not None else "unknown"),
    ]
    if info.has_audio:
        lines.append(
            f"audio:       {info.audio_codec or 'unknown'}, "
            f"{info.sample_rate or '?'} Hz, {info.channels or '?'} channel(s)"
        )
    else:
        lines.append("audio:       none")
    lines += ["", "If playback speed looks wrong, likely causes:"]
    for factor, explanation in COMMON_FACTORS:
        corrected = info.duration / factor
        lines.append(
            f"  x{factor:.4g} -> {corrected:.2f}s : {explanation}"
        )
    lines += [
        "",
        "Tip: compare the duration above with what the editor timeline "
        "showed. actual/expected = the factor to pass to `fps-fix fix "
        "--speed`, or use `fps-fix auto --expected-duration <seconds>`.",
    ]
    return "\n".join(lines)


def _add_fix_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("-o", "--output", type=Path, default=None,
                        help="output file (default: <name>.fixed.mp4)")
    parser.add_argument("--fps", type=float, default=None,
                        help="output frame rate (default: keep timing only)")
    parser.add_argument("--crf", type=int, default=20,
                        help="x264 CRF quality (default: 20)")
    parser.add_argument("--preset", default="medium",
                        help="x264 preset (default: medium)")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fps-fix",
        description="Detect and fix videos slowed down (or sped up) by "
                    "frame-rate mismatch during export.",
    )
    parser.add_argument("--version", action="version",
                        version=f"fps-fix {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_probe = sub.add_parser("probe", help="inspect a file and list "
                                           "likely slowdown factors")
    p_probe.add_argument("file", type=Path)

    p_fix = sub.add_parser("fix", help="re-time a file by a known factor")
    p_fix.add_argument("file", type=Path)
    p_fix.add_argument("--speed", type=float, default=None,
                       help="speed factor, e.g. 2 for a 2x-too-slow file")
    p_fix.add_argument("--from-fps", type=float, default=None,
                       help="fps the footage was shot at")
    p_fix.add_argument("--to-fps", type=float, default=None,
                       help="fps it was exported frame-by-frame at")
    p_fix.add_argument("--target-duration", type=float, default=None,
                       help="desired duration in seconds")
    _add_fix_options(p_fix)

    p_auto = sub.add_parser("auto", help="derive the factor from the "
                                         "expected duration and fix")
    p_auto.add_argument("file", type=Path)
    p_auto.add_argument("--expected-duration", type=float, required=True,
                        help="duration the editor timeline showed, in seconds")
    p_auto.add_argument("--no-snap", action="store_true",
                        help="do not snap to a common factor")
    _add_fix_options(p_auto)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "probe":
            print(format_probe(probe(args.file)))
            return 0

        info = probe(args.file)
        if args.command == "fix":
            factor = derive_factor(args.speed, args.from_fps, args.to_fps,
                                   args.target_duration, info.duration)
        else:  # auto
            if args.expected_duration <= 0:
                raise FpsFixError("--expected-duration must be positive")
            raw = info.duration / args.expected_duration
            if args.no_snap:
                factor, explanation = raw, None
            else:
                factor, explanation = snap_factor(raw)
            print(f"actual {info.duration:.3f}s / expected "
                  f"{args.expected_duration:.3f}s = factor {raw:.4g}")
            if explanation:
                print(f"snapped to x{factor:.4g}: {explanation}")
            elif factor != raw:
                print(f"using factor x{factor:.4g}")

        output = fix(args.file, factor, output=args.output,
                     out_fps=args.fps, crf=args.crf, preset=args.preset)
        result = probe(output)
        print(f"fixed x{factor:.4g}: {info.duration:.3f}s -> "
              f"{result.duration:.3f}s")
        print(f"wrote {output}")
        return 0
    except FpsFixError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
