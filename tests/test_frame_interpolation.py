"""Frame interpolation: timing math, cut decisions, and a short synthetic clip."""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from xraienhance.ffmpeg_io import FfmpegError, decode_rgb24, ffmpeg_path, ffprobe_path, probe
from xraienhance.frame_interpolation import (
    SCENE_CUT_THRESHOLD,
    atempo_chain,
    duration_scale,
    gap_actions,
    interpolate,
    is_hard_cut,
    output_fps,
    output_frame_count,
    plan_timeline,
    require_factor,
    rubberband_filter,
    shot_ranges,
)


def _rgb(width: int, height: int, color: tuple[int, int, int]) -> bytes:
    pixel = bytes(color)
    return pixel * (width * height)


def _tempo_product(chain: str) -> float:
    product = 1.0
    for stage in chain.split(","):
        product *= float(stage.split("=", 1)[1])
    return product


class DecisionTests(unittest.TestCase):
    def test_factor_must_be_2_through_5(self) -> None:
        for factor in (2, 3, 4, 5):
            self.assertEqual(require_factor(factor), factor)
        for factor in (0, 1, 6, -2):
            with self.assertRaises(ValueError):
                require_factor(factor)
        with self.assertRaises(ValueError):
            require_factor(True)  # type: ignore[arg-type]

    def test_rate_and_duration(self) -> None:
        self.assertAlmostEqual(output_fps(24, 2, False), 48)
        self.assertAlmostEqual(output_fps(24, 5, False), 120)
        self.assertAlmostEqual(output_fps(24, 4, True), 24)
        self.assertEqual(duration_scale(3, False), 1)
        self.assertEqual(duration_scale(3, True), 3)
        self.assertEqual(output_frame_count(10, 5), 50)

    def test_slow_motion_uses_longer_audio_filters(self) -> None:
        for factor in (2, 3, 4, 5):
            self.assertAlmostEqual(_tempo_product(atempo_chain(factor)), 1.0 / factor, places=6)
            for stage in atempo_chain(factor).split(","):
                tempo = float(stage.split("=", 1)[1])
                self.assertGreaterEqual(tempo, 0.5)
                self.assertLessEqual(tempo, 2.0)
            self.assertIn(f"{1.0 / factor:.8f}", rubberband_filter(factor))
            self.assertIn("pitch=1", rubberband_filter(factor))

    def test_cut_gaps_hold_and_other_gaps_blend(self) -> None:
        self.assertEqual(gap_actions(4, True, True), ["hold", "hold", "hold"])
        self.assertEqual(gap_actions(4, True, False), ["blend", "blend", "blend"])
        self.assertEqual(gap_actions(2, False, True), ["blend"])

        cuts = [False, False, False, True, False, False, False]
        held = plan_timeline(8, 2, cuts, True)
        blended = plan_timeline(8, 2, cuts, False)
        self.assertEqual(len(held), 16)
        self.assertEqual(len(blended), 16)
        self.assertEqual([slot["kind"] for slot in held if slot["left"] == 3 and slot["kind"] != "source"], ["hold"])
        self.assertEqual(
            [slot["kind"] for slot in blended if slot["left"] == 3 and slot["kind"] != "source"],
            ["blend"],
        )
        self.assertIsNone(next(slot["right"] for slot in held if slot["left"] == 3 and slot["kind"] == "hold"))
        self.assertEqual(shot_ranges(8, cuts, True), [(0, 4), (4, 8)])
        self.assertEqual(shot_ranges(8, cuts, False), [(0, 8)])

    def test_end_pad_keeps_exact_frame_count(self) -> None:
        slots = plan_timeline(4, 5, [False, False, False], False)
        self.assertEqual(len(slots), 20)
        self.assertEqual(slots[-1]["kind"], "hold")
        self.assertEqual(slots[-1]["left"], 3)

    def test_hard_cut_threshold(self) -> None:
        red = _rgb(4, 4, (255, 0, 0))
        blue = _rgb(4, 4, (0, 0, 255))
        near = _rgb(4, 4, (250, 5, 5))
        self.assertTrue(is_hard_cut(red, blue))
        self.assertFalse(is_hard_cut(red, near))
        self.assertFalse(is_hard_cut(red, red, threshold=SCENE_CUT_THRESHOLD))
        with self.assertRaises(ValueError):
            is_hard_cut(red, blue + b"\x00")


def _ffmpeg_ready() -> bool:
    try:
        ffmpeg_path()
        ffprobe_path()
    except FfmpegError:
        return False
    return True


def _run(command: list[str]) -> None:
    proc = subprocess.run(command, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise AssertionError((proc.stderr or proc.stdout or "ffmpeg failed")[-800:])


def _media(path: Path) -> dict:
    proc = subprocess.run(
        [
            ffprobe_path(),
            "-v",
            "error",
            "-show_entries",
            "format=duration:stream=codec_type,avg_frame_rate,duration,nb_frames",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(proc.stderr[-400:])
    payload = json.loads(proc.stdout)
    streams = payload.get("streams") or []
    video = next(item for item in streams if item.get("codec_type") == "video")
    audio = next((item for item in streams if item.get("codec_type") == "audio"), None)
    rate = video.get("avg_frame_rate") or "0/1"
    num, den = (int(part) for part in rate.split("/"))
    frames = video.get("nb_frames")
    return {
        "fps": num / den if den else 0.0,
        "duration": float(payload["format"]["duration"]),
        "frames": int(frames) if str(frames).isdigit() else None,
        "audio_duration": float(audio["duration"]) if audio and str(audio.get("duration", "N/A")) not in {"N/A", ""} else None,
    }


def _mean_rgb(frame: bytes) -> tuple[float, float, float]:
    import numpy as np

    pixels = np.frombuffer(frame, dtype=np.uint8).reshape(-1, 3).astype("float32")
    mean = pixels.mean(axis=0)
    return float(mean[0]), float(mean[1]), float(mean[2])


@unittest.skipUnless(_ffmpeg_ready(), "ffmpeg is not installed")
class SyntheticClipTests(unittest.TestCase):
    def test_factor_2_keeps_duration_and_slow_motion_doubles_it(self) -> None:
        with tempfile.TemporaryDirectory(prefix="xrai-fi-") as temp_name:
            temp = Path(temp_name)
            source = temp / "source.mp4"
            _run(
                [
                    ffmpeg_path(),
                    "-y",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "color=c=green:s=64x64:r=10:d=1",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=440:sample_rate=44100:duration=1",
                    "-shortest",
                    "-c:v",
                    "libx264",
                    "-pix_fmt",
                    "yuv420p",
                    "-c:a",
                    "aac",
                    str(source),
                ]
            )
            origin = _media(source)
            events: list[dict] = []
            normal = temp / "x2.mp4"
            interpolate(source, normal, factor=2, slow_motion=False, skip_scene_changes=True, progress_cb=events.append)
            fast = _media(normal)
            self.assertAlmostEqual(fast["duration"], origin["duration"], delta=0.2)
            self.assertAlmostEqual(fast["fps"], origin["fps"] * 2, delta=0.5)
            if fast["frames"] is not None and origin["frames"] is not None:
                self.assertAlmostEqual(fast["frames"], origin["frames"] * 2, delta=1)
            self.assertEqual(events[-1]["event"], "done")
            self.assertIn(events[-1]["audio"], {"copy", "aac"})
            self.assertFalse(events[-1]["slow_motion"])

            slow_path = temp / "slow.mp4"
            slow_events: list[dict] = []
            interpolate(
                source,
                slow_path,
                factor=2,
                slow_motion=True,
                skip_scene_changes=True,
                progress_cb=slow_events.append,
            )
            slow = _media(slow_path)
            self.assertAlmostEqual(slow["duration"], origin["duration"] * 2, delta=0.25)
            self.assertAlmostEqual(slow["fps"], origin["fps"], delta=0.5)
            if slow["frames"] is not None and origin["frames"] is not None:
                self.assertAlmostEqual(slow["frames"], origin["frames"] * 2, delta=1)
            self.assertIn(slow_events[-1]["audio"], {"rubberband", "atempo"})
            if slow["audio_duration"] is not None:
                self.assertAlmostEqual(slow["audio_duration"], slow["duration"], delta=0.35)

    def test_skip_scene_changes_does_not_mix_a_hard_cut(self) -> None:
        with tempfile.TemporaryDirectory(prefix="xrai-fi-cut-") as temp_name:
            temp = Path(temp_name)
            source = temp / "cut.mp4"
            _run(
                [
                    ffmpeg_path(),
                    "-y",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "color=c=red:s=64x64:r=10:d=0.4",
                    "-f",
                    "lavfi",
                    "-i",
                    "color=c=blue:s=64x64:r=10:d=0.4",
                    "-filter_complex",
                    "[0:v][1:v]concat=n=2:v=1:a=0",
                    "-an",
                    "-c:v",
                    "libx264",
                    "-pix_fmt",
                    "yuv420p",
                    str(source),
                ]
            )
            info = probe(source)
            skipped = temp / "skip.mp4"
            mixed = temp / "mix.mp4"
            interpolate(source, skipped, factor=2, slow_motion=False, skip_scene_changes=True)
            interpolate(source, mixed, factor=2, slow_motion=False, skip_scene_changes=False)
            skip_frames = list(decode_rgb24(skipped, info["width"], info["height"]))
            mix_frames = list(decode_rgb24(mixed, info["width"], info["height"]))
            self.assertTrue(_has_hard_join(skip_frames), _colors(skip_frames))
            self.assertFalse(_has_mixed_frame(skip_frames), _colors(skip_frames))
            self.assertTrue(_has_mixed_frame(mix_frames), _colors(mix_frames))


def _colors(frames: list[bytes]) -> list[tuple[float, float, float]]:
    return [_mean_rgb(frame) for frame in frames]


def _red(color: tuple[float, float, float]) -> bool:
    red, green, blue = color
    return red > green + 30 and red > blue + 30


def _blue(color: tuple[float, float, float]) -> bool:
    red, green, blue = color
    return blue > red + 30 and blue > green + 30


def _mixed(color: tuple[float, float, float]) -> bool:
    red, _green, blue = color
    return red > 40 and blue > 40 and abs(red - blue) < 50


def _has_hard_join(frames: list[bytes]) -> bool:
    colors = _colors(frames)
    return any(_red(colors[index]) and _blue(colors[index + 1]) for index in range(len(colors) - 1))


def _has_mixed_frame(frames: list[bytes]) -> bool:
    return any(_mixed(color) for color in _colors(frames))


if __name__ == "__main__":
    unittest.main()
