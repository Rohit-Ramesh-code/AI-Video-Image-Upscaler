"""Frame interpolation: 2x–5x, optional slow motion, optional scene-cut skip.

The neural path is RIFE v4.6 via the open rife-ncnn-vulkan build under
tools/rife (MIT). ffmpeg minterpolate is the fallback when that binary
cannot run. Winxvideo model bytes are not read.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Callable

from xraienhance.catalog import project_root
from xraienhance.ffmpeg_io import FfmpegError, decode_rgb24, ffmpeg_path, ffprobe_path, probe

FACTORS = (2, 3, 4, 5)
DEFAULT_FACTOR = 2
DEFAULT_SLOW_MOTION = False
DEFAULT_SKIP_SCENE_CHANGES = True
SCENE_CUT_THRESHOLD = 0.30

# Section checkbox stays off until the UI enables it. Inner control defaults
# match the Winxvideo interpolation panel: 2X, slow motion off, skip cuts on.
UI_DEFAULTS = {
    "enabled": False,
    "factor": DEFAULT_FACTOR,
    "slow_motion": DEFAULT_SLOW_MOTION,
    "skip_scene_changes": DEFAULT_SKIP_SCENE_CHANGES,
}

ProgressCb = Callable[[dict], None]
_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


class InterpolationError(RuntimeError):
    pass


def output_fps(input_fps: float, factor: int, slow_motion: bool) -> float:
    """Frame rate to stamp on the file. Slow motion keeps the input rate."""
    factor = require_factor(factor)
    if input_fps <= 0:
        raise ValueError("input fps must be positive")
    return float(input_fps) if slow_motion else float(input_fps) * factor


def duration_scale(factor: int, slow_motion: bool) -> float:
    """How many times longer the output plays. 1 when the rate goes up."""
    factor = require_factor(factor)
    return float(factor) if slow_motion else 1.0


def output_frame_count(n_frames: int, factor: int) -> int:
    if n_frames < 1:
        raise ValueError("frame count must be positive")
    return n_frames * require_factor(factor)


def require_factor(factor: int) -> int:
    if isinstance(factor, bool) or factor not in FACTORS:
        raise ValueError(f"factor must be one of {FACTORS}")
    return int(factor)


def atempo_chain(factor: int) -> str:
    """ffmpeg atempo graph whose product is 1/factor. Each stage is in [0.5, 2]."""
    factor = require_factor(factor)
    remaining = 1.0 / factor
    stages: list[float] = []
    while remaining < 0.5 - 1e-12:
        stages.append(0.5)
        remaining /= 0.5
    stages.append(remaining)
    return ",".join(f"atempo={stage:.8f}" for stage in stages)


def rubberband_filter(factor: int) -> str:
    """Slow the track by `factor` and leave pitch alone."""
    factor = require_factor(factor)
    return f"rubberband=tempo={1.0 / factor:.8f}:pitch=1"


def gap_actions(factor: int, hard_cut: bool, skip_scene_changes: bool) -> list[str]:
    """One label per in-between picture. 'hold' does not mix the two sides."""
    factor = require_factor(factor)
    kind = "hold" if skip_scene_changes and hard_cut else "blend"
    return [kind] * (factor - 1)


def shot_ranges(
    n_frames: int,
    hard_cuts: list[bool] | tuple[bool, ...],
    skip_scene_changes: bool,
) -> list[tuple[int, int]]:
    """Half-open ranges of frames that may be blended with their neighbors."""
    if n_frames < 1:
        raise ValueError("frame count must be positive")
    if len(hard_cuts) != n_frames - 1:
        raise ValueError("hard_cuts must have one flag per gap")
    if not skip_scene_changes:
        return [(0, n_frames)]
    ranges: list[tuple[int, int]] = []
    start = 0
    for index, cut in enumerate(hard_cuts):
        if cut:
            ranges.append((start, index + 1))
            start = index + 1
    ranges.append((start, n_frames))
    return ranges


def plan_timeline(
    n_frames: int,
    factor: int,
    hard_cuts: list[bool] | tuple[bool, ...],
    skip_scene_changes: bool,
) -> list[dict]:
    """Output slots. Length is always n_frames * factor.

    Each slot is source, blend, or hold. A hold repeats `left` and does not
    read the next frame. Blends use timestep k/factor between left and right.
    The last factor-1 slots pad with the final frame so the count matches
    n_frames * factor (pair-wise interpolation alone ends factor-1 frames short).
    """
    factor = require_factor(factor)
    if n_frames < 1:
        raise ValueError("frame count must be positive")
    if len(hard_cuts) != n_frames - 1:
        raise ValueError("hard_cuts must have one flag per gap")
    slots: list[dict] = []
    for index in range(n_frames - 1):
        slots.append({"kind": "source", "left": index, "right": None, "t": 0.0})
        for step, action in enumerate(gap_actions(factor, bool(hard_cuts[index]), skip_scene_changes), start=1):
            hold = action == "hold"
            slots.append(
                {
                    "kind": action,
                    "left": index,
                    "right": None if hold else index + 1,
                    "t": 0.0 if hold else step / factor,
                }
            )
    last = n_frames - 1
    slots.append({"kind": "source", "left": last, "right": None, "t": 0.0})
    while len(slots) < n_frames * factor:
        slots.append({"kind": "hold", "left": last, "right": None, "t": 0.0})
    return slots


def is_hard_cut(prev: bytes, curr: bytes, threshold: float = SCENE_CUT_THRESHOLD) -> bool:
    """True when the mean absolute RGB change, scaled by 255, reaches `threshold`."""
    if not prev or len(prev) != len(curr):
        raise ValueError("frames must be the same non-empty size")
    import numpy as np

    left = np.frombuffer(prev, dtype=np.uint8)
    right = np.frombuffer(curr, dtype=np.uint8)
    limit = 480 * 270 * 3
    if left.size > limit:
        step = max(3, (left.size // limit) // 3 * 3)
        left = left[::step]
        right = right[::step]
        count = min(left.size, right.size)
        count -= count % 3
        left = left[:count]
        right = right[:count]
    delta = float(np.abs(left.astype(np.int16) - right.astype(np.int16)).mean()) / 255.0
    return delta >= threshold


def interpolate(
    input_path,
    output_path,
    *,
    factor: int = DEFAULT_FACTOR,
    slow_motion: bool = DEFAULT_SLOW_MOTION,
    skip_scene_changes: bool = DEFAULT_SKIP_SCENE_CHANGES,
    progress_cb: ProgressCb | None = None,
) -> str:
    """Write an interpolated MP4 and return its path.

    slow_motion False: fps * factor, duration unchanged.
    slow_motion True: fps unchanged, duration * factor, audio stretched.
    skip_scene_changes True: do not blend across hard cuts.
    """
    factor = require_factor(factor)
    source = Path(input_path)
    dest = Path(output_path)
    if not source.is_file():
        raise InterpolationError(f"input not found: {source}")
    info = probe(source)
    fps = float(info["fps"])
    width = int(info["width"])
    height = int(info["height"])
    out_fps = output_fps(fps, factor, slow_motion)
    _emit(
        progress_cb,
        {
            "event": "open",
            "width": width,
            "height": height,
            "fps": fps,
            "factor": factor,
            "slow_motion": bool(slow_motion),
            "skip_scene_changes": bool(skip_scene_changes),
            "output_fps": out_fps,
        },
    )
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="xrai-interp-") as temp_name:
        temp = Path(temp_name)
        frames_dir = temp / "in"
        frames_dir.mkdir()
        extracted = _extract_pngs(source, frames_dir)
        cuts = _detect_cuts(source, width, height, extracted)
        _emit(progress_cb, {"event": "detect", "frames": extracted, "cuts": sum(cuts)})
        out_frames = temp / "out"
        out_frames.mkdir()
        engine = "rife"
        try:
            _synthesize_rife(frames_dir, out_frames, extracted, factor, cuts, skip_scene_changes, height, progress_cb)
        except InterpolationError:
            engine = "minterpolate"
            _emit(progress_cb, {"event": "synthesize", "engine": engine, "factor": factor})
            video_only = temp / "video.mp4"
            encoder = _minterpolate_video(source, video_only, fps, factor, slow_motion, skip_scene_changes)
            _emit(progress_cb, {"event": "encode", "encoder": encoder})
            audio = _mux_audio(video_only, source, dest, slow_motion, factor)
            frame_count = output_frame_count(extracted, factor)
        else:
            _emit(progress_cb, {"event": "synthesize", "engine": engine, "factor": factor})
            video_only = temp / "video.mp4"
            encoder = _encode_pngs(out_frames, video_only, out_fps)
            _emit(progress_cb, {"event": "encode", "encoder": encoder})
            audio = _mux_audio(video_only, source, dest, slow_motion, factor)
            frame_count = len(list(out_frames.glob("*.png")))
    result = {
        "event": "done",
        "output": str(dest),
        "frames": frame_count,
        "engine": engine,
        "audio": audio,
        "factor": factor,
        "slow_motion": bool(slow_motion),
        "skip_scene_changes": bool(skip_scene_changes),
        "fps": out_fps,
    }
    _emit(progress_cb, result)
    return str(dest)


def _emit(progress_cb: ProgressCb | None, event: dict) -> None:
    if progress_cb is not None:
        progress_cb(event)


def _run(command: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        check=False,
        creationflags=_NO_WINDOW,
    )


def _tail(proc: subprocess.CompletedProcess[str]) -> str:
    text = (proc.stderr or proc.stdout or "").strip()
    return text[-800:]


def _extract_pngs(source: Path, frames_dir: Path) -> int:
    proc = _run(
        [
            ffmpeg_path(),
            "-nostdin",
            "-y",
            "-v",
            "error",
            "-i",
            str(source),
            "-fps_mode",
            "passthrough",
            "-an",
            "-start_number",
            "1",
            str(frames_dir / "%08d.png"),
        ]
    )
    if proc.returncode != 0:
        raise InterpolationError(_tail(proc) or "could not extract frames")
    count = len(list(frames_dir.glob("*.png")))
    if count < 1:
        raise InterpolationError("no video frames")
    return count


def _detect_cuts(source: Path, width: int, height: int, n_frames: int) -> list[bool]:
    cuts: list[bool] = []
    previous: bytes | None = None
    try:
        stream = decode_rgb24(source, width, height)
    except FfmpegError as exc:
        raise InterpolationError(str(exc)) from exc
    for frame in stream:
        if previous is not None:
            cuts.append(is_hard_cut(previous, frame))
        previous = frame
    if len(cuts) < n_frames - 1:
        cuts.extend([False] * (n_frames - 1 - len(cuts)))
    return cuts[: n_frames - 1]


def _rife_tool() -> tuple[Path, Path] | None:
    exe = project_root() / "tools" / "rife" / "rife-ncnn-vulkan-20221029-windows" / "rife-ncnn-vulkan.exe"
    model = exe.parent / "rife-v4.6"
    if exe.is_file() and (model / "flownet.param").is_file() and (model / "flownet.bin").is_file():
        return exe, model
    return None


def _synthesize_rife(
    frames_dir: Path,
    out_frames: Path,
    n_frames: int,
    factor: int,
    cuts: list[bool],
    skip_scene_changes: bool,
    height: int,
    progress_cb: ProgressCb | None,
) -> None:
    tool = _rife_tool()
    if tool is None:
        raise InterpolationError("rife-ncnn-vulkan is not installed")
    exe, model = tool
    cursor = 1
    ranges = shot_ranges(n_frames, cuts, skip_scene_changes)
    for segment_index, (start, end) in enumerate(ranges):
        count = end - start
        target = count * factor
        shot_out = out_frames.parent / f"shot-{segment_index}"
        if shot_out.exists():
            shutil.rmtree(shot_out)
        shot_out.mkdir()
        if count == 1:
            source_png = frames_dir / f"{start + 1:08d}.png"
            produced = [source_png] * target
        else:
            shot_in = out_frames.parent / f"shot-in-{segment_index}"
            if shot_in.exists():
                shutil.rmtree(shot_in)
            shot_in.mkdir()
            for offset in range(count):
                _link(frames_dir / f"{start + offset + 1:08d}.png", shot_in / f"{offset + 1:08d}.png")
            _run_rife(exe, model, shot_in, shot_out, target, height)
            produced = sorted(shot_out.glob("*.png"))
            if not produced:
                raise InterpolationError("rife wrote no frames")
            while len(produced) < target:
                produced.append(produced[-1])
            produced = produced[:target]
        for png in produced:
            _link(png, out_frames / f"{cursor:08d}.png")
            cursor += 1
        _emit(
            progress_cb,
            {"event": "frame", "stage": "synthesize", "index": segment_index, "count": len(ranges)},
        )
    if cursor - 1 != n_frames * factor:
        raise InterpolationError(f"expected {n_frames * factor} frames, got {cursor - 1}")


def _link(source: Path, dest: Path) -> None:
    if dest.exists():
        dest.unlink()
    try:
        os.link(source, dest)
    except OSError:
        shutil.copy2(source, dest)


def _run_rife(exe: Path, model: Path, shot_in: Path, shot_out: Path, target: int, height: int) -> None:
    def invoke(gpu_id: str) -> subprocess.CompletedProcess[str]:
        if shot_out.exists():
            shutil.rmtree(shot_out)
        shot_out.mkdir(parents=True, exist_ok=True)
        command = [
            str(exe),
            "-i",
            str(shot_in),
            "-o",
            str(shot_out),
            "-n",
            str(target),
            "-m",
            str(model),
            "-f",
            "%08d.png",
            "-g",
            gpu_id,
        ]
        if height >= 1080:
            command.append("-u")
        return _run(command, cwd=exe.parent)

    gpu = invoke("0")
    if gpu.returncode == 0 and any(shot_out.glob("*.png")):
        return
    cpu = invoke("-1")
    if cpu.returncode != 0 or not any(shot_out.glob("*.png")):
        detail = _tail(cpu) or _tail(gpu) or "rife failed"
        raise InterpolationError(detail)


def _encode_pngs(frames_dir: Path, video_only: Path, fps: float) -> str:
    pattern = str(frames_dir / "%08d.png")
    attempts = (
        ("h264_nvenc", ["-preset", "fast", "-rc", "vbr", "-cq", "21"]),
        ("libx264", ["-preset", "veryfast", "-crf", "18"]),
    )
    last = "no encoder attempted"
    for encoder, extra in attempts:
        if video_only.exists():
            video_only.unlink()
        proc = _run(
            [
                ffmpeg_path(),
                "-nostdin",
                "-y",
                "-v",
                "error",
                "-framerate",
                f"{fps:.6f}",
                "-start_number",
                "1",
                "-i",
                pattern,
                "-an",
                "-fps_mode",
                "passthrough",
                "-pix_fmt",
                "yuv420p",
                "-c:v",
                encoder,
                *extra,
                str(video_only),
            ]
        )
        if proc.returncode == 0 and video_only.is_file():
            return encoder
        last = _tail(proc) or f"{encoder} failed"
    raise InterpolationError(last)


def _minterpolate_video(
    source: Path,
    video_only: Path,
    fps: float,
    factor: int,
    slow_motion: bool,
    skip_scene_changes: bool,
) -> str:
    target = fps * factor
    scene = "fdiff" if skip_scene_changes else "none"
    filt = (
        f"minterpolate=fps={target:.6f}:mi_mode=mci:mc_mode=aobmc:me_mode=bidir:"
        f"vsbmc=1:scd={scene}:scd_threshold=10"
    )
    if slow_motion:
        filt += f",setpts={factor}*PTS"
    out_fps = output_fps(fps, factor, slow_motion)
    attempts = (
        ("h264_nvenc", ["-preset", "fast", "-rc", "vbr", "-cq", "21"]),
        ("libx264", ["-preset", "veryfast", "-crf", "18"]),
    )
    last = "minterpolate failed"
    for encoder, extra in attempts:
        if video_only.exists():
            video_only.unlink()
        proc = _run(
            [
                ffmpeg_path(),
                "-nostdin",
                "-y",
                "-v",
                "error",
                "-i",
                str(source),
                "-an",
                "-vf",
                filt,
                "-r",
                f"{out_fps:.6f}",
                "-pix_fmt",
                "yuv420p",
                "-c:v",
                encoder,
                *extra,
                str(video_only),
            ]
        )
        if proc.returncode == 0 and video_only.is_file():
            return encoder
        last = _tail(proc) or last
    raise InterpolationError(last)


def _has_audio(source: Path) -> bool:
    proc = _run(
        [
            ffprobe_path(),
            "-v",
            "error",
            "-select_streams",
            "a:0",
            "-show_entries",
            "stream=index",
            "-of",
            "csv=p=0",
            str(source),
        ]
    )
    return proc.returncode == 0 and bool(proc.stdout.strip())


def _mux_audio(video_only: Path, source: Path, dest: Path, slow_motion: bool, factor: int) -> str:
    if not _has_audio(source):
        if dest.exists():
            dest.unlink()
        video_only.replace(dest)
        return "none"
    if not slow_motion:
        if _mux(video_only, source, dest, None, "copy", shortest=True):
            return "copy"
        if _mux(video_only, source, dest, None, "aac", shortest=True):
            return "aac"
        raise InterpolationError("audio mux failed")
    # Video length is the master clock. -shortest would stop on the unstretched
    # input audio and drop the extra pictures. Pad or trim the stretched track
    # to the video instead.
    length = _format_duration(video_only)
    if _mux(video_only, source, dest, _fit_audio(rubberband_filter(factor), length), "aac", shortest=False):
        return "rubberband"
    if _mux(video_only, source, dest, _fit_audio(atempo_chain(factor), length), "aac", shortest=False):
        return "atempo"
    raise InterpolationError("slow-motion audio stretch failed")


def _fit_audio(stretch: str, duration: float) -> str:
    return f"{stretch},apad,atrim=0:{duration:.6f},asetpts=PTS-STARTPTS"


def _format_duration(path: Path) -> float:
    proc = _run(
        [
            ffprobe_path(),
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "csv=p=0",
            str(path),
        ]
    )
    try:
        return float(proc.stdout.strip())
    except ValueError as exc:
        raise InterpolationError("could not read video duration") from exc


def _mux(
    video_only: Path,
    source: Path,
    dest: Path,
    audio_filter: str | None,
    audio_codec: str,
    *,
    shortest: bool,
) -> bool:
    if dest.exists():
        dest.unlink()
    command = [
        ffmpeg_path(),
        "-nostdin",
        "-y",
        "-v",
        "error",
        "-i",
        str(video_only),
        "-i",
        str(source),
        "-map",
        "0:v:0",
        "-map",
        "1:a:0?",
        "-c:v",
        "copy",
    ]
    if shortest:
        command.append("-shortest")
    if audio_filter:
        command.extend(["-filter:a", audio_filter])
    if audio_codec == "copy":
        command.extend(["-c:a", "copy"])
    else:
        command.extend(["-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2"])
    command.append(str(dest))
    proc = _run(command)
    return proc.returncode == 0 and dest.is_file()
