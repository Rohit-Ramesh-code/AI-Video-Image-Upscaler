"""In-process checks for the clean-room contracts. No video file required."""

from xraienhance.color import premultiply_rgba, rgb_to_nchw_float
from xraienhance.contracts import encoder_name
from xraienhance.tiles import choose_tile, iter_tiles


def main() -> None:
    assert encoder_name(0x1B, 1) == "h264_nvenc"
    assert encoder_name(0xAD, 2) == "hevc_qsv"
    assert encoder_name(0x93, None) == "prores"
    rgb = premultiply_rgba(bytes([255, 0, 0, 128]), 1, 1)
    assert rgb == bytes([128, 0, 0])
    floats = rgb_to_nchw_float(bytes([255, 0, 0]), 1, 1)
    assert floats == [1.0, 0.0, 0.0]
    assert choose_tile(1920, 1080, 768) == 768
    assert choose_tile(100, 80, 64, [(32, 32), (96, 96)]) == 96
    assert list(iter_tiles(16, 16, 16, 0)) == [(0, 0, 16, 16)]
    print("selfcheck ok")


if __name__ == "__main__":
    main()
