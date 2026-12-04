"""FFmpeg decode and encode.

The worker shells out to ffmpeg the way aiproc.exe launches ffmpeg.exe with
QProcess. Encoder names come from the decompiled selector.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

from xraienhance.contracts import QUALITY_HIGH, encoder_args, output_pix_fmt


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


def _rate_value(text) -> float | None:
    if text is None:
        return None
    raw = str(text).strip()
    if raw in {"", "0/0", "N/A"}:
        return None
    try:
        if "/" in raw:
            num_s, den_s = raw.split("/", 1)
            den = float(den_s)
            if den == 0:
                return None
            value = float(num_s) / den
        else:
            value = float(raw)
    except ValueError:
        return None
    if value <= 0:
        return None
    return value


def _positive_seconds(text) -> float | None:
    if text is None:
        return None
    raw = str(text).strip()
    if raw in {"", "N/A"}:
        return None
    try:
        value = float(raw)
    except ValueError:
        return None
    if value < 0:
        return None
    return value


def probe(path: Path) -> dict:
    ffprobe = ffprobe_path()
    result = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-show_entries",
            "format=duration:stream=codec_type,width,height,avg_frame_rate,r_frame_rate,nb_frames,field_order,duration",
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
    payload = json.loads(result.stdout or "{}")
    streams = payload.get("streams") or []
    stream = next((item for item in streams if item.get("codec_type") == "video"), None)
    if stream is None:
        stream = next((item for item in streams if item.get("width")), None)
    if stream is None:
        raise FfmpegError("no video stream")
    fps = _rate_value(stream.get("avg_frame_rate")) or _rate_value(stream.get("r_frame_rate")) or 30.0
    nb_frames = int(stream["nb_frames"]) if str(stream.get("nb_frames", "N/A")).isdigit() else None
    duration = _positive_seconds((payload.get("format") or {}).get("duration"))
    if duration is None:
        duration = _positive_seconds(stream.get("duration"))
    if duration is None and nb_frames and fps:
        duration = nb_frames / fps
    return {
        "width": int(stream["width"]),
        "height": int(stream["height"]),
        "fps": fps,
        "nb_frames": nb_frames,
        "field_order": stream.get("field_order") or None,
        "duration": duration,
    }


def decode_rgb24(path: Path, width: int, height: int, video_filter: str | None = None):
    """Yield packed RGB24 frames.

    ``video_filter`` is applied by ffmpeg before the raw frames are read.
    Deinterlace belongs here so it runs before any later upscale.
    """
    frame_size = width * height * 3
    command = [
        ffmpeg_path(),
        "-nostdin",
        "-v",
        "error",
        "-i",
        str(path),
    ]
    if video_filter:
        command.extend(["-vf", video_filter])
    command.extend(["-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"])
    process = subprocess.Popen(
        command,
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


# H.264 NVENC, QSV, and AMF reject frames above 4096 on a side ("No capable devices found").
# 4× of a 1920×1088 source is 7680×4352. HEVC on the same GPU accepts that size.
_H264_MAX_SIDE = 4096
_H264_HARDWARE_TO_HEVC = {
    "h264_nvenc": "hevc_nvenc",
    "h264_qsv": "hevc_qsv",
    "h264_amf": "hevc_amf",
}


def _agent_log(hypothesis_id: str, location: str, message: str, data: dict) -> None:
    # region agent log
    try:
        payload = {
            "sessionId": "c4eb2a",
            "hypothesisId": hypothesis_id,
            "location": location,
            "message": message,
            "data": data,
            "timestamp": int(time.time() * 1000),
            "runId": "post-fix",
        }
        with open(r"c:\Users\rameshrt\freeaienh\.cursor\debug-c4eb2a.log", "a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload) + "\n")
    except OSError:
        pass
    # endregion


def _encoder_fallbacks(encoder: str, width: int, height: int) -> list[str]:
    oversized = width > _H264_MAX_SIDE or height > _H264_MAX_SIDE
    hevc = _H264_HARDWARE_TO_HEVC.get(encoder)
    names = [hevc if oversized and hevc else encoder]
    if "libx264" not in names:
        names.append("libx264")
    return names


def encode_rgb24(
    frames,
    output: Path,
    width: int,
    height: int,
    fps: float,
    encoder: str,
    source: Path | None = None,
    quality: str = QUALITY_HIGH,
    *,
    audio: str = "passthrough",
    gop: int | None = None,
    scale_to: tuple[int, int] | None = None,
) -> tuple[str, str]:
    """Encode packed RGB24. Returns ``(encoder name, audio mode used)``.

    High quality is the aiproc else-branch: NVENC VBR CQ 21, or software CRF 19.
    Without that target, NVENC's default bitrate can make a 3840×2176 file
    smaller than its 1920×1088 source. ``audio`` ``passthrough`` copies the
    source track when the container allows it, otherwise AAC at 128 kbps.
    ``aac`` encodes AAC immediately. ``scale_to`` fits the raw frames to an
    exact width and height (the Resolution dropdown). ``gop`` is the export GOP.
    The output suffix selects the container.
    """
    buffered = list(frames)
    out_w, out_h = (int(scale_to[0]), int(scale_to[1])) if scale_to else (width, height)
    fallbacks = _encoder_fallbacks(encoder, out_w, out_h)
    # region agent log
    _agent_log(
        "A",
        "ffmpeg_io.py:encode_rgb24",
        "encoder chain",
        {
            "requested": encoder,
            "width": width,
            "height": height,
            "out_width": out_w,
            "out_height": out_h,
            "quality": quality,
            "audio": audio,
            "gop": gop,
            "frames": len(buffered),
            "fallbacks": fallbacks,
        },
    )
    # endregion
    last_error = "no encoder attempted"
    video_only = output.with_name(output.stem + ".xrai-video.mp4")
    for name in fallbacks:
        try:
            _encode_with(buffered, video_only, width, height, fps, name, quality, gop=gop, scale_to=scale_to)
        except FfmpegError as exc:
            last_error = str(exc)
            video_only.unlink(missing_ok=True)
            continue
        audio_used = _finish_output(video_only, output, source, audio)
        # region agent log
        _agent_log(
            "E",
            "ffmpeg_io.py:encode_rgb24",
            "encoder opened",
            {"encoder": name, "width": out_w, "height": out_h, "audio": audio_used},
        )
        # endregion
        return name, audio_used
    raise FfmpegError(last_error)


def _finish_output(video_only: Path, output: Path, source: Path | None, audio: str = "passthrough") -> str:
    if source is None:
        video_only.replace(output)
        return "none"
    try:
        return _attach_audio(video_only, source, output, audio)
    except FfmpegError:
        if not output.exists():
            video_only.replace(output)
        raise
    finally:
        video_only.unlink(missing_ok=True)


def _attach_audio(video_only: Path, source: Path, output: Path, audio: str = "passthrough") -> str:
    """Mux audio into ``output``. The suffix of ``output`` is the container.

    Passthrough tries ``-c:a copy`` and falls back to AAC. AAC skips the copy.
    """
    ffmpeg = ffmpeg_path()
    common = [
        ffmpeg,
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
        "-shortest",
    ]
    mode = _audio_mode(audio)
    if mode == "passthrough":
        copied = subprocess.run(
            [*common, "-c:a", "copy", str(output)],
            capture_output=True,
            text=True,
            check=False,
        )
        if copied.returncode == 0:
            return "copy"
        copy_error = copied.stderr
    else:
        copy_error = ""
    encoded = subprocess.run(
        [*common, "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2", str(output)],
        capture_output=True,
        text=True,
        check=False,
    )
    if encoded.returncode == 0:
        return "aac"
    detail = (encoded.stderr or copy_error or "audio mux failed").strip()
    raise FfmpegError(detail)


def _audio_mode(audio: str) -> str:
    text = (audio or "passthrough").strip().lower()
    if text in {"aac", "encode"}:
        return "aac"
    return "passthrough"


def _encode_with(
    frames,
    output: Path,
    width: int,
    height: int,
    fps: float,
    encoder: str,
    quality: str,
    gop: int | None = None,
    scale_to: tuple[int, int] | None = None,
) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    out_w, out_h = (int(scale_to[0]), int(scale_to[1])) if scale_to else (width, height)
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
    if scale_to and (out_w, out_h) != (width, height):
        command.extend(["-vf", f"scale={out_w}:{out_h}:flags=lanczos"])
    pix_fmt = output_pix_fmt(encoder, quality)
    if pix_fmt:
        command.extend(["-pix_fmt", pix_fmt])
    command.extend(["-c:v", encoder])
    command.extend(encoder_args(encoder, out_w, out_h, quality, gop=gop))
    command.append(str(output))
    process = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert process.stdin is not None
    write_error: OSError | None = None
    try:
        for frame in frames:
            process.stdin.write(frame)
    except OSError as exc:
        # FFmpeg closes stdin when the encoder refuses the frame. On a multi-frame
        # 8K job that surfaces as BrokenPipeError and used to skip the fallback.
        write_error = exc
    finally:
        try:
            process.stdin.close()
        except OSError:
            pass
    stderr = process.stderr.read().decode("utf-8", "replace") if process.stderr else ""
    code = process.wait()
    # region agent log
    _agent_log(
        "B",
        "ffmpeg_io.py:_encode_with",
        "encode finished",
        {
            "encoder": encoder,
            "width": width,
            "height": height,
            "quality": quality,
            "returncode": code,
            "write_error": type(write_error).__name__ if write_error else None,
            "stderr": stderr.strip()[:400],
        },
    )
    # endregion
    if code != 0:
        detail = stderr.strip() or (str(write_error) if write_error else "ffmpeg encode failed")
        raise FfmpegError(f"{encoder}: {detail}")
    if write_error is not None:
        raise FfmpegError(f"{encoder}: {write_error}")


def field_order(path: Path) -> str:
    """ffprobe field_order for the first video stream. ``unknown`` if absent."""
    result = subprocess.run(
        [
            ffprobe_path(),
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=field_order",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return "unknown"
    streams = json.loads(result.stdout or "{}").get("streams") or []
    if not streams:
        return "unknown"
    return str(streams[0].get("field_order") or "unknown")


def trim_file(source: Path, dest: Path, start: float, end: float | None) -> None:
    """Accurate trim. ``-i`` comes before ``-ss``/``-to``, so this is not a keyframe seek.

    Audio is copied when the source has a track the container can copy, otherwise AAC.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    start_s = max(0.0, float(start))
    command = [
        ffmpeg_path(),
        "-nostdin",
        "-y",
        "-v",
        "error",
        "-i",
        str(source),
        "-ss",
        f"{start_s:.6f}",
    ]
    if end is not None:
        command.extend(["-to", f"{max(start_s, float(end)):.6f}"])
    command.extend(
        [
            "-map",
            "0:v:0",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "16",
            "-pix_fmt",
            "yuv420p",
        ]
    )
    with_copy = [*command, "-map", "0:a?", "-c:a", "copy", str(dest)]
    copied = subprocess.run(with_copy, capture_output=True, text=True, check=False)
    if copied.returncode == 0:
        return
    dest.unlink(missing_ok=True)
    encoded = subprocess.run(
        [*command, "-map", "0:a?", "-c:a", "aac", "-b:a", "128k", str(dest)],
        capture_output=True,
        text=True,
        check=False,
    )
    if encoded.returncode == 0:
        return
    dest.unlink(missing_ok=True)
    detail = (encoded.stderr or copied.stderr or "trim failed").strip()
    raise FfmpegError(detail)


def deinterlace_file(source: Path, dest: Path, mode: str) -> str | None:
    """Write a deinterlaced copy before any later upscale. None means skipped.

    Confirmed panel values are ``off``, ``auto``, and ``force``. ``auto`` inserts
    the observed ``yadif=mode=0:parity=auto:deint=0`` graph only when ffprobe
    reports an interlaced field order. ``force`` always inserts that graph.
    ``yadif`` is an alias of ``force``. ``bob`` is accepted for older jobs and
    uses yadif mode 1; that mode was not in the super-resolution filter string.
    """
    from xraienhance.super_resolution import deinterlace_vf

    chosen = (mode or "off").strip().lower()
    if chosen in {"off", "none", ""}:
        return None
    info = probe(source)
    order = field_order(source)
    if chosen == "bob":
        video_filter = "yadif=mode=1:parity=auto:deint=0"
        applied = "bob"
    elif chosen in {"force", "yadif", "auto"}:
        panel_mode = "force" if chosen in {"force", "yadif"} else "auto"
        video_filter, _width, _height = deinterlace_vf(panel_mode, order, int(info["width"]), int(info["height"]))
        if video_filter is None:
            return None
        applied = panel_mode
    else:
        return None
    dest.parent.mkdir(parents=True, exist_ok=True)
    base = [
        ffmpeg_path(),
        "-nostdin",
        "-y",
        "-v",
        "error",
        "-i",
        str(source),
        "-vf",
        video_filter,
        "-map",
        "0:v:0",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "16",
    ]
    with_audio = subprocess.run(
        [*base, "-map", "0:a?", "-c:a", "copy", str(dest)],
        capture_output=True,
        text=True,
        check=False,
    )
    if with_audio.returncode == 0:
        return applied
    video_only = subprocess.run([*base, "-an", str(dest)], capture_output=True, text=True, check=False)
    if video_only.returncode == 0:
        return applied
    detail = (video_only.stderr or with_audio.stderr or "deinterlace failed").strip()
    raise FfmpegError(detail)


def export_media(
    source: Path,
    output: Path,
    encoder: str,
    quality: str = QUALITY_HIGH,
    *,
    audio_source: Path | None = None,
    audio: str = "passthrough",
    gop: int | None = None,
    video_filter: str | None = None,
    out_size: tuple[int, int] | None = None,
) -> tuple[str, str]:
    """Transcode ``source`` with the export codec, quality, GOP, and container.

    Used when super resolution is off, so the AI frame loop does not run.
    Audio is taken from ``audio_source`` (the original file) when given.
    """
    info = probe(source)
    out_w, out_h = out_size or (int(info["width"]), int(info["height"]))
    fallbacks = _encoder_fallbacks(encoder, out_w, out_h)
    last_error = "no encoder attempted"
    video_only = output.with_name(output.stem + ".xrai-video.mp4")
    for name in fallbacks:
        try:
            _export_with(source, video_only, name, quality, gop, video_filter, out_w, out_h)
        except FfmpegError as exc:
            last_error = str(exc)
            video_only.unlink(missing_ok=True)
            continue
        audio_used = _finish_output(video_only, output, audio_source or source, audio)
        return name, audio_used
    raise FfmpegError(last_error)


def _export_with(
    source: Path,
    output: Path,
    encoder: str,
    quality: str,
    gop: int | None,
    video_filter: str | None,
    out_w: int,
    out_h: int,
) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    command = [ffmpeg_path(), "-nostdin", "-y", "-v", "error", "-i", str(source), "-an"]
    if video_filter:
        command.extend(["-vf", video_filter])
    pix_fmt = output_pix_fmt(encoder, quality)
    if pix_fmt:
        command.extend(["-pix_fmt", pix_fmt])
    command.extend(["-c:v", encoder])
    command.extend(encoder_args(encoder, out_w, out_h, quality, gop=gop))
    command.append(str(output))
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        detail = (result.stderr or "ffmpeg export failed").strip()
        raise FfmpegError(f"{encoder}: {detail}")
