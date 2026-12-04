"""Downscaled FFmpeg preview frames.

Silent preview: Tk has no audio-device path here without adding a dependency.
"""

from __future__ import annotations

import queue
import subprocess
import threading
from pathlib import Path

from xraienhance.ffmpeg_io import ffmpeg_path


def _no_window() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _kill(proc: subprocess.Popen | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.kill()
    except OSError:
        pass


def play_command(path: Path, start: float, end: float, width: int, height: int) -> list[str]:
    # Input-side -ss starts mid-file quickly. The encode trim is the accurate cut.
    span = max(0.0, float(end) - float(start))
    return [
        ffmpeg_path(),
        "-nostdin",
        "-v",
        "error",
        "-ss",
        f"{max(0.0, float(start)):.6f}",
        "-i",
        str(path),
        "-t",
        f"{max(span, 0.0):.6f}",
        "-an",
        "-vf",
        f"scale={int(width)}:{int(height)}:flags=bilinear",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "pipe:1",
    ]


def grab_command(path: Path, position: float, width: int, height: int) -> list[str]:
    return [
        ffmpeg_path(),
        "-nostdin",
        "-v",
        "error",
        "-ss",
        f"{max(0.0, float(position)):.6f}",
        "-i",
        str(path),
        "-frames:v",
        "1",
        "-an",
        "-vf",
        f"scale={int(width)}:{int(height)}:flags=bilinear",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "pipe:1",
    ]


class PreviewSession:
    """One preview ffmpeg at a time. A full queue holds a couple of frames, not the file."""

    def __init__(self) -> None:
        self.token = 0
        self.queue: queue.Queue[tuple[int, bytes]] = queue.Queue(maxsize=2)
        self.exhausted = False
        self._proc: subprocess.Popen[bytes] | None = None
        self._lock = threading.Lock()

    def close(self) -> None:
        with self._lock:
            self.token += 1
            proc = self._proc
            self._proc = None
        _kill(proc)
        self._drain()

    def play(self, path: Path, start: float, end: float, width: int, height: int) -> int:
        self.close()
        token = self.token
        self.exhausted = False
        proc = self._popen(play_command(path, start, end, width, height), width, height)
        with self._lock:
            if token != self.token:
                _kill(proc)
                return token
            self._proc = proc
        threading.Thread(target=self._read, args=(proc, token, width, height), daemon=True).start()
        return token

    def grab(self, path: Path, position: float, width: int, height: int) -> int:
        self.close()
        token = self.token
        self.exhausted = False
        threading.Thread(target=self._grab, args=(path, position, width, height, token), daemon=True).start()
        return token

    def _popen(self, command: list[str], width: int, height: int) -> subprocess.Popen[bytes]:
        return subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            bufsize=max(width * height * 3, 1),
            creationflags=_no_window(),
        )

    def _read(self, proc: subprocess.Popen[bytes], token: int, width: int, height: int) -> None:
        frame_bytes = width * height * 3
        stdout = proc.stdout
        try:
            if stdout is None:
                return
            while token == self.token:
                blob = stdout.read(frame_bytes)
                if token != self.token:
                    return
                if len(blob) != frame_bytes:
                    break
                while token == self.token:
                    try:
                        self.queue.put((token, blob), timeout=0.25)
                        break
                    except queue.Full:
                        continue
        finally:
            if token == self.token:
                self.exhausted = True
            _kill(proc)
            if proc.stdout is not None:
                proc.stdout.close()
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                pass
            with self._lock:
                if self._proc is proc:
                    self._proc = None

    def _grab(self, path: Path, position: float, width: int, height: int, token: int) -> None:
        frame_bytes = width * height * 3
        try:
            proc = self._popen(grab_command(path, position, width, height), width, height)
        except Exception:
            self._put(token, b"")
            return
        with self._lock:
            if token != self.token:
                _kill(proc)
                return
            self._proc = proc
        blob = b""
        try:
            if proc.stdout is not None:
                blob = proc.stdout.read(frame_bytes)
        finally:
            _kill(proc)
            if proc.stdout is not None:
                proc.stdout.close()
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                pass
            with self._lock:
                if self._proc is proc:
                    self._proc = None
        if token != self.token:
            return
        payload = blob if len(blob) == frame_bytes else b""
        self._put(token, payload)

    def _put(self, token: int, payload: bytes) -> None:
        while token == self.token:
            try:
                self.queue.put((token, payload), timeout=0.25)
                return
            except queue.Full:
                self._drain()

    def _drain(self) -> None:
        try:
            while True:
                self.queue.get_nowait()
        except queue.Empty:
            pass
