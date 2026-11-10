"""Packed RGB conversion.

DgAIFactory::RGBA2RGB writes packed RGB24 and premultiplies by alpha/255 when
the source is RGBA. This module does that conversion in original code. The
float NCHW packing is a project choice: ImageAI::DoInference does not show it.
"""

from __future__ import annotations

def premultiply_rgba(rgba: bytes, width: int, height: int) -> bytes:
    if len(rgba) < width * height * 4:
        raise ValueError("RGBA buffer is shorter than width*height*4")
    out = bytearray(width * height * 3)
    src = 0
    dst = 0
    for _ in range(width * height):
        red, green, blue, alpha = rgba[src : src + 4]
        scale = alpha / 255.0
        out[dst] = int(red * scale)
        out[dst + 1] = int(green * scale)
        out[dst + 2] = int(blue * scale)
        src += 4
        dst += 3
    return bytes(out)


def rgb_to_nchw_float(rgb: bytes, width: int, height: int) -> list[float]:
    """Planar RGB float in 0..1, channel-first."""
    plane = width * height
    if len(rgb) < plane * 3:
        raise ValueError("RGB buffer is shorter than width*height*3")
    out = [0.0] * (plane * 3)
    for index in range(plane):
        base = index * 3
        out[index] = rgb[base] / 255.0
        out[plane + index] = rgb[base + 1] / 255.0
        out[2 * plane + index] = rgb[base + 2] / 255.0
    return out


def nchw_float_to_rgb(values: list[float], width: int, height: int) -> bytes:
    plane = width * height
    if len(values) < plane * 3:
        raise ValueError("float tensor is shorter than 3*width*height")
    out = bytearray(plane * 3)
    for index in range(plane):
        base = index * 3
        out[base] = _byte(values[index])
        out[base + 1] = _byte(values[plane + index])
        out[base + 2] = _byte(values[2 * plane + index])
    return bytes(out)


def rgb_bytes_to_nchw(rgb: bytes, width: int, height: int):
    """NumPy NCHW float32 in 0..1. Same packing as rgb_to_nchw_float."""
    import numpy as np

    plane = width * height
    if len(rgb) < plane * 3:
        raise ValueError("RGB buffer is shorter than width*height*3")
    image = np.frombuffer(rgb, dtype=np.uint8, count=plane * 3).reshape(height, width, 3)
    return np.transpose(image, (2, 0, 1)).astype(np.float32) / np.float32(255.0)


def nchw_array_to_rgb(values, width: int, height: int) -> bytes:
    """Packed RGB24 from an NCHW float array in 0..1."""
    import numpy as np

    planar = np.asarray(values, dtype=np.float32).reshape(3, height, width)
    channels = np.rint(np.clip(planar, 0.0, 1.0) * 255.0).astype(np.uint8)
    return np.transpose(channels, (1, 2, 0)).tobytes()


def _byte(value: float) -> int:
    scaled = int(round(max(0.0, min(1.0, value)) * 255.0))
    return scaled
