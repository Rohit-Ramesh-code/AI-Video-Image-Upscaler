"""The job API sits beside the desktop app and the worker CLI."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from xraienhance.job_api import (
    EnhanceHTTPServer,
    EnhanceSlot,
    JobCanceled,
    JobRejected,
    JobService,
    build_worker_job,
    normalize_settings,
    start_app_listener,
    stop_app_listener,
)


def mp4_bytes() -> bytes:
    brand = b"ftyp" + b"isom" + b"\x00\x00\x00\x00" + b"isom"
    return (4 + len(brand)).to_bytes(4, "big") + brand


def multipart(fields: dict[str, str], files: list[tuple[str, str, bytes]]) -> tuple[str, bytes]:
    boundary = "----xrai-test-boundary"
    body = bytearray()
    for name, value in fields.items():
        body.extend(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
    for name, filename, data in files:
        body.extend(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'
            f"Content-Type: application/octet-stream\r\n\r\n".encode()
        )
        body.extend(data)
        body.extend(b"\r\n")
    body.extend(f"--{boundary}--\r\n".encode())
    return boundary, bytes(body)


def start_server(root: Path, runner) -> EnhanceHTTPServer:
    root.mkdir(parents=True, exist_ok=True)
    service = JobService(root, runner)
    service.start()
    server = EnhanceHTTPServer(("127.0.0.1", 0), service, 8 * 1024 * 1024)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def request(server: EnhanceHTTPServer, method: str, path: str, body: bytes | None = None, content_type: str | None = None, token: str | None = None):
    headers = {}
    if content_type:
        headers["Content-Type"] = content_type
    if token:
        headers["Authorization"] = f"Bearer {token}"
    url = f"http://127.0.0.1:{server.server_address[1]}{path}"
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as response:
            return response.status, response.read(), response.headers.get_content_type()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), exc.headers.get_content_type()


def wait_status(server: EnhanceHTTPServer, job_id: str, expected: str) -> dict:
    deadline = time.time() + 5
    last = {}
    while time.time() < deadline:
        status, body, _media = request(server, "GET", f"/v1/jobs/{job_id}")
        if status != 200:
            raise AssertionError((status, body))
        last = json.loads(body)
        if last["status"] == expected:
            return last
        time.sleep(0.05)
    raise AssertionError(last)


class JobApiTests(unittest.TestCase):
    def test_settings_match_the_desktop_defaults_and_ignore_client_paths(self):
        settings = normalize_settings({"input": r"C:\secret\private.mp4", "output": r"C:\secret\out.mp4", "model": r"C:\secret\model.onnx"})
        self.assertEqual(settings["style"], "detail")
        self.assertEqual(settings["scale"], 2)
        self.assertEqual(settings["deinterlace"], "auto")
        self.assertTrue(settings["super_resolution"]["enabled"])
        self.assertTrue(settings["super_resolution"]["high_quality"])
        self.assertFalse(settings["super_resolution"]["fast"])
        self.assertEqual(settings["super_resolution"]["scale_mode"], "resolution")
        self.assertEqual((settings["super_resolution"]["target_width"], settings["super_resolution"]["target_height"]), (1920, 1080))
        self.assertEqual(settings["interpolate"], {"enabled": False, "factor": 2, "slow_motion": False, "skip_scene_changes": True})
        self.assertFalse(settings["stabilize"]["enabled"])
        self.assertEqual(settings["stabilize"]["mode"], "Two Pass (Recommended)")
        self.assertEqual(settings["stabilize"]["preset"], "Best Stability")
        self.assertEqual(settings["stabilize"]["border_color"], "Default")
        self.assertEqual(settings["stabilize"]["crop_type"], "Dynamic (Auto)")
        self.assertEqual(settings["stabilize"]["crop_ratio"], 10)
        self.assertEqual(settings["export"], {"video_codec": "H264", "audio": "passthrough", "format": "mp4", "quality": "high", "gop": 30})
        self.assertNotIn("secret", json.dumps(settings))
        job = build_worker_job(
            {"gpu": "CPU", "style": "anime", "scale": 4, "export": {"format": "mkv", "video_codec": "HEVC", "quality": "fast"}},
            Path("in.mp4"),
            Path("out.mkv"),
        )
        self.assertEqual(job["input"], str(Path("in.mp4")))
        self.assertEqual(job["encoder"], "libx265")
        self.assertEqual(job["style"], "anime")
        self.assertEqual(job["backend"], "auto")
        self.assertEqual(job["gpu"], "CPU")
        self.assertEqual(job["gpu_index"], -1)

    def test_invalid_settings_are_rejected(self):
        for payload in (
            {"style": "zyxt"},
            {"scale": 1},
            {"super_resolution": {"target_width": 100, "target_height": 100}},
            {"interpolate": {"factor": 9}},
            {"stabilize": {"crop_ratio": 101}},
            {"export": {"gop": 0}},
            {"trim": {"start": 4, "end": 2}},
        ):
            with self.assertRaises(JobRejected, msg=str(payload)):
                normalize_settings(payload)

    def test_cli_entry_is_still_the_worker(self):
        text = Path("xraienhance/__main__.py").read_text(encoding="utf-8")
        self.assertIn("from xraienhance.worker import main", text)
        self.assertNotIn("job_api", text)

    def test_job_round_trip_with_a_stub_worker(self):
        def runner(job, progress, _cancel):
            progress({"event": "frame", "index": 0})
            Path(job["output"]).write_bytes(b"enhanced-bytes")

        with tempfile.TemporaryDirectory() as directory:
            server = start_server(Path(directory) / "jobs", runner)
            try:
                boundary, body = multipart({"settings": json.dumps({"gpu": "CPU", "style": "copy", "scale": 2})}, [("video", "clip.mp4", mp4_bytes())])
                status, payload, _media = request(server, "POST", "/v1/jobs", body, f"multipart/form-data; boundary={boundary}")
                self.assertEqual(status, 202)
                job_id = json.loads(payload)["id"]
                done = wait_status(server, job_id, "complete")
                self.assertEqual(done["filename"], "enhanced.mp4")
                self.assertIsNone(done["error"])
                code, output, media = request(server, "GET", f"/v1/jobs/{job_id}/output")
                self.assertEqual(code, 200)
                self.assertEqual(output, b"enhanced-bytes")
                self.assertEqual(media, "video/mp4")
                saved = json.loads((Path(directory) / "jobs" / job_id / "job.json").read_text(encoding="utf-8"))
                self.assertTrue(saved["input"].endswith("input.mp4"))
                self.assertNotIn("xrai-job.json", saved["input"])
            finally:
                server.shutdown()

    def test_failed_worker_is_reported_and_a_bad_upload_is_refused(self):
        def runner(_job, _progress, _cancel):
            raise RuntimeError("model is not installed")

        with tempfile.TemporaryDirectory() as directory:
            server = start_server(Path(directory) / "jobs", runner)
            try:
                boundary, body = multipart({}, [("video", "clip.mp4", mp4_bytes())])
                status, payload, _media = request(server, "POST", "/v1/jobs", body, f"multipart/form-data; boundary={boundary}")
                self.assertEqual(status, 202)
                failed = wait_status(server, json.loads(payload)["id"], "failed")
                self.assertEqual(failed["error"], "model is not installed")
                boundary, body = multipart({"settings": json.dumps({"style": "zyxt"})}, [("video", "clip.mp4", mp4_bytes())])
                status, payload, _media = request(server, "POST", "/v1/jobs", body, f"multipart/form-data; boundary={boundary}")
                self.assertEqual(status, 400)
                self.assertIn(b"AI model", payload)
                boundary, body = multipart({}, [("video", "notes.mp4", b"this is not a video")])
                status, _payload, _media = request(server, "POST", "/v1/jobs", body, f"multipart/form-data; boundary={boundary}")
                self.assertEqual(status, 400)
            finally:
                server.shutdown()

    def test_cancel_stops_a_running_job(self):
        def runner(_job, progress, cancel):
            progress({"event": "stage", "message": "working"})
            if cancel.wait(5):
                raise JobCanceled()
            raise RuntimeError("cancel was ignored")

        with tempfile.TemporaryDirectory() as directory:
            server = start_server(Path(directory) / "jobs", runner)
            try:
                boundary, body = multipart({}, [("video", "clip.mp4", mp4_bytes())])
                status, payload, _media = request(server, "POST", "/v1/jobs", body, f"multipart/form-data; boundary={boundary}")
                self.assertEqual(status, 202)
                job_id = json.loads(payload)["id"]
                wait_status(server, job_id, "running")
                code, _body, _media = request(server, "POST", f"/v1/jobs/{job_id}/cancel")
                self.assertEqual(code, 200)
                self.assertEqual(wait_status(server, job_id, "canceled")["status"], "canceled")
            finally:
                server.shutdown()

    def test_token_protects_health_and_jobs(self):
        os.environ["XRAIENHANCE_API_TOKEN"] = "desk-token"
        with tempfile.TemporaryDirectory() as directory:
            server = start_server(Path(directory) / "jobs", lambda *_args: None)
            try:
                self.assertEqual(request(server, "GET", "/health")[0], 401)
                code, body, _media = request(server, "GET", "/health", token="desk-token")
                self.assertEqual(code, 200)
                self.assertTrue(json.loads(body)["ok"])
            finally:
                server.shutdown()
                os.environ.pop("XRAIENHANCE_API_TOKEN", None)

    def test_website_job_waits_until_the_desktop_enhance_releases_the_slot(self):
        started = threading.Event()

        def runner(job, _progress, _cancel):
            started.set()
            Path(job["output"]).write_bytes(b"ok")

        slot = EnhanceSlot()
        self.assertTrue(slot.try_acquire("ui"))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "clip.mp4"
            video.write_bytes(mp4_bytes())
            service = JobService(root / "jobs", runner, slot=slot)
            service.start()
            job_id = service.submit("clip.mp4", video, {"style": "copy", "scale": 2})["id"]
            time.sleep(0.3)
            self.assertEqual(service.status(job_id)["status"], "queued")
            self.assertFalse(started.is_set())
            slot.release("ui")
            self.assertEqual(wait_service(service, job_id, "complete")["status"], "complete")
            self.assertTrue(started.is_set())

    def test_cancel_while_waiting_for_the_desktop_does_not_start_the_worker(self):
        started = threading.Event()

        def runner(*_args):
            started.set()

        slot = EnhanceSlot()
        self.assertTrue(slot.try_acquire("ui"))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "clip.mp4"
            video.write_bytes(mp4_bytes())
            service = JobService(root / "jobs", runner, slot=slot)
            service.start()
            job_id = service.submit("clip.mp4", video, None)["id"]
            time.sleep(0.3)
            self.assertEqual(service.cancel(job_id)["status"], "canceled")
            time.sleep(0.3)
            self.assertFalse(started.is_set())
            self.assertTrue(service.wait_idle(2))
        slot.release("ui")

    def test_app_listener_serves_health_and_close_cancels_the_running_job(self):
        os.environ["XRAIENHANCE_SMOKE"] = "1"
        from xraienhance.ui import App

        def runner(_job, progress, cancel):
            progress({"event": "stage", "message": "working"})
            if cancel.wait(5):
                raise JobCanceled()
            raise RuntimeError("cancel was ignored")

        app = None
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "clip.mp4"
            video.write_bytes(mp4_bytes())
            service = JobService(root / "jobs", runner, slot=EnhanceSlot())
            server = start_app_listener(host="127.0.0.1", port=0, service=service)
            try:
                self.assertEqual(request(server, "GET", "/health")[0], 200)
                app = App()
                self.assertIsNone(app._api_server)
                app._api_server = server
                job_id = service.submit("clip.mp4", video, None)["id"]
                wait_service(service, job_id, "running")
                app.destroy()
                app = None
                self.assertEqual(service.status(job_id)["status"], "canceled")
                with self.assertRaises(OSError):
                    request(server, "GET", "/health")
            finally:
                if app is not None:
                    app.destroy()


def wait_service(service: JobService, job_id: str, expected: str) -> dict:
    deadline = time.time() + 5
    last = {}
    while time.time() < deadline:
        last = service.status(job_id) or {}
        if last.get("status") == expected:
            return last
        time.sleep(0.05)
    raise AssertionError(last)


if __name__ == "__main__":
    unittest.main()
