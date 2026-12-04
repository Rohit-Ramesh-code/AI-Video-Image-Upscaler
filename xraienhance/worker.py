"""xrai-worker: decode, tile, optional ONNX, encode.

Progress is one JSON object per line on stderr, matching the observed
readyReadStandardError channel. The job file is the JSON the UI writes.
"""

from __future__ import annotations

import argparse
import importlib
import inspect
import json
import sys
import tempfile
from pathlib import Path

from xraienhance.catalog import project_root
from xraienhance.color import blend_rgb, preserve_source_chroma
from xraienhance.contracts import (
    DEFAULT_TILE,
    QUALITY_FAST,
    QUALITY_HIGH,
    QUALITIES,
    encoder_name,
)
from xraienhance.ffmpeg_io import (
    FfmpegError,
    decode_rgb24,
    deinterlace_file,
    encode_rgb24,
    export_media,
    probe,
    trim_file,
)
from xraienhance.player_logic import should_trim
from xraienhance.infer import run_tile
from xraienhance.super_resolution import (
    build_plan,
    default_gpu_index,
    pad_rgb,
    resize_rgb,
    settings_from_job,
)
from xraienhance.tiles import choose_tile, cut_rgb, iter_tiles, paste_rgb

# Picture stages, then the mux. See docs/features/export.md.
STAGE_ORDER = "deinterlace, stabilize, interpolate, super-resolution, export"


def progress(event: dict) -> None:
    print(json.dumps(event), file=sys.stderr, flush=True)


def run_job(job: dict) -> dict:
    source = Path(job["input"])
    destination = Path(job["output"])
    destination.parent.mkdir(parents=True, exist_ok=True)
    export = _export_block(job)
    sr = _super_block(job)
    temps: list[Path] = []
    try:
        media = _maybe_trim(job, source, temps)
        _message(f"Stage order: {STAGE_ORDER}.")
        prepared = _prepare_picture(job, media, temps)
        info = probe(prepared)
        if not sr["enabled"]:
            return _export_scaled(job, media, prepared, destination, info, sr, export)
        return _enhance_frames(job, media, prepared, destination, info, sr, export)
    finally:
        for path in temps:
            path.unlink(missing_ok=True)


def _message(text: str) -> None:
    progress({"event": "stage", "message": text})


def _progress_adapter(label: str):
    """Accept either worker dict events or a 0..1 float from stabilization."""
    state = {"bucket": -1}

    def callback(payload=None, **kwargs):
        if payload is None and kwargs:
            payload = kwargs
        if isinstance(payload, bool):
            return
        if isinstance(payload, (int, float)):
            percent = max(0, min(100, int(float(payload) * 100)))
            bucket = percent // 10
            if bucket != state["bucket"]:
                state["bucket"] = bucket
                _message(f"{label} {percent}%.")
            return
        _stage_progress(payload)

    return callback


def _stage_progress(payload=None, **kwargs) -> None:
    if payload is None and kwargs:
        payload = kwargs
    if isinstance(payload, dict):
        event = dict(payload)
        event.setdefault("event", "stage")
        progress(event)
    elif payload is not None:
        _message(str(payload))


def _super_block(job: dict) -> dict:
    raw = job.get("super_resolution")
    if not isinstance(raw, dict):
        scale = int(job.get("scale", 1))
        quality = str(job.get("quality") or "")
        return {
            "enabled": True,
            "style": job.get("style") or "",
            "model": job.get("model"),
            "scale": scale,
            "target": None,
            "keep_original_color": False,
            "high_quality": quality == QUALITY_HIGH,
            "fast": quality == QUALITY_FAST,
        }
    scale = int(raw.get("scale") or job.get("scale") or 2)
    target = None
    if str(raw.get("scale_mode") or "") == "resolution":
        target = (int(raw["target_width"]), int(raw["target_height"]))
    return {
        "enabled": bool(raw.get("enabled", True)),
        "style": raw.get("style") or job.get("style") or "",
        "model": raw.get("model") or job.get("model"),
        "scale": scale,
        "target": target,
        "keep_original_color": bool(raw.get("keep_original_color")),
        "high_quality": bool(raw.get("high_quality")),
        "fast": bool(raw.get("fast")),
    }


def _export_block(job: dict) -> dict:
    raw = job.get("export") if isinstance(job.get("export"), dict) else {}
    quality = str(raw.get("quality") or job.get("quality") or QUALITY_HIGH).lower()
    if quality not in QUALITIES:
        quality = QUALITY_HIGH
    gop = raw.get("gop", job.get("gop"))
    gop_value = int(gop) if gop not in (None, "") else None
    audio = str(raw.get("audio") or job.get("audio") or "passthrough").lower()
    if audio in {"aac", "encode"}:
        audio = "aac"
    else:
        audio = "passthrough"
    codec_id = int(job.get("codec_id", 0x1B))
    hardware = job.get("hardware")
    encoder = job.get("encoder") or encoder_name(codec_id, int(hardware) if hardware else None)
    return {"encoder": encoder, "quality": quality, "gop": gop_value, "audio": audio}


def _maybe_trim(job: dict, source: Path, temps: list[Path]) -> Path:
    raw = job.get("trim")
    if not isinstance(raw, dict):
        return source
    start = raw.get("start", 0.0)
    end = raw.get("end", None)
    info = probe(source)
    if not should_trim(start, end, info.get("duration")):
        return source
    dest = _temp_video(temps, "trim")
    end_value = None if end is None else float(end)
    trim_file(source, dest, float(start or 0.0), end_value)
    _message(f"trim: {float(start or 0.0):.3f}s to {end}s.")
    return dest


def _prepare_picture(job: dict, source: Path, temps: list[Path]) -> Path:
    current = _maybe_deinterlace(job, source, temps)
    current = _maybe_stabilize(job, current, temps)
    return _maybe_interpolate(job, current, temps)


def _temp_video(temps: list[Path], name: str) -> Path:
    handle = tempfile.NamedTemporaryFile(prefix=f"xrai-{name}-", suffix=".mp4", delete=False)
    handle.close()
    path = Path(handle.name)
    temps.append(path)
    return path


def _maybe_deinterlace(job: dict, current: Path, temps: list[Path]) -> Path:
    mode = str(job.get("deinterlace") or "off").strip().lower()
    if mode in {"", "off", "none"}:
        return current
    dest = _temp_video(temps, "deinterlace")
    applied = deinterlace_file(current, dest, mode)
    if applied is None:
        _message(f"deinterlace {mode}: skipped (progressive or unknown field order).")
        dest.unlink(missing_ok=True)
        temps.remove(dest)
        return current
    _message(f"deinterlace: applied {applied}.")
    return dest


def _maybe_stabilize(job: dict, current: Path, temps: list[Path]) -> Path:
    raw = job.get("stabilize")
    if not isinstance(raw, dict) or not raw.get("enabled"):
        return current
    loaded = _optional_module("xraienhance.stabilization")
    if isinstance(loaded, Exception) or not hasattr(loaded, "stabilize"):
        detail = loaded if isinstance(loaded, Exception) else "stabilize() is missing"
        _message(f"stabilization skipped: {detail}")
        return current
    dest = _temp_video(temps, "stabilize")
    kwargs = {
        "mode": raw.get("mode") or "Two Pass (Recommended)",
        "preset": raw.get("preset") or "Best Stability",
        "border_color": raw.get("border_color") or "Default",
        "crop_type": raw.get("crop_type") or "Dynamic (Auto)",
        "crop_ratio": 10 if raw.get("crop_ratio") is None else raw.get("crop_ratio"),
        "progress_cb": _progress_adapter("stabilization"),
    }
    if raw.get("analysis_path"):
        kwargs["analysis_path"] = raw["analysis_path"]
    try:
        result = loaded.stabilize(str(current), str(dest), **kwargs)
    except TypeError as exc:
        if exc.__traceback__ is not None and exc.__traceback__.tb_next is not None:
            raise
        result = _call_matching(
            loaded.stabilize,
            {
                "input_path": str(current),
                "output_path": str(dest),
                "input": str(current),
                "output": str(dest),
                **kwargs,
            },
        )
    produced = _produced_file(result, dest)
    _message(f"stabilization: wrote {produced.name}.")
    return produced


def _maybe_interpolate(job: dict, current: Path, temps: list[Path]) -> Path:
    raw = job.get("interpolate")
    if not isinstance(raw, dict) or not raw.get("enabled"):
        return current
    loaded = _optional_module("xraienhance.frame_interpolation")
    if isinstance(loaded, Exception) or not hasattr(loaded, "interpolate"):
        detail = loaded if isinstance(loaded, Exception) else "interpolate() is missing"
        _message(f"frame interpolation skipped: {detail}")
        return current
    dest = _temp_video(temps, "interpolate")
    factor = int(raw.get("factor") or 2)
    slow_motion = bool(raw.get("slow_motion"))
    skip_scene_changes = bool(raw.get("skip_scene_changes", True))
    try:
        result = loaded.interpolate(
            str(current),
            str(dest),
            factor=factor,
            slow_motion=slow_motion,
            skip_scene_changes=skip_scene_changes,
            progress_cb=_progress_adapter("frame interpolation"),
        )
    except TypeError as exc:
        if exc.__traceback__ is not None and exc.__traceback__.tb_next is not None:
            raise
        result = _call_matching(
            loaded.interpolate,
            {
                "input_path": str(current),
                "output_path": str(dest),
                "input": str(current),
                "output": str(dest),
                "factor": factor,
                "slow_motion": slow_motion,
                "skip_scene_changes": skip_scene_changes,
                "progress_cb": _progress_adapter("frame interpolation"),
            },
        )
    produced = _produced_file(result, dest)
    _message(f"frame interpolation: wrote {produced.name}.")
    return produced


def _optional_module(name: str):
    sys.modules.pop(name, None)
    try:
        return importlib.import_module(name)
    except Exception as exc:
        return exc


def _call_matching(fn, provided: dict):
    signature = inspect.signature(fn)
    kwargs = {}
    missing = []
    for name, param in signature.parameters.items():
        if param.kind in (param.VAR_POSITIONAL, param.VAR_KEYWORD):
            continue
        if name in provided and provided[name] is not None:
            kwargs[name] = provided[name]
        elif param.default is inspect.Parameter.empty:
            missing.append(name)
    if missing:
        raise TypeError(f"{fn.__name__}() missing {', '.join(missing)}")
    return fn(**kwargs)


def _produced_file(result, dest: Path) -> Path:
    if isinstance(result, (str, Path)) and Path(result).is_file():
        return Path(result)
    if isinstance(result, dict):
        for key in ("output", "output_path", "path"):
            value = result.get(key)
            if value and Path(value).is_file():
                return Path(value)
    if dest.is_file() and dest.stat().st_size > 0:
        return dest
    raise RuntimeError("stage returned no video file")


def _fit_filter(content_w: int, content_h: int, out_w: int, out_h: int) -> str | None:
    if (content_w, content_h) == (out_w, out_h):
        return f"scale={out_w}:{out_h}:flags=lanczos"
    return (
        f"scale={content_w}:{content_h}:flags=lanczos,"
        f"pad={out_w}:{out_h}:(ow-iw)/2:(oh-ih)/2"
    )


def _export_scaled(job, original, prepared, destination, info, sr, export) -> dict:
    _message("super-resolution disabled: exporting without an AI model.")
    width, height = int(info["width"]), int(info["height"])
    plan = build_plan(settings_from_job(job), width, height)
    out_w, out_h = plan.output_width, plan.output_height
    if (out_w, out_h) == (width, height):
        video_filter = None
    else:
        video_filter = _fit_filter(plan.content_width, plan.content_height, out_w, out_h)
    opened, audio_used = export_media(
        prepared,
        destination,
        export["encoder"],
        export["quality"],
        audio_source=original,
        audio=export["audio"],
        gop=export["gop"],
        video_filter=video_filter,
        out_size=(out_w, out_h),
    )
    result = {
        "event": "done",
        "output": str(destination),
        "frames": info.get("nb_frames"),
        "encoder": opened,
        "audio": audio_used,
        "backend": "copy",
        "width": out_w,
        "height": out_h,
        "quality": export["quality"],
        "gop": export["gop"],
        "gpu": job.get("gpu"),
    }
    progress(result)
    return result


def _enhance_frames(job, original, prepared, destination, info, sr, export) -> dict:
    width = int(info["width"])
    height = int(info["height"])
    plan = build_plan(settings_from_job(job), width, height)
    if not plan.enabled or not plan.model_file:
        return _export_scaled(job, original, prepared, destination, info, sr, export)
    model_path = project_root() / plan.model_file
    if not model_path.is_file():
        raise FileNotFoundError(f"super-resolution model is not installed: {plan.model_file}")
    denoise_path = None
    if plan.denoise_file:
        candidate = project_root() / plan.denoise_file
        if candidate.is_file():
            denoise_path = candidate
        else:
            _message(f"denoise model missing, skipped: {plan.denoise_file}")
    tile = choose_tile(width, height, plan.tile, job.get("catalog"))
    overlap = plan.overlap
    backend = job.get("backend", "auto")
    openvino_device = job.get("openvino_device") or "CPU"
    if plan.gpu_index is not None:
        gpu_index = plan.gpu_index
    else:
        try:
            gpu_index = default_gpu_index()
        except Exception as exc:
            gpu_index = 0
            _message(f"GPU list failed ({exc}); super resolution uses adapter 0.")
    progress(
        {
            "event": "open",
            "width": width,
            "height": height,
            "out_width": plan.output_width,
            "out_height": plan.output_height,
            "content_width": plan.content_width,
            "content_height": plan.content_height,
            "network_scale": plan.network_scale,
            "tile": tile,
            "overlap": overlap,
            "encoder": export["encoder"],
            "backend": backend,
            "quality": export["quality"],
            "gop": export["gop"],
            "audio": export["audio"],
            "high_quality": sr["high_quality"],
            "fast": sr["fast"],
            "fp16": plan.fp16,
            "denoise": plan.denoise_strength,
            "keep_original_color": plan.keep_original_color,
            "gpu": job.get("gpu"),
            "gpu_index": gpu_index,
            "model": plan.model_file,
            "style": plan.model_id,
            "scale": plan.scale,
            "mode": plan.mode,
        }
    )

    encoded_frames: list[bytes] = []
    used_backend = backend
    for index, frame in enumerate(decode_rgb24(prepared, width, height)):
        progress({"event": "decoded", "index": index})
        source = frame
        if denoise_path is not None and plan.denoise_strength > 0:
            denoised, used_backend = _infer_frame(
                source, width, height, str(denoise_path), 1, tile, overlap, backend, openvino_device, gpu_index, False
            )
            source = blend_rgb(frame, denoised, plan.denoise_strength)
        inferred, used_backend = _infer_frame(
            source,
            width,
            height,
            str(model_path),
            plan.network_scale,
            tile,
            overlap,
            backend,
            openvino_device,
            gpu_index,
            plan.fp16,
        )
        if plan.network_scale == 1 and plan.denoise_strength > 0:
            inferred = blend_rgb(frame, inferred, plan.denoise_strength)
        net_w = width * plan.network_scale
        net_h = height * plan.network_scale
        if (net_w, net_h) != (plan.content_width, plan.content_height):
            inferred = resize_rgb(inferred, net_w, net_h, plan.content_width, plan.content_height)
        if plan.keep_original_color:
            inferred = preserve_source_chroma(frame, width, height, inferred, plan.content_width, plan.content_height)
        if (plan.content_width, plan.content_height) != (plan.output_width, plan.output_height):
            inferred = pad_rgb(inferred, plan.content_width, plan.content_height, plan.output_width, plan.output_height)
        encoded_frames.append(inferred)
        progress({"event": "frame", "index": index, "backend": used_backend})

    opened, audio_used = encode_rgb24(
        encoded_frames,
        destination,
        plan.output_width,
        plan.output_height,
        info["fps"],
        export["encoder"],
        source=original,
        quality=export["quality"],
        audio=export["audio"],
        gop=export["gop"],
    )
    result = {
        "event": "done",
        "output": str(destination),
        "frames": len(encoded_frames),
        "encoder": opened,
        "audio": audio_used,
        "tile": tile,
        "backend": used_backend,
        "width": plan.output_width,
        "height": plan.output_height,
        "quality": export["quality"],
        "gop": export["gop"],
        "gpu": job.get("gpu"),
        "gpu_index": gpu_index,
        "model": plan.model_file,
    }
    progress(result)
    return result


def _infer_frame(
    frame: bytes,
    width: int,
    height: int,
    model: str,
    network_scale: int,
    tile: int,
    overlap: int,
    backend: str,
    openvino_device: str,
    gpu_index: int,
    fp16: bool,
) -> tuple[bytes, str]:
    out_w = width * network_scale
    out_h = height * network_scale
    canvas = bytearray(out_w * out_h * 3)
    used = backend
    for x0, y0, x1, y1 in iter_tiles(width, height, tile, overlap):
        patch = cut_rgb(frame, width, x0, y0, x1, y1)
        patch_w = x1 - x0
        patch_h = y1 - y0
        enhanced, used = run_tile(
            patch,
            patch_w,
            patch_h,
            backend,
            model,
            openvino_device=openvino_device,
            gpu_index=gpu_index,
            fp16=fp16,
        )
        tile_w, tile_h = _buffer_size(enhanced, patch_w, patch_h)
        target_w = patch_w * network_scale
        target_h = patch_h * network_scale
        if (tile_w, tile_h) != (target_w, target_h):
            enhanced = resize_rgb(enhanced, tile_w, tile_h, target_w, target_h)
        paste_rgb(canvas, out_w, enhanced, x0 * network_scale, y0 * network_scale, x1 * network_scale, y1 * network_scale)
    return bytes(canvas), used


def _buffer_size(blob: bytes, patch_w: int, patch_h: int) -> tuple[int, int]:
    if len(blob) == patch_w * patch_h * 3:
        return patch_w, patch_h
    for scale in (2, 3, 4):
        if len(blob) == patch_w * scale * patch_h * scale * 3:
            return patch_w * scale, patch_h * scale
    raise RuntimeError(f"model returned {len(blob)} bytes for a {patch_w}x{patch_h} tile")


def _fit_nearest(rgb: bytes, width: int, height: int, out_w: int, out_h: int) -> bytes:
    if out_w == width and out_h == height:
        return rgb
    if width > 0 and height > 0 and out_w % width == 0 and out_h % height == 0 and out_w // width == out_h // height:
        return _nearest_scale(rgb, width, height, out_w // width)
    out = bytearray(out_w * out_h * 3)
    for y in range(out_h):
        sy = min(height - 1, y * height // out_h)
        for x in range(out_w):
            sx = min(width - 1, x * width // out_w)
            src = (sy * width + sx) * 3
            dst = (y * out_w + x) * 3
            out[dst : dst + 3] = rgb[src : src + 3]
    return bytes(out)


def _nearest_scale(rgb: bytes, width: int, height: int, scale: int) -> bytes:
    out_w = width * scale
    out_h = height * scale
    out = bytearray(out_w * out_h * 3)
    for y in range(out_h):
        sy = min(height - 1, y // scale)
        for x in range(out_w):
            sx = min(width - 1, x // scale)
            src = (sy * width + sx) * 3
            dst = (y * out_w + x) * 3
            out[dst : dst + 3] = rgb[src : src + 3]
    return bytes(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="xrai-worker")
    parser.add_argument("--job", type=Path, help="JSON job file")
    parser.add_argument("--input", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--tile", type=int, default=DEFAULT_TILE)
    parser.add_argument("--scale", type=int, default=1)
    parser.add_argument("--encoder", default="")
    parser.add_argument("--codec-id", type=lambda text: int(text, 0), default=0x1B)
    parser.add_argument("--hardware", type=int, default=1)
    parser.add_argument("--backend", default="auto")
    parser.add_argument("--openvino-device", default="CPU")
    parser.add_argument("--model", default="")
    parser.add_argument("--style", default="copy")
    parser.add_argument("--quality", default=QUALITY_HIGH)
    args = parser.parse_args(argv)
    if args.job:
        job = json.loads(args.job.read_text(encoding="utf-8"))
    else:
        if not args.input or not args.output:
            parser.error("pass --job or both --input and --output")
        job = {
            "input": str(args.input),
            "output": str(args.output),
            "tile": args.tile,
            "scale": args.scale,
            "encoder": args.encoder,
            "codec_id": args.codec_id,
            "hardware": args.hardware,
            "backend": args.backend,
            "openvino_device": args.openvino_device,
            "model": args.model or None,
            "style": args.style,
            "quality": args.quality,
        }
    try:
        run_job(job)
    except (FfmpegError, OSError, ValueError, RuntimeError, ImportError) as exc:
        progress({"event": "error", "message": str(exc)})
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
