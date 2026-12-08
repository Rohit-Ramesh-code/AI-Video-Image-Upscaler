"""HTTP job API for XRAI Enhance.

The desktop app starts this listener while its window is open, on
``0.0.0.0`` port 8765, so a router can submit jobs without a second process.
Closing the window stops the listener and cancels a website job that is
still running. Local RUN and website jobs share one enhance at a time.

The same server can still be started on its own:

    python -m xraienhance.job_api --host 0.0.0.0 --port 8765

Do not run that command while the desktop app is open; both want port 8765.
Bind to ``127.0.0.1`` when only this PC should connect. Set
``XRAIENHANCE_API_TOKEN`` to require ``Authorization: Bearer``. When that
variable is empty, the API has no auth, same as the local CLI.

Endpoints:

- ``GET /health``
- ``POST /v1/jobs`` multipart field ``video`` plus optional ``settings`` JSON
- ``GET /v1/jobs/{id}``
- ``GET /v1/jobs/{id}/output``
- ``POST /v1/jobs/{id}/cancel``

Jobs run one at a time. A website job stays queued while a local RUN holds
the enhance, and a local RUN waits while a website job is enhancing.
"""

from __future__ import annotations

import argparse
import json
import mmap
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

from xraienhance.catalog import project_root

HOST = "127.0.0.1"
PORT = 8765
STYLES = ("detail", "smooth", "anime", "general", "copy")
SCALES = (2, 3, 4)
DEINTERLACE = {"auto": "auto", "off": "off", "force": "force", "yadif": "force"}
CODECS = ("H264", "HEVC", "AV1")
AUDIO = {"passthrough": "passthrough", "aac": "aac"}
FORMATS = ("mp4", "mkv", "mov")
QUALITIES = ("fast", "medium", "high", "lossless")
RESOLUTIONS = ((720, 480), (1280, 720), (1920, 1080), (2560, 1440), (3840, 2160))
FACTORS = (2, 3, 4, 5)
STAB_MODES = ("One Pass", "Two Pass (Recommended)")
STAB_PRESETS = ("Best Stability", "Fastest", "Balanced", "Minimum Crop")
BORDER_COLORS = ("Default", "Replicate", "Reflect")
CROP_TYPES = ("Fixed (Auto)", "Dynamic (Auto)", "Customize")
VIDEO_SUFFIXES = {".mp4", ".mkv", ".mov", ".avi", ".m4v", ".webm"}
Runner = Callable[[dict, Callable[[dict], None], threading.Event], None]


class EnhanceSlot:
    """One enhance at a time, shared by the window and website jobs."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._owner: str | None = None

    def holder(self) -> str | None:
        with self._lock:
            return self._owner

    def try_acquire(self, owner: str) -> bool:
        with self._lock:
            if self._owner in (None, owner):
                self._owner = owner
                return True
            return False

    def release(self, owner: str) -> None:
        with self._lock:
            if self._owner == owner:
                self._owner = None

    def wait_acquire(self, owner: str, cancel: threading.Event) -> bool:
        while not cancel.is_set():
            if self.try_acquire(owner):
                return True
            if cancel.wait(0.2):
                return False
        return False


enhance_slot = EnhanceSlot()


class JobCanceled(RuntimeError):
    """The caller asked this job to stop."""


class JobRejected(ValueError):
    """The settings or upload cannot be run."""


def jobs_root() -> Path:
    override = os.environ.get("XRAIENHANCE_API_JOBS", "").strip()
    return Path(override) if override else project_root() / "api-jobs"


def _bool(value: object, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off"}:
        return False
    raise JobRejected("Expected a boolean.")


def _choice(value: object, allowed: tuple[str, ...] | dict[str, str], label: str) -> str:
    text = str(value if value is not None else "").strip()
    if isinstance(allowed, dict):
        found = allowed.get(text.lower())
        if found:
            return found
        raise JobRejected(f"{label} must be one of {', '.join(allowed)}.")
    for item in allowed:
        if text.lower() == item.lower():
            return item
    raise JobRejected(f"{label} must be one of {', '.join(allowed)}.")


def _resolution(width: object, height: object) -> tuple[int, int]:
    try:
        pair = (int(width), int(height))
    except (TypeError, ValueError) as exc:
        raise JobRejected("Resolution must be one of the preset sizes.") from exc
    if pair not in RESOLUTIONS:
        raise JobRejected("Resolution must be 480P, 720P, 1080P, 2K, or 4K.")
    return pair


def normalize_settings(payload: dict | None) -> dict:
    """Return the worker settings, ignoring any client-supplied file paths."""
    raw = dict(payload or {})
    for key in ("input", "output", "model", "tile", "backend", "openvino_device", "encoder", "codec_id", "hardware"):
        raw.pop(key, None)
    super_raw = raw.get("super_resolution") if isinstance(raw.get("super_resolution"), dict) else {}
    export_raw = raw.get("export") if isinstance(raw.get("export"), dict) else {}
    interpolate_raw = raw.get("interpolate") if isinstance(raw.get("interpolate"), dict) else {}
    stabilize_raw = raw.get("stabilize") if isinstance(raw.get("stabilize"), dict) else {}
    trim_raw = raw.get("trim") if isinstance(raw.get("trim"), dict) else {}

    style = _choice(super_raw.get("style") or raw.get("style") or "detail", STYLES, "AI model")
    try:
        scale = int(super_raw.get("scale") if super_raw.get("scale") is not None else raw.get("scale", 2))
    except (TypeError, ValueError) as exc:
        raise JobRejected("Scale must be 2, 3, or 4.") from exc
    if scale not in SCALES:
        raise JobRejected("Scale must be 2, 3, or 4.")
    scale_mode = str(super_raw.get("scale_mode") or super_raw.get("mode") or "resolution").strip().lower()
    if scale_mode in {"enhance", "enhance_video", "scale"}:
        scale_mode = "enhance"
    elif scale_mode != "resolution":
        raise JobRejected("Scale mode must be resolution or enhance.")
    width, height = _resolution(super_raw.get("target_width", 1920), super_raw.get("target_height", 1080))
    deinterlace = _choice(raw.get("deinterlace") or super_raw.get("deinterlace") or "auto", DEINTERLACE, "Deinterlacing")
    quality = _choice(export_raw.get("quality") or raw.get("quality") or "high", QUALITIES, "Quality")
    high_quality = _bool(super_raw.get("high_quality"), quality == "high")
    fast = _bool(super_raw.get("fast"), quality == "fast")
    codec = _choice(export_raw.get("video_codec") or "H264", CODECS, "Video codec")
    audio = _choice(export_raw.get("audio") or "passthrough", AUDIO, "Audio codec")
    container = _choice(export_raw.get("format") or "mp4", FORMATS, "Format").lower()
    try:
        gop = int(export_raw.get("gop", 30))
    except (TypeError, ValueError) as exc:
        raise JobRejected("GOP must be a whole number from 1 to 1000.") from exc
    if not 1 <= gop <= 1000:
        raise JobRejected("GOP must be a whole number from 1 to 1000.")
    try:
        factor = int(interpolate_raw.get("factor", 2))
    except (TypeError, ValueError) as exc:
        raise JobRejected("Frame interpolation must be 2X, 3X, 4X, or 5X.") from exc
    if factor not in FACTORS:
        raise JobRejected("Frame interpolation must be 2X, 3X, 4X, or 5X.")
    mode = _choice(stabilize_raw.get("mode") or "Two Pass (Recommended)", STAB_MODES, "Stabilization mode")
    preset = _choice(stabilize_raw.get("preset") or "Best Stability", STAB_PRESETS, "Stabilization preset")
    border = _choice(stabilize_raw.get("border_color") or "Default", BORDER_COLORS, "Border color")
    crop_type = _choice(stabilize_raw.get("crop_type") or "Dynamic (Auto)", CROP_TYPES, "Crop type")
    try:
        crop_ratio = float(10 if stabilize_raw.get("crop_ratio") is None else stabilize_raw.get("crop_ratio"))
    except (TypeError, ValueError) as exc:
        raise JobRejected("Crop Ratio must be a number from 0 to 100.") from exc
    if not 0 <= crop_ratio <= 100:
        raise JobRejected("Crop Ratio must be a number from 0 to 100.")
    if float(crop_ratio).is_integer():
        crop_ratio = int(crop_ratio)
    trim = _trim(trim_raw)
    gpu = str(raw.get("gpu") or "").strip()
    return {
        "gpu": gpu,
        "deinterlace": deinterlace,
        "style": style,
        "quality": quality,
        "scale": scale,
        "super_resolution": {
            "enabled": _bool(super_raw.get("enabled"), True),
            "style": style,
            "model": None,
            "high_quality": high_quality,
            "fast": fast,
            "scale_mode": scale_mode,
            "scale": scale,
            "target_width": width,
            "target_height": height,
            "keep_original_color": _bool(super_raw.get("keep_original_color"), False),
        },
        "interpolate": {
            "enabled": _bool(interpolate_raw.get("enabled"), False),
            "factor": factor,
            "slow_motion": _bool(interpolate_raw.get("slow_motion"), False),
            "skip_scene_changes": _bool(interpolate_raw.get("skip_scene_changes"), True),
        },
        "stabilize": {
            "enabled": _bool(stabilize_raw.get("enabled"), False),
            "mode": mode,
            "preset": preset,
            "border_color": border,
            "crop_type": crop_type,
            "crop_ratio": crop_ratio,
            "analysis_path": None,
        },
        "export": {
            "video_codec": codec,
            "audio": audio,
            "format": container,
            "quality": quality,
            "gop": gop,
        },
        "trim": trim,
    }


def _trim(raw: dict) -> dict:
    start = raw.get("start")
    end = raw.get("end")
    if start in (None, ""):
        start_value = 0.0
    else:
        try:
            start_value = float(start)
        except (TypeError, ValueError) as exc:
            raise JobRejected("Trim start must be a number of seconds.") from exc
        if start_value < 0:
            raise JobRejected("Trim start must be zero or greater.")
    if end in (None, ""):
        end_value = None
    else:
        try:
            end_value = float(end)
        except (TypeError, ValueError) as exc:
            raise JobRejected("Trim end must be a number of seconds.") from exc
        if end_value <= start_value:
            raise JobRejected("Trim end must be after trim start.")
    return {"start": start_value, "end": end_value}


def _resolve_gpu(name: str) -> tuple[str, int | None]:
    text = name.strip()
    if text.lower() == "cpu":
        return "CPU", -1
    if not text:
        try:
            from xraienhance.ui import gpu_labels

            _labels, indexes, default = gpu_labels()
            return default, indexes.get(default)
        except Exception:
            return "CPU", -1
    try:
        from xraienhance.super_resolution import gpu_index_for_name

        index = gpu_index_for_name(text)
    except Exception:
        index = None
    if index is None:
        raise JobRejected(f"GPU {text!r} was not found. Leave it blank to use this PC's default, or type CPU.")
    return text, index


def build_worker_job(payload: dict | None, input_path: Path, output_path: Path) -> dict:
    """Build the JSON the existing worker already accepts."""
    settings = normalize_settings(payload)
    gpu, gpu_index = _resolve_gpu(settings["gpu"])
    from xraienhance.ui import encoder_for

    encoder = encoder_for(settings["export"]["video_codec"], gpu)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    job = {
        "input": str(input_path),
        "output": str(output_path),
        "tile": 768,
        "scale": settings["scale"],
        "encoder": encoder,
        "backend": "auto",
        "openvino_device": "CPU",
        "style": settings["style"],
        "quality": settings["quality"],
        "gpu": gpu,
        "gpu_index": gpu_index,
        "deinterlace": settings["deinterlace"],
        "super_resolution": settings["super_resolution"],
        "interpolate": settings["interpolate"],
        "stabilize": settings["stabilize"],
        "export": {**settings["export"], "folder": str(output_path.parent)},
        "trim": settings["trim"],
    }
    return job


def video_header_ok(header: bytes, suffix: str) -> bool:
    if len(header) < 12 or suffix not in VIDEO_SUFFIXES:
        return False
    if suffix in {".mp4", ".mov", ".m4v"}:
        return header[4:8] == b"ftyp"
    if suffix in {".mkv", ".webm"}:
        return header.startswith(b"\x1a\x45\xdf\xa3")
    return header[:4] == b"RIFF" and header[8:12] == b"AVI "


def default_runner(job: dict, progress: Callable[[dict], None], cancel: threading.Event) -> None:
    """Run ``python -m xraienhance --job`` and forward its stderr events."""
    command = [sys.executable, "-m", "xraienhance", "--job", str(job["_job_path"])]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    process = subprocess.Popen(
        command,
        cwd=str(project_root()),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        creationflags=flags,
    )
    last_error = {"message": ""}

    def read_stderr() -> None:
        assert process.stderr is not None
        for line in process.stderr:
            text = line.strip()
            if not text:
                continue
            try:
                event = json.loads(text)
            except json.JSONDecodeError:
                event = {"event": "stage", "message": text}
            if isinstance(event, dict) and event.get("event") == "error":
                last_error["message"] = str(event.get("message") or "Enhance failed.")
            progress(event if isinstance(event, dict) else {"event": "stage", "message": text})

    reader = threading.Thread(target=read_stderr, daemon=True)
    reader.start()
    while process.poll() is None:
        if cancel.is_set():
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
            reader.join(timeout=2)
            raise JobCanceled()
        cancel.wait(0.2)
    reader.join(timeout=5)
    if process.returncode != 0:
        raise RuntimeError(last_error["message"] or f"Enhance worker exited with status {process.returncode}.")


class JobService:
    def __init__(
        self,
        root: Path,
        runner: Runner | None = None,
        slot: EnhanceSlot | None = None,
        on_update: Callable[[dict], None] | None = None,
    ):
        self.root = root
        self.runner = runner or default_runner
        self.slot = slot or enhance_slot
        self.on_update = on_update
        self.lock = threading.RLock()
        self.jobs: dict[str, dict] = {}
        self._queue: list[str] = []
        self._wakeup = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        with self.lock:
            if self._thread and self._thread.is_alive():
                return
            self._thread = threading.Thread(target=self._loop, name="xrai-job-api", daemon=True)
            self._thread.start()

    def submit(self, video_name: str, video_path: Path, settings: dict | None) -> dict:
        suffix = Path(video_name or "").suffix.lower()
        if suffix not in VIDEO_SUFFIXES:
            raise JobRejected("Video must be mp4, mkv, mov, avi, m4v, or webm.")
        with video_path.open("rb") as handle:
            if not video_header_ok(handle.read(64), suffix):
                raise JobRejected("That file is not a readable video of the selected type.")
        job_id = uuid.uuid4().hex
        directory = self.root / job_id
        directory.mkdir(parents=True, exist_ok=True)
        source = directory / f"input{suffix}"
        try:
            shutil.move(str(video_path), source)
            output = directory / "output.mp4"
            prepared = build_worker_job(settings, source, output)
            output = directory / f"output.{prepared['export']['format']}"
            prepared["output"] = str(output)
            prepared["export"]["folder"] = str(directory)
            job_path = directory / "job.json"
            public = {key: value for key, value in prepared.items() if not str(key).startswith("_")}
            job_path.write_text(json.dumps(public, indent=2), encoding="utf-8")
            prepared["_job_path"] = str(job_path)
        except Exception:
            shutil.rmtree(directory, ignore_errors=True)
            raise
        record = {
            "status": "queued",
            "progress": 0.0,
            "error": None,
            "message": "",
            "filename": f"enhanced.{output.suffix.lstrip('.')}",
            "output": output,
            "cancel": threading.Event(),
            "job": prepared,
        }
        with self.lock:
            self.jobs[job_id] = record
            self._queue.append(job_id)
            self._wakeup.set()
        self._emit(job_id)
        return self.status(job_id) or {}

    def status(self, job_id: str) -> dict | None:
        with self.lock:
            record = self.jobs.get(job_id)
            if not record:
                return None
            filename = record["filename"] if record["status"] == "complete" else None
            return {
                "id": job_id,
                "status": record["status"],
                "progress": record["progress"],
                "error": record["error"],
                "filename": filename,
                "message": record["message"],
            }

    def output_path(self, job_id: str) -> Path | None:
        with self.lock:
            record = self.jobs.get(job_id)
            if not record or record["status"] != "complete":
                return None
            path = Path(record["output"])
            return path if path.is_file() else None

    def cancel(self, job_id: str) -> dict | None:
        queued = False
        with self.lock:
            record = self.jobs.get(job_id)
            if not record:
                return None
            if record["status"] in {"complete", "failed", "canceled"}:
                return self.status(job_id)
            record["cancel"].set()
            queued = record["status"] == "queued"
            if queued:
                record["status"] = "canceled"
                record["message"] = "Canceled before the worker started."
        if queued:
            self._emit(job_id)
        return self.status(job_id)

    def cancel_all(self) -> None:
        with self.lock:
            job_ids = list(self.jobs)
        for job_id in job_ids:
            self.cancel(job_id)

    def wait_idle(self, timeout: float = 8) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            with self.lock:
                busy = any(record["status"] == "running" for record in self.jobs.values())
            if not busy:
                return True
            time.sleep(0.05)
        return False

    def _emit(self, job_id: str) -> None:
        callback = self.on_update
        if callback is None:
            return
        payload = self.status(job_id)
        if payload is None:
            return
        try:
            callback(payload)
        except Exception:
            return

    def _loop(self) -> None:
        while True:
            self._wakeup.wait()
            with self.lock:
                job_id = self._queue.pop(0) if self._queue else None
                if not self._queue:
                    self._wakeup.clear()
            if job_id:
                try:
                    self._execute(job_id)
                except Exception as exc:
                    self._finish(job_id, "failed", str(exc) or "Enhance failed.")

    def _execute(self, job_id: str) -> None:
        with self.lock:
            record = self.jobs.get(job_id)
            if not record or record["status"] == "canceled":
                return
            cancel = record["cancel"]
            job = record["job"]
        owner = f"api:{job_id}"
        if not self.slot.wait_acquire(owner, cancel):
            self._finish(job_id, "canceled", "Canceled.")
            return
        try:
            self._run_acquired(job_id, job, cancel)
        finally:
            self.slot.release(owner)

    def _run_acquired(self, job_id: str, job: dict, cancel: threading.Event) -> None:
        with self.lock:
            record = self.jobs.get(job_id)
            if not record or record["status"] == "canceled" or cancel.is_set():
                return
            record["status"] = "running"
        self._emit(job_id)

        def progress(event: dict) -> None:
            with self.lock:
                current = self.jobs.get(job_id)
                if not current or not isinstance(event, dict):
                    return
                message = event.get("message")
                if message:
                    current["message"] = str(message)
                if event.get("event") == "frame" and isinstance(event.get("index"), int):
                    index = int(event["index"])
                    current["progress"] = min(0.95, (index + 1) / (index + 2))
                elif event.get("event") == "done":
                    current["progress"] = 1.0

        try:
            self.runner(job, progress, cancel)
        except JobCanceled:
            self._finish(job_id, "canceled", "Canceled.")
            return
        except Exception as exc:
            self._finish(job_id, "failed", str(exc) or "Enhance failed.")
            return
        output = Path(job["output"])
        if not output.is_file() or output.stat().st_size <= 0:
            self._finish(job_id, "failed", "Enhance finished without an output file.")
            return
        self._finish(job_id, "complete", None, progress_value=1.0)

    def _finish(self, job_id: str, status: str, error: str | None, progress_value: float | None = None) -> None:
        changed = False
        with self.lock:
            record = self.jobs.get(job_id)
            if not record or record["status"] in {"complete", "canceled"} and status != "complete":
                return
            record["status"] = status
            record["error"] = error
            if progress_value is not None:
                record["progress"] = progress_value
            changed = True
        if changed:
            self._emit(job_id)


def _token_ok(header: str) -> bool:
    expected = os.environ.get("XRAIENHANCE_API_TOKEN", "")
    if not expected:
        return True
    prefix = "Bearer "
    if not header.startswith(prefix):
        return False
    supplied = header[len(prefix):].strip()
    if len(supplied) != len(expected):
        return False
    return secrets.compare_digest(supplied, expected)


def _disposition(value: str, name: str) -> str:
    match = re.search(rf'{name}="([^"]*)"', value) or re.search(rf"{name}=([^;]+)", value)
    return match.group(1).strip() if match else ""


def extract_upload(body_path: Path, content_type: str, dest_dir: Path) -> tuple[str, Path, dict | None]:
    """Copy the video part to disk and return its name, path, and settings."""
    match = re.search(r'boundary="?([^";]+)"?', content_type, re.IGNORECASE)
    if not match:
        raise JobRejected("Expected multipart form data.")
    marker = b"--" + match.group(1).encode("utf-8", "strict")
    size = body_path.stat().st_size
    if size <= len(marker):
        raise JobRejected("Expected multipart form data.")
    with body_path.open("rb") as handle:
        mapped = mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ)
        try:
            positions = []
            start = 0
            while True:
                found = mapped.find(marker, start)
                if found < 0:
                    break
                positions.append(found)
                start = found + len(marker)
            parts = []
            for index, found in enumerate(positions[:-1]):
                part_start = found + len(marker)
                if mapped[part_start:part_start + 2] == b"--":
                    continue
                if mapped[part_start:part_start + 2] == b"\r\n":
                    part_start += 2
                header_end = mapped.find(b"\r\n\r\n", part_start, positions[index + 1])
                if header_end < 0:
                    continue
                header_blob = bytes(mapped[part_start:header_end]).decode("utf-8", "replace")
                data_start = header_end + 4
                data_end = positions[index + 1]
                if data_end >= 2 and mapped[data_end - 2:data_end] == b"\r\n":
                    data_end -= 2
                headers = {}
                for line in header_blob.split("\r\n"):
                    if ":" in line:
                        key, value = line.split(":", 1)
                        headers[key.strip().lower()] = value.strip()
                disposition = headers.get("content-disposition", "")
                parts.append((_disposition(disposition, "name"), _disposition(disposition, "filename"), data_start, data_end))
            video = next((part for part in parts if part[0] == "video" and part[1] and part[3] > part[2]), None)
            if not video:
                raise JobRejected("Choose a source video.")
            filename = Path(video[1]).name
            target = dest_dir / f"video{Path(filename).suffix.lower()}"
            with target.open("wb") as output:
                cursor = video[2]
                while cursor < video[3]:
                    output.write(mapped[cursor:min(video[3], cursor + 1024 * 1024)])
                    cursor = min(video[3], cursor + 1024 * 1024)
            settings = None
            settings_part = next((part for part in parts if part[0] == "settings" and part[3] > part[2]), None)
            if settings_part:
                raw = bytes(mapped[settings_part[2]:settings_part[3]]).strip()
                if raw:
                    parsed = json.loads(raw.decode("utf-8"))
                    if not isinstance(parsed, dict):
                        raise JobRejected("settings must be a JSON object.")
                    settings = parsed
            return filename, target, settings
        finally:
            mapped.close()


class EnhanceHTTPServer(ThreadingHTTPServer):
    def __init__(self, address: tuple[str, int], service: JobService, max_bytes: int):
        self.service = service
        self.max_bytes = max_bytes
        super().__init__(address, EnhanceHandler)


class EnhanceHandler(BaseHTTPRequestHandler):
    server: EnhanceHTTPServer
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args) -> None:
        return

    def do_GET(self) -> None:
        if not _token_ok(self.headers.get("Authorization", "")):
            self._json(401, {"error": "Unauthorized."})
            return
        path = urlsplit(self.path).path.rstrip("/") or "/"
        if path == "/health":
            self._json(200, {"ok": True, "service": "xraienhance"})
            return
        output = re.fullmatch(r"/v1/jobs/([0-9a-f]{32})/output", path)
        if output:
            file_path = self.server.service.output_path(output.group(1))
            if not file_path:
                self._json(404, {"error": "Output is not ready."})
                return
            self._file(file_path)
            return
        status = re.fullmatch(r"/v1/jobs/([0-9a-f]{32})", path)
        if status:
            payload = self.server.service.status(status.group(1))
            self._json(200 if payload else 404, payload or {"error": "Job not found."})
            return
        self._json(404, {"error": "Not found."})

    def do_POST(self) -> None:
        if not _token_ok(self.headers.get("Authorization", "")):
            self._json(401, {"error": "Unauthorized."})
            return
        path = urlsplit(self.path).path.rstrip("/") or "/"
        cancel = re.fullmatch(r"/v1/jobs/([0-9a-f]{32})/cancel", path)
        if cancel:
            payload = self.server.service.cancel(cancel.group(1))
            self._json(200 if payload else 404, payload or {"error": "Job not found."})
            return
        if path != "/v1/jobs":
            self._json(404, {"error": "Not found."})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._json(400, {"error": "Content-Length is invalid."})
            return
        if length <= 0:
            self._json(411, {"error": "Content-Length is required."})
            return
        if length > self.server.max_bytes:
            self._json(413, {"error": "Upload exceeds the size limit."})
            return
        incoming = self.server.service.root / f"incoming-{uuid.uuid4().hex}"
        incoming.mkdir(parents=True, exist_ok=True)
        body_path = incoming / "body.bin"
        try:
            remaining = length
            with body_path.open("wb") as handle:
                while remaining:
                    chunk = self.rfile.read(min(1024 * 1024, remaining))
                    if not chunk:
                        break
                    handle.write(chunk)
                    remaining -= len(chunk)
            if remaining:
                raise JobRejected("Upload ended before the declared size.")
            video_name, video_path, settings = extract_upload(body_path, self.headers.get("Content-Type", ""), incoming)
            payload = self.server.service.submit(video_name, video_path, settings)
        except JobRejected as exc:
            shutil.rmtree(incoming, ignore_errors=True)
            self._json(400, {"error": str(exc)})
            return
        except json.JSONDecodeError:
            shutil.rmtree(incoming, ignore_errors=True)
            self._json(400, {"error": "settings must be a JSON object."})
            return
        except Exception as exc:
            shutil.rmtree(incoming, ignore_errors=True)
            self._json(500, {"error": str(exc) or "Could not accept the job."})
            return
        shutil.rmtree(incoming, ignore_errors=True)
        self._json(202, payload)

    def _json(self, status: int, payload: dict) -> None:
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _file(self, path: Path) -> None:
        media = {".mp4": "video/mp4", ".mov": "video/quicktime", ".mkv": "video/x-matroska", ".webm": "video/webm"}.get(path.suffix.lower(), "application/octet-stream")
        self.send_response(200)
        self.send_header("Content-Type", media)
        self.send_header("Content-Length", str(path.stat().st_size))
        self.send_header("Content-Disposition", f'attachment; filename="enhanced{path.suffix.lower()}"')
        self.end_headers()
        with path.open("rb") as handle:
            while chunk := handle.read(1024 * 1024):
                self.wfile.write(chunk)


def max_upload_bytes() -> int:
    try:
        megabytes = int(os.environ.get("XRAIENHANCE_MAX_UPLOAD_MB", "2048"))
    except ValueError:
        megabytes = 2048
    return max(1, megabytes) * 1024 * 1024


def serve(host: str = HOST, port: int = PORT, service: JobService | None = None) -> EnhanceHTTPServer:
    service = service or JobService(jobs_root())
    service.start()
    server = EnhanceHTTPServer((host, port), service, max_upload_bytes())
    return server


def listen(host: str, port: int, service: JobService | None = None) -> EnhanceHTTPServer:
    """Bind the job API and serve it on a background thread."""
    server = serve(host, port, service)
    threading.Thread(target=server.serve_forever, name="xrai-job-http", daemon=True).start()
    return server


def app_bind() -> tuple[str, int]:
    """Address the desktop app listens on while its window is open."""
    host = os.environ.get("XRAIENHANCE_API_HOST", "0.0.0.0").strip() or "0.0.0.0"
    try:
        port = int(os.environ.get("XRAIENHANCE_API_PORT", str(PORT)))
    except ValueError:
        port = PORT
    return host, port


def start_app_listener(
    on_update: Callable[[dict], None] | None = None,
    host: str | None = None,
    port: int | None = None,
    service: JobService | None = None,
) -> EnhanceHTTPServer:
    """Start the listener the XRAI Enhance window keeps open."""
    bound_host, bound_port = app_bind()
    if host is not None:
        bound_host = host
    if port is not None:
        bound_port = port
    if service is None:
        service = JobService(jobs_root(), on_update=on_update)
    elif on_update is not None:
        service.on_update = on_update
    return listen(bound_host, bound_port, service)


def stop_app_listener(server: EnhanceHTTPServer, timeout: float = 12) -> None:
    """Cancel website jobs, wait until the enhance stops, and close the port."""
    server.service.cancel_all()
    server.service.wait_idle(timeout)
    server.shutdown()
    server.server_close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="xraienhance.job_api")
    parser.add_argument("--host", default=os.environ.get("XRAIENHANCE_API_HOST", HOST))
    parser.add_argument("--port", type=int, default=int(os.environ.get("XRAIENHANCE_API_PORT", str(PORT))))
    args = parser.parse_args(argv)
    server = serve(args.host, args.port)
    print(f"XRAI Enhance job API on http://{args.host}:{server.server_address[1]}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        return 0
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
