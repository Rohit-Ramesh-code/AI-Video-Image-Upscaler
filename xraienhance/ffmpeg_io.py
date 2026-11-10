"""FFmpeg decode and encode.

The worker shells out to ffmpeg the way aiproc.exe launches ffmpeg.exe with
QProcess. Encoder names come from the decompiled selector.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path


class FfmpegError(RuntimeError):
    pass


def _bundled_ffmpeg_bin() -> Path | None:
    tools = Path(__file__).resolve().parents[1] / "tools"
    # ffmpeg-591 is built against NVENC 13.0, which matches driver 591 on this machine.
    # The daily BtbN master build requires driver 610 and NVENC 13.1.
    for folder in ("ffmpeg-591", "ffmpeg"):
        matches = sorted((tools / folder).glob("**/bin/ffmpeg.exe"))
        if matches:
            return matches[0]
    return None


def ffmpeg_path() -> str:
    override = os.environ.get("XRAIENHANCE_FFMPEG")
    if override and Path(override).is_file():
        return override
    bundled = _bundled_ffmpeg_bin()
    if bundled is not None:
        return str(bundled)
    found = shutil.which("ffmpeg")
    if not found:
        raise FfmpegError("ffmpeg is not on PATH and tools/ffmpeg was not found")
    return found


def ffprobe_path() -> str:
    override = os.environ.get("XRAIENHANCE_FFPROBE")
    if override and Path(override).is_file():
        return override
    sibling = Path(ffmpeg_path()).with_name("ffprobe.exe")
    if sibling.is_file():
        return str(sibling)
    found = shutil.which("ffprobe")
    if not found:
        raise FfmpegError("ffprobe is not on PATH")
    return found


def probe(path: Path) -> dict:
    ffprobe = ffprobe_path()
    result = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height,avg_frame_rate,nb_frames",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise FfmpegError(result.stderr.strip() or "ffprobe failed")
    streams = json.loads(result.stdout).get("streams") or []
    if not streams:
        raise FfmpegError("no video stream")
    stream = streams[0]
    rate = stream.get("avg_frame_rate") or "30/1"
    num, den = (int(part) for part in rate.split("/"))
    fps = num / den if den else 30.0
    return {
        "width": int(stream["width"]),
        "height": int(stream["height"]),
        "fps": fps,
        "nb_frames": int(stream["nb_frames"]) if str(stream.get("nb_frames", "N/A")).isdigit() else None,
    }


def decode_rgb24(path: Path, width: int, height: int):
    """Yield packed RGB24 frames."""
    frame_size = width * height * 3
    process = subprocess.Popen(
        [
            ffmpeg_path(),
            "-nostdin",
            "-v",
            "error",
            "-i",
            str(path),
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "pipe:1",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
    )
    assert process.stdout is not None
    try:
        while True:
            blob = process.stdout.read(frame_size)
            if not blob:
                break
            if len(blob) != frame_size:
                raise FfmpegError(f"short RGB frame: {len(blob)} of {frame_size}")
            yield blob
    finally:
        code = process.wait()
        if code != 0:
            raise FfmpegError(f"ffmpeg decode exited {code}")


def encode_rgb24(
    frames,
    output: Path,
    width: int,
    height: int,
    fps: float,
    encoder: str,
) -> str:
    """Encode packed RGB24. Returns the encoder name that opened."""
    fallbacks = [encoder]
    if encoder != "libx264":
        fallbacks.append("libx264")
    buffered = list(frames)
    last_error = "no encoder attempted"
    for name in fallbacks:
        try:
            _encode_with(buffered, output, width, height, fps, name)
            return name
        except FfmpegError as exc:
            last_error = str(exc)
    raise FfmpegError(last_error)


def _encode_with(frames, output: Path, width: int, height: int, fps: float, encoder: str) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    command = [
        ffmpeg_path(),
        "-nostdin",
        "-y",
        "-v",
        "error",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        f"{width}x{height}",
        "-r",
        f"{fps:.6f}",
        "-i",
        "pipe:0",
        "-an",
    ]
    if encoder.endswith("nvenc") or encoder in {"libx264", "libx265", "libsvtav1"}:
        command.extend(["-pix_fmt", "yuv420p"])
    command.extend(["-c:v", encoder, str(output)])
    process = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert process.stdin is not None
    try:
        for frame in frames:
            process.stdin.write(frame)
    finally:
        process.stdin.close()
    stderr = process.stderr.read().decode("utf-8", "replace") if process.stderr else ""
    code = process.wait()
    if code != 0:
        raise FfmpegError(f"{encoder}: {stderr.strip() or 'ffmpeg encode failed'}")
