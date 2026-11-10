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


def encoder_name(codec_id: int, hardware: int | None) -> str:
    if hardware:
        named = HARDWARE_ENCODERS.get((codec_id, hardware))
        if named:
            return named
    software = SOFTWARE_ENCODERS.get(codec_id)
    if software:
        return software
    raise ValueError(f"no encoder for codec {codec_id:#x} hardware {hardware}")
