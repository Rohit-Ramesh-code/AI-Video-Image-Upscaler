"""Drop parsing, timeline labels, trim decision, and a short synthetic clip."""

from __future__ import annotations

import os
import queue
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from xraienhance.ffmpeg_io import FfmpegError, ffmpeg_path, ffprobe_path, probe, trim_file
from xraienhance.player_logic import (
    VIDEO_EXTENSIONS,
    clamp_range,
    format_fps,
    format_hms,
    min_span,
    parse_drop_payload,
    preview_size,
    should_trim,
)
from xraienhance.preview_decode import PreviewSession
from xraienhance.worker import _maybe_trim


class DropParseTests(unittest.TestCase):
    def test_uri_list_decodes_spaces_and_keeps_every_file(self) -> None:
        payload = "\r\n".join(
            [
                "# comment",
                "file:///C:/Users/me/My%20Video.mp4",
                "file://localhost/C:/clips/b.mkv",
                "",
            ]
        )
        self.assertEqual(
            parse_drop_payload(payload),
            ["C:/Users/me/My Video.mp4", "C:/clips/b.mkv"],
        )

    def test_percent_encoded_unicode_and_crlf(self) -> None:
        payload = "file:///C:/Users/me/caf%C3%A9.mov\r\nfile:///D:/plain.webm\n"
        self.assertEqual(parse_drop_payload(payload.encode("utf-8")), ["C:/Users/me/café.mov", "D:/plain.webm"])

    def test_tkdnd_braces_keep_spaces_and_a_second_path(self) -> None:
        payload = "{C:/Users/me/My Video.mp4} C:/clips/b.mkv"
        self.assertEqual(parse_drop_payload(payload), ["C:/Users/me/My Video.mp4", "C:/clips/b.mkv"])

    def test_unbraced_path_with_spaces_stays_one_path(self) -> None:
        payload = r"C:\Users\me\My Video.mp4"
        self.assertEqual(parse_drop_payload(payload), [payload])

    def test_bare_paths_and_an_already_split_list(self) -> None:
        self.assertEqual(parse_drop_payload("C:/a.mp4 C:/b.mkv"), ["C:/a.mp4", "C:/b.mkv"])
        listed = [r"C:\dir\my clip.avi", "file:///C:/other.m4v"]
        self.assertEqual(parse_drop_payload(listed), [r"C:\dir\my clip.avi", "C:/other.m4v"])

    def test_empty_payload(self) -> None:
        self.assertEqual(parse_drop_payload(""), [])
        self.assertEqual(parse_drop_payload(None), [])
        self.assertEqual(parse_drop_payload("   \r\n# only a note\r\n"), [])


class TimecodeTests(unittest.TestCase):
    def test_hhmmss_matches_the_default_width(self) -> None:
        self.assertEqual(format_hms(0), "00:00:00")
        self.assertEqual(format_hms(None), "00:00:00")
        self.assertEqual(format_hms(5), "00:00:05")
        self.assertEqual(format_hms(65), "00:01:05")
        self.assertEqual(format_hms(3661), "01:01:01")
        self.assertEqual(format_hms(0.4), "00:00:00")
        self.assertEqual(format_hms(0.5), "00:00:01")

    def test_fps_label_is_zero_when_unknown(self) -> None:
        self.assertEqual(format_fps(None), "0")
        self.assertEqual(format_fps(0), "0")
        self.assertEqual(format_fps(25), "25")
        self.assertEqual(format_fps(29.97), "29.97")


class RangeClampTests(unittest.TestCase):
    def test_full_file_and_left_cannot_cross_right(self) -> None:
        self.assertEqual(clamp_range(0, 10, 10, 30), (0.0, 10.0))
        self.assertEqual(clamp_range(9.95, 10, 10, 30, anchor="end"), (9.9, 10.0))
        self.assertEqual(clamp_range(0, 0.02, 10, 30, anchor="start"), (0.0, 0.1))

    def test_one_frame_wins_when_it_is_longer_than_a_tenth(self) -> None:
        self.assertAlmostEqual(min_span(10, 5), 0.2)
        self.assertEqual(clamp_range(9.95, 10, 10, 5, anchor="end"), (9.8, 10.0))
        self.assertAlmostEqual(min_span(10, 60), 0.1)

    def test_span_cannot_exceed_a_short_file(self) -> None:
        self.assertAlmostEqual(min_span(0.05, 30), 0.05)
        self.assertEqual(clamp_range(0, 0.05, 0.05, 30), (0.0, 0.05))

    def test_preview_width_caps_near_480(self) -> None:
        self.assertEqual(preview_size(1920, 1080), (480, 270))
        self.assertEqual(preview_size(320, 240), (320, 240))


class ShouldTrimTests(unittest.TestCase):
    def test_full_range_does_not_trim(self) -> None:
        self.assertFalse(should_trim(0, None, 10))
        self.assertFalse(should_trim(0, 10, 10))
        self.assertFalse(should_trim(0.04, 9.96, 10))
        self.assertFalse(should_trim(0.05, 9.95, 10))
        self.assertFalse(should_trim(0, 10, None))

    def test_partial_range_trims(self) -> None:
        self.assertTrue(should_trim(0, 9.94, 10))
        self.assertTrue(should_trim(0.06, 10, 10))
        self.assertTrue(should_trim(1, 2, 10))
        self.assertTrue(should_trim(1, None, None))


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


@unittest.skipUnless(_ffmpeg_ready(), "ffmpeg is not installed")
class SyntheticTrimTests(unittest.TestCase):
    def test_probe_duration_and_partial_trim_is_shorter(self) -> None:
        with tempfile.TemporaryDirectory(prefix="xrai-trim-") as temp_name:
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
                    "color=c=red:s=160x120:r=25:d=2",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=440:duration=2",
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
            info = probe(source)
            self.assertEqual(info["width"], 160)
            self.assertEqual(info["height"], 120)
            self.assertAlmostEqual(info["fps"], 25, delta=0.1)
            self.assertAlmostEqual(info["duration"], 2.0, delta=0.2)
            self.assertIn("field_order", info)
            self.assertIn("nb_frames", info)

            duration = float(info["duration"])
            self.assertFalse(should_trim(0, duration, duration))
            temps: list[Path] = []
            self.assertEqual(_maybe_trim({"trim": {"start": 0.0, "end": duration}}, source, temps), source)
            self.assertEqual(temps, [])

            partial = temp / "partial.mp4"
            trim_file(source, partial, 0.5, 1.2)
            trimmed = probe(partial)
            self.assertLess(trimmed["duration"], info["duration"] - 0.4)
            self.assertAlmostEqual(trimmed["duration"], 0.7, delta=0.25)
            self.assertTrue(_has_audio(partial))

            temps = []
            produced = _maybe_trim({"trim": {"start": 0.5, "end": 1.2}}, source, temps)
            self.assertNotEqual(produced, source)
            self.assertLess(probe(produced)["duration"], info["duration"] - 0.4)
            self.assertTrue(should_trim(0.5, 1.2, duration))
            for path in temps:
                path.unlink(missing_ok=True)

            session = PreviewSession()
            token = session.grab(source, 0.0, 160, 120)
            frame = _wait_frame(session, token)
            session.close()
            self.assertEqual(len(frame), 160 * 120 * 3)
            import tkinter as tk

            root = tk.Tk()
            root.withdraw()
            try:
                image = tk.PhotoImage(master=root, data=b"P6\n160 120\n255\n" + frame)
                self.assertEqual((image.width(), image.height()), (160, 120))
            finally:
                root.destroy()


def _has_audio(path: Path) -> bool:
    proc = subprocess.run(
        [
            ffprobe_path(),
            "-v",
            "error",
            "-show_entries",
            "stream=codec_type",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    return '"codec_type": "audio"' in proc.stdout or '"codec_type":"audio"' in proc.stdout


def _wait_frame(session: PreviewSession, token: int) -> bytes:
    import time

    deadline = time.time() + 15
    while time.time() < deadline:
        try:
            got, blob = session.queue.get(timeout=0.2)
        except queue.Empty:
            continue
        if got == token:
            return blob
    raise AssertionError("preview frame did not arrive")


@unittest.skipUnless(sys.platform == "win32", "Windows drop target")
class WindowsDropTargetTests(unittest.TestCase):
    def test_posted_drop_reaches_the_callback(self) -> None:
        import tkinter as tk

        from xraienhance.win_drop import register_file_drop

        root = tk.Tk()
        root.withdraw()
        canvas = tk.Canvas(root, width=120, height=80)
        canvas.pack()
        found: list[list[str]] = []
        self.assertTrue(register_file_drop(canvas, found.append))
        path = r"C:\Videos\My Clip.mp4"
        handle = _hdrop([path])
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t]
        user32.PostMessageW.restype = wintypes.BOOL
        posted = user32.PostMessageW(int(canvas.winfo_id()), 0x0233, int(handle), 0)
        self.assertTrue(posted)
        canvas.event_generate("<Motion>", x=4, y=4)
        root.update()
        import time

        time.sleep(0.12)
        root.update()
        root.destroy()
        self.assertEqual(found, [[path]])


def _hdrop(paths: list[str]):
    import ctypes
    from ctypes import wintypes

    class DropFiles(ctypes.Structure):
        _fields_ = [
            ("pFiles", wintypes.DWORD),
            ("x", wintypes.LONG),
            ("y", wintypes.LONG),
            ("fNC", wintypes.BOOL),
            ("fWide", wintypes.BOOL),
        ]

    payload = ("\0".join(paths) + "\0\0").encode("utf-16le")
    header = DropFiles()
    header.pFiles = ctypes.sizeof(DropFiles)
    header.fWide = True
    kernel32 = ctypes.windll.kernel32
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    size = ctypes.sizeof(DropFiles) + len(payload)
    handle = kernel32.GlobalAlloc(0x0002, size)
    if not handle:
        raise AssertionError("GlobalAlloc failed")
    pointer = kernel32.GlobalLock(handle)
    ctypes.memmove(pointer, ctypes.byref(header), ctypes.sizeof(header))
    ctypes.memmove(pointer + ctypes.sizeof(header), payload, len(payload))
    kernel32.GlobalUnlock(handle)
    return handle


class AppPlayerTests(unittest.TestCase):
    def test_play_does_nothing_without_a_clip_and_ranges_round_trip(self) -> None:
        os.environ["XRAIENHANCE_SMOKE"] = "1"
        import tkinter as tk

        from xraienhance import ui as ui_module
        from xraienhance.ui import App

        root_probe = ui_module.probe

        def fake_probe(path: Path) -> dict:
            duration = 5.0 if path.name.startswith("b") else 10.0
            return {
                "width": 64,
                "height": 64,
                "fps": 10.0,
                "nb_frames": int(duration * 10),
                "field_order": "progressive",
                "duration": duration,
            }

        ui_module.probe = fake_probe
        app = None
        try:
            app = App()
            app.update_idletasks()
            self.assertEqual(app.lab_start.cget("text"), "00:00:00")
            self.assertEqual(app.lab_duration.cget("text"), "00:00:00")
            self.assertEqual(app.lab_end.cget("text"), "00:00:00")
            self.assertEqual(app.lab_fps.cget("text"), "0")
            app._toggle_playback()
            self.assertFalse(app._playing)

            app._request_frame = lambda: None  # type: ignore[method-assign]
            first = Path("C:/Videos/a clip.mp4")
            second = Path("C:/Videos/b clip.mkv")
            app._add_path(first)
            self.assertEqual(app.lab_start.cget("text"), "00:00:00")
            self.assertEqual(app.lab_duration.cget("text"), "00:00:10")
            self.assertEqual(app.lab_end.cget("text"), "00:00:10")
            self.assertEqual(app.lab_fps.cget("text"), "10")
            self.assertEqual(app._position, 0.0)
            app._set_range(1.0, 4.0)
            app._position = 2.0
            app._refresh_time_labels()
            self.assertEqual(app.lab_start.cget("text"), "00:00:01")
            self.assertEqual(app.lab_duration.cget("text"), "00:00:03")
            self.assertEqual(app.lab_end.cget("text"), "00:00:04")

            app._add_path(second)
            self.assertEqual(app.lab_end.cget("text"), "00:00:05")
            app._select_clip(0)
            self.assertEqual(app._in_point, 1.0)
            self.assertEqual(app._out_point, 4.0)
            self.assertEqual(app._position, 2.0)
            self.assertEqual(app.lab_duration.cget("text"), "00:00:03")

            job = app._build_job(first)
            self.assertEqual(job["trim"], {"start": 1.0, "end": 4.0})
            other = app._build_job(second)
            self.assertEqual(other["trim"]["start"], 0.0)
            self.assertEqual(other["trim"]["end"], 5.0)

            app.timeline.configure(width=220, height=28)
            app.update_idletasks()
            sought: list[float] = []

            def record_frame() -> None:
                sought.append(app._position)

            app._request_frame = record_frame  # type: ignore[method-assign]
            app._playing = False
            event = tk.Event()
            event.x = int(app._x_for_time(3.0))
            app._on_timeline_press(event)
            app._on_timeline_release(event)
            self.assertTrue(sought)
            self.assertGreaterEqual(app._position, app._in_point)
            self.assertLessEqual(app._position, app._out_point)
            self.assertIn(first.suffix.lower(), VIDEO_EXTENSIONS)
        finally:
            ui_module.probe = root_probe
            if app is not None:
                try:
                    app.destroy()
                except tk.TclError:
                    pass


if __name__ == "__main__":
    unittest.main()
