"""Encoder names and color facts taken from the Ghidra pass.

See XRAIENHANCE_ARCHITECTURE.md section 8. Numeric codec ids match the
decompiled selector. Pixel-format numbers match DgAIFactory::RGBA2RGB.
"""

from __future__ import annotations

# Hardware argument used by FUN_14003f1e0: 1 NVENC, 2 QSV, 3 AMF.
HARDWARE_ENCODERS = {
    (0x1B, 1): "h264_nvenc",
    (0x1B, 2): "h264_qsv",
    (0x1B, 3): "h264_amf",
    (0xAD, 1): "hevc_nvenc",
    (0xAD, 2): "hevc_qsv",
    (0xAD, 3): "hevc_amf",
}

SOFTWARE_ENCODERS = {
    0x1B: "libx264",
    0xAD: "libx265",
    0x93: "prores",
    0xE2: "libsvtav1",
}

# AV_PIX_FMT_RGBA == 26 == 0x1A, AV_PIX_FMT_RGB24 == 2, observed in RGBA2RGB.
PIX_RGBA = 0x1A
PIX_RGB24 = 2

# setTileSize stores an integer. 8 matches the exported align8 helper.
TILE_ALIGNMENT = 8
# Overlap was not recovered from CalculateTileSize. 16 is this project's default.
DEFAULT_OVERLAP = 16
DEFAULT_TILE = 768

# ImageAI::Init names TensorRT, then ONNX, then OpenVINO.
BACKEND_ORDER = ("tensorrt", "onnx", "openvino", "copy")


# FUN_140039ea0 quality argument. Fast / medium / lossless are the named
# branches. High is the unnamed else branch, which is the one that sets a
# real quality target (NVENC CQ 21, software CRF 19).
QUALITY_FAST = "fast"
QUALITY_MEDIUM = "medium"
QUALITY_HIGH = "high"
QUALITY_LOSSLESS = "lossless"
QUALITIES = (QUALITY_FAST, QUALITY_MEDIUM, QUALITY_HIGH, QUALITY_LOSSLESS)


def encoder_name(codec_id: int, hardware: int | None) -> str:
    if hardware:
        named = HARDWARE_ENCODERS.get((codec_id, hardware))
        if named:
            return named
    software = SOFTWARE_ENCODERS.get(codec_id)
    if software:
        return software
    raise ValueError(f"no encoder for codec {codec_id:#x} hardware {hardware}")


def output_size(width: int, height: int, scale: int) -> tuple[int, int]:
    """Coded output size. The encoder writes this size with no crop to 2160."""
    return width * scale, height * scale


def resolution_caption(width: int, height: int) -> str:
    """UI label. 3840×2160 is the marketing name; the coded size is separate."""
    coded = f"{width} × {height}"
    if width >= 3840 and height >= 2160:
        marketing = "4K (3840 × 2160)"
    elif width >= 1920 and height >= 1080:
        marketing = "1080P (1920 × 1080)"
    else:
        return f"Resolution: {coded}"
    if (width, height) in {(3840, 2160), (1920, 1080)}:
        return f"Resolution: {marketing}"
    return f"Resolution: {marketing} · coded {coded}"


def _family(encoder: str) -> str:
    if encoder.endswith("_nvenc"):
        return "nvenc"
    if encoder.endswith("_qsv"):
        return "qsv"
    if encoder.endswith("_amf"):
        return "amf"
    if encoder in {"libx264", "libx265"}:
        return "software"
    return "other"


def _normalize_quality(quality: str) -> str:
    return quality if quality in QUALITIES else QUALITY_HIGH


def encoder_args(
    encoder: str,
    width: int,
    height: int,
    quality: str = QUALITY_HIGH,
    gop: int | None = None,
) -> list[str]:
    """Private options from aiproc FUN_140039ea0, plus the GOP.

    ``gop`` None keeps the recovered 4K profile (250, and no GOP below 1080p).
    An export value such as 30 is written at every resolution.
    """
    quality = _normalize_quality(quality)
    family = _family(encoder)
    args = _rate_args(family, quality)
    args.extend(_profile_args(encoder, width, height, quality))
    if gop is None:
        args.extend(_gop_args(encoder, width, height))
    else:
        args.extend(_explicit_gop(encoder, int(gop)))
    return args


def output_pix_fmt(encoder: str, quality: str = QUALITY_HIGH) -> str | None:
    quality = _normalize_quality(quality)
    if quality == QUALITY_LOSSLESS and encoder in {"libx264", "libx265"}:
        return "yuv444p"
    if encoder.endswith(("_nvenc", "_qsv", "_amf")) or encoder in {"libx264", "libx265", "libsvtav1"}:
        return "yuv420p"
    return None


def _rate_args(family: str, quality: str) -> list[str]:
    if family == "nvenc":
        if quality == QUALITY_FAST:
            return ["-preset", "fast", "-rc", "vbr"]
        if quality == QUALITY_MEDIUM:
            return ["-preset", "medium", "-rc", "vbr"]
        if quality == QUALITY_LOSSLESS:
            return ["-preset", "lossless", "-rc", "vbr_hq"]
        return ["-preset", "slow", "-rc", "vbr", "-cq", "21", "-qmin", "5", "-qmax", "25"]
    if family == "qsv":
        if quality == QUALITY_FAST:
            return ["-preset", "veryfast"]
        if quality == QUALITY_MEDIUM:
            return ["-preset", "fast"]
        if quality == QUALITY_LOSSLESS:
            return ["-preset", "veryslow"]
        return ["-preset", "medium", "-look_ahead", "0", "-q:v", "25"]
    if family == "amf":
        if quality == QUALITY_FAST:
            return ["-rc", "cqp", "-quality", "speed"]
        if quality == QUALITY_MEDIUM:
            return ["-rc", "cqp", "-quality", "balanced"]
        if quality == QUALITY_LOSSLESS:
            return ["-rc", "cqp", "-quality", "quality", "-qp_i", "0", "-qp_p", "0", "-qp_b", "0"]
        return ["-rc", "cqp", "-quality", "quality", "-qp_i", "22", "-qp_p", "22", "-qp_b", "22"]
    if family == "software":
        if quality == QUALITY_FAST:
            return ["-preset", "fast", "-crf", "31"]
        if quality == QUALITY_MEDIUM:
            return ["-preset", "medium", "-crf", "22"]
        if quality == QUALITY_LOSSLESS:
            return ["-preset", "slower", "-qp", "0"]
        return ["-preset", "slow", "-crf", "19"]
    return []


def _profile_args(encoder: str, width: int, height: int, quality: str) -> list[str]:
    if encoder in {"libx265", "hevc_nvenc", "hevc_qsv", "hevc_amf"}:
        return ["-profile:v", "main"]
    h264 = encoder in {"libx264", "h264_nvenc", "h264_qsv", "h264_amf"}
    if not h264:
        return []
    if quality == QUALITY_LOSSLESS and encoder == "libx264":
        return ["-profile:v", "high444"]
    if quality == QUALITY_LOSSLESS:
        return ["-profile:v", "high"]
    if width < 641 and height < 481:
        return ["-profile:v", "baseline"]
    if width > 1920 or height > 1080:
        return ["-profile:v", "high"]
    return ["-profile:v", "main"]


def _gop_args(encoder: str, width: int, height: int) -> list[str]:
    """mp4_4k.json uses GOP 250. HEVC 4K uses no B-frames; H.264 4K uses 2."""
    if width <= 1920 and height <= 1080:
        return []
    return _explicit_gop(encoder, 250)


def _explicit_gop(encoder: str, gop: int) -> list[str]:
    text = str(max(1, int(gop)))
    if encoder in {"libx265", "hevc_nvenc", "hevc_qsv", "hevc_amf"}:
        return ["-g", text, "-bf", "0"]
    if encoder in {"libx264", "h264_nvenc", "h264_qsv", "h264_amf"}:
        return ["-g", text, "-bf", "2"]
    return ["-g", text]
