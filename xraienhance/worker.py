"""xrai-worker: decode, tile, optional ONNX, encode.

Progress is one JSON object per line on stderr, matching the observed
readyReadStandardError channel. The job file is the JSON the UI writes.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from xraienhance.catalog import resolve_onnx
from xraienhance.contracts import DEFAULT_OVERLAP, DEFAULT_TILE, encoder_name
from xraienhance.ffmpeg_io import FfmpegError, decode_rgb24, encode_rgb24, probe
from xraienhance.infer import run_tile
from xraienhance.tiles import choose_tile, cut_rgb, iter_tiles, paste_rgb


def progress(event: dict) -> None:
    print(json.dumps(event), file=sys.stderr, flush=True)


def run_job(job: dict) -> dict:
    source = Path(job["input"])
    destination = Path(job["output"])
    info = probe(source)
    width = info["width"]
    height = info["height"]
    scale = int(job.get("scale", 1))
    if scale not in (1, 2, 3, 4):
        raise ValueError("scale must be 1, 2, 3, or 4")
    tile = choose_tile(width, height, int(job.get("tile", DEFAULT_TILE)), job.get("catalog"))
    overlap = int(job.get("overlap", DEFAULT_OVERLAP))
    codec_id = int(job.get("codec_id", 0x1B))
    hardware = job.get("hardware")
    encoder = job.get("encoder") or encoder_name(codec_id, int(hardware) if hardware else None)
    backend = job.get("backend", "auto")
    openvino_device = job.get("openvino_device") or "CPU"
    model = job.get("model")
    style = job.get("style") or ""
    if not model and style and style != "copy":
        model = str(resolve_onnx(style, scale))
    out_w = width * scale
    out_h = height * scale
    progress({"event": "open", "width": width, "height": height, "tile": tile, "encoder": encoder, "backend": backend})

    encoded_frames: list[bytes] = []
    used_backend = backend
    for index, frame in enumerate(decode_rgb24(source, width, height)):
        progress({"event": "decoded", "index": index})
        canvas = bytearray(out_w * out_h * 3)
        for x0, y0, x1, y1 in iter_tiles(width, height, tile, overlap):
            patch = cut_rgb(frame, width, x0, y0, x1, y1)
            patch_w = x1 - x0
            patch_h = y1 - y0
            enhanced, used_backend = run_tile(
                patch, patch_w, patch_h, backend, model, openvino_device=openvino_device
            )
            if scale != 1 and len(enhanced) == patch_w * patch_h * 3:
                enhanced = _nearest_scale(enhanced, patch_w, patch_h, scale)
            paste_rgb(canvas, out_w, enhanced, x0 * scale, y0 * scale, x1 * scale, y1 * scale)
        encoded_frames.append(bytes(canvas))
        progress({"event": "frame", "index": index, "backend": used_backend})

    opened = encode_rgb24(encoded_frames, destination, out_w, out_h, info["fps"], encoder)
    result = {
        "event": "done",
        "output": str(destination),
        "frames": len(encoded_frames),
        "encoder": opened,
        "tile": tile,
        "backend": used_backend,
    }
    progress(result)
    return result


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
        }
    try:
        run_job(job)
    except (FfmpegError, OSError, ValueError, RuntimeError, ImportError) as exc:
        progress({"event": "error", "message": str(exc)})
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
