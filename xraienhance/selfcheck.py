"""In-process checks for the clean-room contracts. No video file required."""

from xraienhance.color import premultiply_rgba, rgb_to_nchw_float, transfer_chroma
from xraienhance.contracts import encoder_args, encoder_name, output_size, resolution_caption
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
    assert output_size(1920, 1088, 2) == (3840, 2176)
    nvenc = encoder_args("h264_nvenc", 3840, 2176, "high")
    assert nvenc[nvenc.index("-cq") + 1] == "21"
    assert nvenc[nvenc.index("-preset") + 1] == "slow"
    assert "high" in nvenc
    software = encoder_args("libx264", 3840, 2176, "high")
    assert software[software.index("-crf") + 1] == "19"
    caption = resolution_caption(3840, 2176)
    assert "4K (3840 × 2160)" in caption and "3840 × 2176" in caption
    forced = encoder_args("libx264", 1920, 1080, "high", gop=30)
    assert forced[forced.index("-g") + 1] == "30"
    tinted = transfer_chroma(bytes([255, 0, 0]), bytes([128, 128, 128]), 1, 1)
    assert tinted[0] > tinted[2]
    _super_resolution_checks()
    print("selfcheck ok")


def _super_resolution_checks() -> None:
    from xraienhance.color import preserve_source_chroma
    from xraienhance.super_resolution import (
        YADIF,
        SuperResolutionSettings,
        build_plan,
        deinterlace_filter,
        deinterlace_vf,
        list_gpus,
        settings_from_job,
    )

    assert deinterlace_filter("off", "tt") is None
    assert deinterlace_filter("auto", "progressive") is None
    assert deinterlace_filter("auto", None) is None
    assert deinterlace_filter("auto", "tt") == YADIF
    assert deinterlace_filter("force", "progressive") == YADIF
    odd = deinterlace_vf("force", "progressive", 1919, 1080)
    assert odd[0] is not None and odd[0].index("pad") < odd[0].index("yadif") < odd[0].index("crop")
    assert deinterlace_vf("force", "tt", 64, 64)[0] == YADIF

    kept = preserve_source_chroma(bytes([255, 0, 0]), 1, 1, bytes([0, 255, 0]), 1, 1)
    assert kept[0] > kept[1] and kept[0] > 200

    settings = SuperResolutionSettings(mode="scale", scale=3, target_width=1920, target_height=1080)
    scaled = build_plan(settings, 100, 80)
    assert (scaled.output_width, scaled.output_height) == (300, 240)
    assert scaled.network_scale == 4 and scaled.model_file and "RealESRGAN_x4plus" in scaled.model_file
    assert scaled.tile == 512 and scaled.denoise_strength == 0.35 and scaled.fp16 is False
    settings.fast = True
    fast = build_plan(settings, 100, 80)
    assert fast.model_file and "realesr-general-x4v3" in fast.model_file
    assert fast.tile == 768 and fast.fp16 is True and fast.denoise_strength == 0.35
    settings.high_quality = False
    quicker = build_plan(settings, 100, 80)
    assert quicker.tile == 1024 and quicker.overlap == 8 and quicker.denoise_strength == 0.0

    fitted = build_plan(SuperResolutionSettings(), 1280, 720)
    assert fitted.mode == "resolution"
    assert (fitted.output_width, fitted.output_height) == (1920, 1080)
    assert (fitted.content_width, fitted.content_height) == (1920, 1080)
    assert fitted.network_scale == 2
    wide = build_plan(SuperResolutionSettings(), 640, 480)
    assert (wide.output_width, wide.output_height) == (1920, 1080)
    assert wide.content_width < 1920 and wide.content_height == 1080
    assert wide.network_scale == 4

    settings.revert_defaults()
    assert settings.mode == "resolution" and settings.high_quality and not settings.fast
    assert (settings.target_width, settings.target_height) == (1920, 1080)
    assert settings.model_id == "detail" and settings.deinterlace == "auto" and settings.scale == 2

    job = settings_from_job(
        {
            "style": "smooth",
            "gpu": "CPU",
            "deinterlace": "force",
            "super_resolution": {
                "enabled": True,
                "style": "smooth",
                "scale_mode": "enhance",
                "scale": 4,
                "high_quality": False,
                "fast": True,
                "target_width": 1280,
                "target_height": 720,
                "keep_original_color": True,
            },
        }
    )
    assert job.mode == "scale" and job.scale == 4 and job.fast and job.keep_original_color
    assert job.gpu_index == -1 and job.deinterlace == "force"
    smooth = build_plan(job, 320, 240)
    assert smooth.model_file and "realesr-general-x4v3" in smooth.model_file
    assert (smooth.output_width, smooth.output_height) == (1280, 960)

    devices = list_gpus()
    assert devices and sum(1 for device in devices if device["default"]) == 1
    assert any(device["kind"] == "cpu" and device["index"] == -1 for device in devices)
    assert all(device["name"] and "index" in device for device in devices)
    print("gpus:", ", ".join(f"{device['name']}#{device['index']}" for device in devices))
    _yadif_frames()


def _yadif_frames() -> None:
    import subprocess
    import tempfile
    from pathlib import Path

    from xraienhance.ffmpeg_io import decode_rgb24, ffmpeg_path
    from xraienhance.super_resolution import YADIF, deinterlace_vf

    source = Path(tempfile.gettempdir()) / "xrai-deinterlace-check.mp4"
    made = subprocess.run(
        [
            ffmpeg_path(),
            "-nostdin",
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=red:s=64x64:r=1:d=1",
            "-pix_fmt",
            "yuv420p",
            str(source),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if made.returncode != 0:
        raise RuntimeError(made.stderr.strip() or "could not build the deinterlace sample")
    video_filter, width, height = deinterlace_vf("force", "progressive", 64, 64)
    assert video_filter == YADIF
    frames = list(decode_rgb24(source, width, height, video_filter))
    assert frames and len(frames[0]) == 64 * 64 * 3
    print(f"yadif frames: {len(frames)}")


if __name__ == "__main__":
    main()
