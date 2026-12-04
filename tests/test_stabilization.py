"""Crop-ratio math, preset mapping, and vidstab two-pass handoff."""

from __future__ import annotations

import hashlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from xraienhance.ffmpeg_io import FfmpegError, ffmpeg_path, ffprobe_path
from xraienhance.stabilization import (
    DEFAULT_BORDER,
    DEFAULT_CROP,
    DEFAULT_CROP_RATIO,
    DEFAULT_MODE,
    DEFAULT_PRESET,
    Analysis,
    analyze,
    crop_shift_pixels,
    deshake_filter,
    deshake_radius,
    dynamic_zoom_speed,
    transform_filter,
    transform_options,
    ui_defaults,
    stabilize,
)


class CropRatioMathTest(unittest.TestCase):
    def test_screenshot_defaults_on_1080p(self) -> None:
        self.assertEqual(crop_shift_pixels(1920, 1080, 10, 1.0), 108)
        self.assertEqual(dynamic_zoom_speed(10), 0.25)
        self.assertEqual(deshake_radius(10, 1.0), 16)

    def test_minimum_crop_fraction_uses_half_even_rounding(self) -> None:
        # 100 * 0.10 * 0.25 = 2.5, and round() uses half to even.
        self.assertEqual(crop_shift_pixels(200, 100, 10, 0.25), 2)

    def test_shift_budget_clamps_to_vidstab_range(self) -> None:
        self.assertEqual(crop_shift_pixels(800, 800, 100, 1.0), 500)
        self.assertEqual(crop_shift_pixels(100, 80, 0, 1.0), 0)

    def test_deshake_radius_steps_by_sixteen(self) -> None:
        self.assertEqual(deshake_radius(10, 0.5), 16)
        self.assertEqual(deshake_radius(20, 1.0), 32)
        self.assertEqual(deshake_radius(100, 1.0), 64)
        self.assertEqual(deshake_radius(0, 1.0), 0)
        self.assertEqual(deshake_radius(0.1, 0.25), 16)

    def test_ratio_out_of_range_is_rejected(self) -> None:
        for value in (-1, 100.01, float("nan")):
            with self.assertRaises(ValueError):
                crop_shift_pixels(100, 80, value, 1.0)
        with self.assertRaises(ValueError):
            dynamic_zoom_speed(True)  # type: ignore[arg-type]


class PresetMappingTest(unittest.TestCase):
    def test_best_stability_dynamic_default_border(self) -> None:
        options = transform_options("Best Stability", "Dynamic (Auto)", "Default", 10, 1920, 1080)
        self.assertEqual(options["smoothing"], 48)
        self.assertEqual(options["optzoom"], 2)
        self.assertEqual(options["zoom"], 0)
        self.assertEqual(options["zoomspeed"], 0.25)
        self.assertEqual(options["crop"], "black")
        self.assertEqual(options["maxshift"], 108)
        self.assertEqual(options["interpol"], "bicubic")

    def test_other_presets_and_crop_types(self) -> None:
        fastest = transform_options("Fastest", "Fixed (Auto)", "Replicate", 10, 640, 480)
        self.assertEqual(fastest["smoothing"], 6)
        self.assertEqual(fastest["optalgo"], "avg")
        self.assertEqual(fastest["optzoom"], 1)
        self.assertEqual(fastest["crop"], "keep")
        self.assertEqual(fastest["maxshift"], crop_shift_pixels(640, 480, 10, 0.5))

        custom = transform_options("Balanced", "Customize", "Reflect", 10, 640, 480)
        self.assertEqual(custom["optzoom"], 0)
        self.assertEqual(custom["zoom"], 10)
        self.assertEqual(custom["crop"], "black")
        self.assertEqual(custom["smoothing"], 15)

        quiet = transform_options("Minimum Crop", "Dynamic (Auto)", "Default", 10, 200, 100)
        self.assertEqual(quiet["maxshift"], 2)
        self.assertEqual(quiet["maxangle"], 0.05)

    def test_filter_strings_carry_the_map(self) -> None:
        transforms = Path(r"C:\work\clip.xrai-stab.trf")
        graph = transform_filter(transforms, "Best Stability", "Default", "Dynamic (Auto)", 10, 1920, 1080)
        self.assertIn("vidstabtransform=", graph)
        self.assertIn("smoothing=48", graph)
        self.assertIn("optzoom=2", graph)
        self.assertIn("zoomspeed=0.25", graph)
        self.assertIn("crop=black", graph)
        self.assertIn("clip.xrai-stab.trf", graph)
        self.assertNotIn("scale=", graph)

        odd = transform_filter(transforms, "Best Stability", "Default", "Dynamic (Auto)", 10, 1919, 1080)
        self.assertIn("scale=trunc(iw/2)*2:trunc(ih/2)*2", odd)

        one_pass = deshake_filter("Best Stability", "Reflect", 10, 320, 240)
        self.assertIn("edge=mirror", one_pass)
        self.assertIn("rx=16", one_pass)
        self.assertIn("ry=16", one_pass)
        self.assertIn("blocksize=4", one_pass)
        replicate = deshake_filter("Fastest", "Replicate", 10, 320, 240)
        self.assertIn("edge=clamp", replicate)
        self.assertIn("search=less", replicate)
        self.assertIn("rx=16", replicate)

    def test_unknown_names_are_rejected(self) -> None:
        with self.assertRaises(ValueError):
            transform_options("Cinema", "Dynamic (Auto)", "Default", 10, 100, 80)
        with self.assertRaises(ValueError):
            deshake_filter("Best Stability", "Green", 10, 100, 80)

    def test_ui_defaults_match_the_screenshot(self) -> None:
        shown = ui_defaults()
        self.assertEqual(shown["enabled"], False)
        self.assertEqual(shown["mode"], DEFAULT_MODE)
        self.assertEqual(shown["preset"], DEFAULT_PRESET)
        self.assertEqual(shown["border_color"], DEFAULT_BORDER)
        self.assertEqual(shown["crop_type"], DEFAULT_CROP)
        self.assertEqual(shown["crop_ratio"], 10)
        self.assertEqual(DEFAULT_CROP_RATIO, 10.0)
        self.assertEqual(DEFAULT_MODE, "Two Pass (Recommended)")
        self.assertEqual(DEFAULT_PRESET, "Best Stability")


class TwoPassHandoffTest(unittest.TestCase):
    def test_analyze_file_is_read_and_not_rewritten(self) -> None:
        ffmpeg = ffmpeg_path()
        with tempfile.TemporaryDirectory(prefix="xrai-stab-") as folder:
            root = Path(folder)
            source = root / "shaky.mp4"
            output = root / "stable.mp4"
            _write_shaky_clip(ffmpeg, source)
            notes: list[float] = []
            analysis = analyze(
                source,
                mode="Two Pass (Recommended)",
                preset="Best Stability",
                progress_cb=notes.append,
            )
            self.assertIsInstance(analysis, Analysis)
            self.assertTrue(analysis.path.is_file())
            self.assertGreater(analysis.path.stat().st_size, 0)
            self.assertEqual(analysis.path, source.with_suffix(".xrai-stab.trf"))
            digest = hashlib.sha256(analysis.path.read_bytes()).hexdigest()
            before = analysis.path.stat().st_mtime_ns

            stabilize(
                source,
                output,
                mode="Two Pass (Recommended)",
                preset="Best Stability",
                border_color="Default",
                crop_type="Dynamic (Auto)",
                crop_ratio=10,
                analysis_path=analysis,
                progress_cb=notes.append,
            )
            self.assertEqual(hashlib.sha256(analysis.path.read_bytes()).hexdigest(), digest)
            self.assertEqual(analysis.path.stat().st_mtime_ns, before)
            self.assertTrue(output.is_file())
            self.assertGreater(output.stat().st_size, 0)
            info = _probe_json(output)
            video = next(stream for stream in info["streams"] if stream["codec_type"] == "video")
            audio = [stream for stream in info["streams"] if stream["codec_type"] == "audio"]
            self.assertEqual(int(video["width"]), 320)
            self.assertEqual(int(video["height"]), 240)
            self.assertEqual(len(audio), 1)
            self.assertEqual(notes[0], 0.0)
            self.assertEqual(notes[-1], 1.0)

            one_pass = root / "one-pass.mp4"
            stabilize(
                source,
                one_pass,
                mode="One Pass",
                preset="Fastest",
                border_color="Reflect",
                crop_type="Fixed (Auto)",
                crop_ratio=10,
            )
            self.assertTrue(one_pass.is_file())
            self.assertGreater(one_pass.stat().st_size, 0)

    def test_missing_analysis_file_is_an_error(self) -> None:
        with tempfile.TemporaryDirectory(prefix="xrai-stab-") as folder:
            root = Path(folder)
            source = root / "shaky.mp4"
            _write_shaky_clip(ffmpeg_path(), source)
            missing = root / "missing.trf"
            with self.assertRaises(FfmpegError):
                stabilize(
                    source,
                    root / "out.mp4",
                    mode="Two Pass (Recommended)",
                    analysis_path=missing,
                )


def _write_shaky_clip(ffmpeg: str, target: Path) -> None:
    result = subprocess.run(
        [
            ffmpeg,
            "-nostdin",
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=480x320:rate=20:duration=1.2",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=44100:duration=1.2",
            "-filter_complex",
            "[0:v]crop=320:240:x='80+40*sin(2*PI*t*2)':y='40+24*sin(2*PI*t*3)'[v]",
            "-map",
            "[v]",
            "-map",
            "1:a:0",
            "-shortest",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            str(target),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise AssertionError(result.stderr[-800:] or "could not write the synthetic clip")


def _probe_json(path: Path) -> dict:
    result = subprocess.run(
        [
            ffprobe_path(),
            "-v",
            "error",
            "-show_streams",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise AssertionError(result.stderr[-400:] or "ffprobe failed")
    return json.loads(result.stdout)


if __name__ == "__main__":
    unittest.main()
