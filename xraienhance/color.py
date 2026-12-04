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


def blend_rgb(source: bytes, other: bytes, strength: float) -> bytes:
    """Linear mix. strength 0 keeps source, strength 1 keeps other."""
    if len(source) != len(other):
        raise ValueError("blend buffers differ in length")
    weight = max(0.0, min(1.0, float(strength)))
    if weight == 0.0:
        return source
    if weight == 1.0:
        return other
    import numpy as np

    left = np.frombuffer(source, dtype=np.uint8).astype(np.float32)
    right = np.frombuffer(other, dtype=np.uint8).astype(np.float32)
    mixed = left * (1.0 - weight) + right * weight
    return np.clip(np.rint(mixed), 0, 255).astype(np.uint8).tobytes()


def preserve_source_chroma(
    source: bytes,
    src_width: int,
    src_height: int,
    enhanced: bytes,
    dst_width: int,
    dst_height: int,
) -> bytes:
    """Keep the enhanced luma and the source chroma.

    The super-resolution network still runs on RGB. Afterwards the source
    Cb/Cr (BT.601 full range) is resized onto the enhanced frame and combined
    with the enhanced Y. Hue stays with the source. This is not a no-op flag.
    """
    from xraienhance.super_resolution import resize_rgb

    if len(source) < src_width * src_height * 3:
        raise ValueError("source RGB buffer is short")
    if len(enhanced) < dst_width * dst_height * 3:
        raise ValueError("enhanced RGB buffer is short")
    import numpy as np

    sized = source if (src_width, src_height) == (dst_width, dst_height) else resize_rgb(
        source, src_width, src_height, dst_width, dst_height
    )
    src = np.frombuffer(sized, dtype=np.uint8, count=dst_width * dst_height * 3).reshape(dst_height, dst_width, 3).astype(
        np.float32
    )
    enh = np.frombuffer(enhanced, dtype=np.uint8, count=dst_width * dst_height * 3).reshape(
        dst_height, dst_width, 3
    ).astype(np.float32)
    _y_src, cb, cr = _rgb_planes(src)
    y_enh, _cb_enh, _cr_enh = _rgb_planes(enh)
    return _planes_to_rgb(y_enh, cb, cr)


def _rgb_planes(image):
    red = image[:, :, 0]
    green = image[:, :, 1]
    blue = image[:, :, 2]
    luma = 0.299 * red + 0.587 * green + 0.114 * blue
    cb = 128.0 + (-0.168736 * red - 0.331264 * green + 0.5 * blue)
    cr = 128.0 + (0.5 * red - 0.418688 * green - 0.081312 * blue)
    return luma, cb, cr


def _planes_to_rgb(luma, cb, cr):
    import numpy as np

    cb_shift = cb - 128.0
    cr_shift = cr - 128.0
    red = luma + 1.402 * cr_shift
    green = luma - 0.344136 * cb_shift - 0.714136 * cr_shift
    blue = luma + 1.772 * cb_shift
    stacked = np.stack((red, green, blue), axis=2)
    return np.clip(np.rint(stacked), 0, 255).astype(np.uint8).tobytes()


def transfer_chroma(source_rgb: bytes, enhanced_rgb: bytes, width: int, height: int) -> bytes:
    """Keep the source color and take luminance from the enhanced frame.

    Both buffers are packed RGB24 of ``width`` by ``height``. This is the
    Keep Original Color switch: BT.601 Y from the model, U and V from the source.
    """
    import numpy as np

    plane = width * height * 3
    if len(source_rgb) < plane or len(enhanced_rgb) < plane:
        raise ValueError("RGB buffer is shorter than width*height*3")
    source = np.frombuffer(source_rgb, dtype=np.uint8, count=plane).reshape(height, width, 3).astype(np.float32)
    enhanced = np.frombuffer(enhanced_rgb, dtype=np.uint8, count=plane).reshape(height, width, 3).astype(np.float32)

    def yuv(rgb):
        red, green, blue = rgb[:, :, 0], rgb[:, :, 1], rgb[:, :, 2]
        luma = 0.299 * red + 0.587 * green + 0.114 * blue
        chroma_u = -0.168736 * red - 0.331264 * green + 0.5 * blue
        chroma_v = 0.5 * red - 0.418688 * green - 0.081312 * blue
        return luma, chroma_u, chroma_v

    luma, _unused_u, _unused_v = yuv(enhanced)
    _unused_y, chroma_u, chroma_v = yuv(source)
    red = luma + 1.402 * chroma_v
    green = luma - 0.344136 * chroma_u - 0.714136 * chroma_v
    blue = luma + 1.772 * chroma_u
    merged = np.stack([red, green, blue], axis=-1)
    return np.clip(np.rint(merged), 0, 255).astype(np.uint8).tobytes()
