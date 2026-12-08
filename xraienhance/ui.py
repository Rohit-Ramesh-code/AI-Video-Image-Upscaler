"""Desktop shell for XRAI Enhance.

The layout follows the video-AI settings column: GPU and deinterlace, super
resolution, frame interpolation, stabilization, Apply to All, and Export
Settings. Widgets, icons, and colors are this project's. No commercial
icons or resources are used.

The stage previews the loaded clip and a per-clip in/out range. RUN writes
xrai-job.json and starts the worker. Stage order is deinterlace, stabilize,
interpolate, super-resolution, export. A partial range is trimmed before that.
While the window is open it also listens for website enhance jobs. A local
RUN and a website job share one enhance, and closing the window stops both.
"""

from __future__ import annotations

import importlib
import json
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog

from xraienhance.catalog import load_catalog
from xraienhance.contracts import output_size, resolution_caption
from xraienhance.job_api import app_bind, enhance_slot, start_app_listener, stop_app_listener
from xraienhance.ffmpeg_io import probe
from xraienhance.player_logic import (
    VIDEO_EXTENSIONS,
    VIDEO_FILETYPES,
    clamp_range,
    format_fps,
    format_hms,
    parse_drop_payload,
    preview_size,
)
from xraienhance.preview_decode import PreviewSession
from xraienhance.win_drop import register_file_drop

BG = "#1b1b1c"
RAIL = "#1e1e1f"
PANEL = "#242426"
STAGE = "#2a2a2a"
FIELD = "#2c2c2e"
BUTTON = "#3d506e"
BUTTON_ON = "#0d73e7"
TEXT = "#ffffff"
MUTED = "#b3b3b3"
DIM = "#6d737c"
GOLD = "#fece5b"
LINE = "#343438"

RESOLUTIONS = (
    ("480P (720 X 480)", 720, 480),
    ("720P (1280 X 720)", 1280, 720),
    ("1080P (1920 X 1080)", 1920, 1080),
    ("2K (2560 X 1440)", 2560, 1440),
    ("4K (3840 X 2160)", 3840, 2160),
)
DEINTERLACE_VALUES = {"Auto": "auto", "Off": "off", "Force": "force"}
QUALITY_FROM_LABEL = {"Fast": "fast", "Medium": "medium", "High": "high", "Lossless": "lossless"}
MODEL_LABELS = {
    "detail": "Gen Detail v3",
    "smooth": "Real Smooth v3",
    "anime": "Anime",
    "general": "General fast",
    "copy": "No AI",
}
MODEL_HELP = {
    "detail": "Generate more details, more clarity, and more sharpness. Deblur + Denoise. Better skin & hair. GAN model.",
    "smooth": "Denoise-first model, the stand-in for Real Smooth. High Quality uses WDN x4v3 or SCUNet PSNR. This is not a diffusion model.",
    "anime": "Anime video model. 2x and 3x resize the 4x network.",
    "general": "Lighter general 4x network. Fast Mode selects this at 4x for Detail and Smooth.",
    "copy": "No AI model. The picture is only resized.",
}
STYLE_SCALES = {
    "detail": {1, 2, 4},
    "smooth": {1, 4},
    "anime": {4},
    "copy": {2, 3, 4},
}
VIDEO_CODECS = ("H264", "HEVC", "AV1")
AUDIO_CODECS = ("Passthrough", "AAC")
FORMATS = ("MP4", "MKV", "MOV")
QUALITY_LEVELS = ("Fast", "Medium", "High", "Lossless")
STAB_MODES = ("One Pass", "Two Pass (Recommended)")
STAB_PRESETS = ("Best Stability", "Fastest", "Balanced", "Minimum Crop")
BORDER_COLORS = ("Default", "Replicate", "Reflect")
CROP_TYPES = ("Fixed (Auto)", "Dynamic (Auto)", "Customize")


def default_output_dir() -> Path:
    videos = Path.home() / "Videos"
    root = videos if videos.is_dir() else Path.home()
    return root / "XRAI Enhance"


def detected_gpus() -> list[dict]:
    """DXGI adapters plus CPU. Software adapters are left out of the menu.

    If the DXGI listing fails, names come from WMI so the window still opens.
    """
    try:
        from xraienhance.super_resolution import list_gpus as detect_gpus

        devices = detect_gpus()
    except Exception:
        devices = _cim_gpu_rows()
    return [device for device in devices if device.get("kind") != "software"]


def _cim_gpu_rows() -> list[dict]:
    command = [
        "powershell",
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        "Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name",
    ]
    names: list[str] = []
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        result = subprocess.run(command, capture_output=True, text=True, timeout=5, check=False, creationflags=flags)
        names = [line.strip() for line in result.stdout.splitlines() if line.strip() and line.strip().lower() != "name"]
    except (OSError, subprocess.TimeoutExpired):
        names = []
    rows = [
        {"index": index, "name": name, "kind": "software" if "basic render" in name.lower() else "gpu", "default": False}
        for index, name in enumerate(names)
    ]
    hardware = [row for row in rows if row["kind"] == "gpu"]
    if not hardware:
        return [{"index": -1, "name": "CPU", "kind": "cpu", "default": True}]
    preferred = hardware[0]
    for row in hardware:
        lower = str(row["name"]).lower()
        if any(token in lower for token in ("nvidia", "geforce", "radeon", "rtx", "gtx")):
            preferred = row
            break
    preferred["default"] = True
    rows.append({"index": -1, "name": "CPU", "kind": "cpu", "default": False})
    return rows


def gpu_labels(devices: list[dict] | None = None) -> tuple[list[str], dict[str, int], str]:
    """Menu labels, label-to-DXGI-index, and the default label."""
    rows = devices if devices is not None else detected_gpus()
    labels: list[str] = []
    by_label: dict[str, int] = {}
    default = "CPU"
    for device in rows:
        label = str(device["name"])
        if label in by_label:
            label = f"{device['name']} #{device['index']}"
        by_label[label] = int(device["index"])
        labels.append(label)
        if device.get("default"):
            default = label
    if not labels:
        return ["CPU"], {"CPU": -1}, "CPU"
    if default not in by_label:
        default = labels[0]
    return labels, by_label, default


def list_gpus() -> list[str]:
    labels, _indexes, _default = gpu_labels()
    return labels


def prefer_gpu(names: list[str]) -> str:
    _labels, _indexes, default = gpu_labels()
    if default in names:
        return default
    return names[0] if names else default


def encoder_for(codec: str, gpu: str) -> str:
    """Pick an FFmpeg encoder from the export codec and the selected GPU name."""
    text = gpu.lower()
    if any(token in text for token in ("nvidia", "geforce", "quadro", "rtx", "gtx")):
        hardware = "nvenc"
    elif any(token in text for token in ("intel", "arc", "uhd graphics", "iris")):
        hardware = "qsv"
    elif any(token in text for token in ("amd", "radeon")):
        hardware = "amf"
    else:
        hardware = "software"
    table = {
        "H264": {"nvenc": "h264_nvenc", "qsv": "h264_qsv", "amf": "h264_amf", "software": "libx264"},
        "HEVC": {"nvenc": "hevc_nvenc", "qsv": "hevc_qsv", "amf": "hevc_amf", "software": "libx265"},
        "AV1": {"nvenc": "libsvtav1", "qsv": "libsvtav1", "amf": "libsvtav1", "software": "libsvtav1"},
    }
    return table.get(codec, table["H264"])[hardware]


def model_choices() -> list[tuple[str, str]]:
    """Runnable catalog styles, with this project's display names."""
    order = ["detail", "smooth", "anime", "general", "copy"]
    try:
        catalog = load_catalog()
    except (OSError, json.JSONDecodeError, KeyError):
        return [(style, MODEL_LABELS[style]) for style in order]
    runnable = {
        entry.get("style")
        for entry in catalog.get("onnx", [])
        if entry.get("runnable") and entry.get("style") and entry.get("style") != "interpolate"
    }
    runnable.add("copy")
    for entry in catalog.get("onnx", []):
        file_name = str(entry.get("file") or "")
        if entry.get("runnable") and "realesr-general-x4v3" in file_name:
            runnable.add("general")
    return [(style, MODEL_LABELS.get(style, str(style))) for style in order if style in runnable]


def scales_for_styles() -> dict[str, set[int]]:
    found = {style: set() for style, _label in model_choices()}
    found["copy"] = {2, 3, 4}
    try:
        catalog = load_catalog()
    except (OSError, json.JSONDecodeError, KeyError):
        for style, scales in STYLE_SCALES.items():
            found.setdefault(style, set()).update(scales)
        for style, scales in list(found.items()):
            if style != "copy":
                scales.update({2, 3, 4})
        return found
    for entry in catalog.get("onnx", []):
        style = entry.get("style")
        if style in found and entry.get("runnable"):
            found[style].add(int(entry["scale"]))
    found["copy"] = {2, 3, 4}
    for style, scales in list(found.items()):
        if style != "copy":
            scales.update({2, 3, 4})
    return found


def _load_stage(name: str):
    sys.modules.pop(name, None)
    try:
        return importlib.import_module(name)
    except Exception as exc:
        return exc


def _analysis_file(result) -> str | None:
    if isinstance(result, (str, Path)):
        return str(result)
    if isinstance(result, dict):
        for key in ("path", "analysis_path", "output"):
            value = result.get(key)
            if value:
                return str(value)
    path = getattr(result, "path", None)
    if path:
        return str(path)
    return None


class BlueCheck(tk.Canvas):
    def __init__(self, parent, variable: tk.BooleanVar, command=None, size: int = 16, bg: str = RAIL):
        super().__init__(parent, width=size, height=size, bg=bg, highlightthickness=0, bd=0)
        self.variable = variable
        self.command = command
        self.size = size
        self.bind("<Button-1>", self._toggle)
        self.variable.trace_add("write", lambda *_args: self.redraw())
        self.redraw()

    def _toggle(self, _event=None):
        self.variable.set(not bool(self.variable.get()))
        if self.command:
            self.command()

    def redraw(self) -> None:
        try:
            if not int(self.winfo_exists()):
                return
        except tk.TclError:
            return
        self.delete("all")
        size = self.size
        if self.variable.get():
            self.create_rectangle(1, 1, size - 1, size - 1, fill=BUTTON_ON, outline=BUTTON_ON)
            self.create_line(
                3, size * 0.55, size * 0.42, size * 0.78, size - 3, 3, fill="white", width=2, capstyle="round", joinstyle="round"
            )
        else:
            self.create_rectangle(1, 1, size - 1, size - 1, outline="#8d939c", fill="#1b1b1c")


class BlueRadio(tk.Canvas):
    def __init__(self, parent, variable: tk.StringVar, value: str, command=None, size: int = 16):
        super().__init__(parent, width=size, height=size, bg=RAIL, highlightthickness=0, bd=0)
        self.variable = variable
        self.value = value
        self.command = command
        self.size = size
        self.bind("<Button-1>", self._choose)
        self.variable.trace_add("write", lambda *_args: self.redraw())
        self.redraw()

    def _choose(self, _event=None):
        self.variable.set(self.value)
        if self.command:
            self.command()

    def redraw(self) -> None:
        try:
            if not int(self.winfo_exists()):
                return
        except tk.TclError:
            return
        self.delete("all")
        size = self.size
        self.create_oval(1, 1, size - 1, size - 1, outline="#8d939c", width=1)
        if self.variable.get() == self.value:
            self.create_oval(4, 4, size - 4, size - 4, fill=BUTTON_ON, outline=BUTTON_ON)


class Segmented(tk.Frame):
    def __init__(self, parent, variable, items, command=None):
        super().__init__(parent, bg="#3a3a3c", padx=1, pady=1)
        self.variable = variable
        self.command = command
        self.buttons: dict = {}
        for value, text in items:
            button = tk.Button(
                self,
                text=text,
                command=lambda item=value: self.choose(item),
                relief="flat",
                bd=0,
                padx=12,
                pady=3,
                font=("Tahoma", 9),
                bg=FIELD,
                fg=TEXT,
                activebackground=BUTTON_ON,
                activeforeground=TEXT,
                highlightthickness=0,
            )
            button.pack(side="left", padx=1)
            self.buttons[value] = button
        self.refresh()

    def choose(self, value) -> None:
        self.variable.set(value)
        if self.command:
            self.command()
        else:
            self.refresh()

    def refresh(self, allowed: set | None = None) -> None:
        current = self.variable.get()
        for value, button in self.buttons.items():
            selected = value == current
            ok = allowed is None or value in allowed
            if selected and ok:
                button.configure(bg=BUTTON_ON, fg=TEXT)
            elif selected:
                button.configure(bg=BUTTON, fg=DIM)
            elif not ok:
                button.configure(bg="#2a2a2a", fg=DIM)
            else:
                button.configure(bg=FIELD, fg=TEXT)


class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        if os.environ.get("XRAIENHANCE_SMOKE") == "1":
            self.withdraw()
        self.title("XRAI Enhance")
        self.geometry("1200x780")
        self.minsize(1100, 700)
        self.configure(bg=BG)
        self.process: subprocess.Popen[str] | None = None
        self.job_path = Path.cwd() / "xrai-job.json"
        self.source_info: dict | None = None
        self._poster_image: tk.PhotoImage | None = None
        self.clips: list[Path] = []
        self.clip_index = 0
        self._clip_ranges: dict[str, tuple[float, float]] = {}
        self._clip_positions: dict[str, float] = {}
        self._in_point = 0.0
        self._out_point = 0.0
        self._position = 0.0
        self._playing = False
        self._drag_target: str | None = None
        self._resume_after_drag = False
        self._frame_request = 0
        self._frame_item = None
        self._play_origin = 0.0
        self._play_frames = 0
        self._preview = PreviewSession()
        self.apply_all = False
        self.analysis_path: str | None = None
        self._queue: list[Path] = []
        self._holding_slot = False
        self._wait_after: str | None = None
        self._announced_wait = False
        self._api_server = None
        self._closing = False

        gpus, self._gpu_by_label, default_gpu = gpu_labels()
        self._gpus = gpus
        self._model_choices = model_choices()
        self._style_scales = scales_for_styles()
        labels = dict(self._model_choices)
        initial_style = "detail" if "detail" in labels else self._model_choices[0][0]

        self.input_var = tk.StringVar()
        self.gpu_var = tk.StringVar(value=default_gpu)
        self.deinterlace_var = tk.StringVar(value="Auto")
        self.sr_enabled = tk.BooleanVar(value=True)
        self.style_var = tk.StringVar(value=initial_style)
        self.model_label = tk.StringVar(value=labels[initial_style])
        self.high_quality_var = tk.BooleanVar(value=True)
        self.fast_var = tk.BooleanVar(value=False)
        self.scale_var = tk.IntVar(value=2)
        self.scale_mode_var = tk.StringVar(value="resolution")
        self.resolution_var = tk.StringVar(value="1080P (1920 X 1080)")
        self.keep_color_var = tk.BooleanVar(value=False)
        self.fi_enabled = tk.BooleanVar(value=False)
        self.fi_factor = tk.IntVar(value=2)
        self.slow_motion_var = tk.BooleanVar(value=False)
        self.skip_scene_var = tk.BooleanVar(value=True)
        self.stab_enabled = tk.BooleanVar(value=False)
        self.stab_mode_var = tk.StringVar(value="Two Pass (Recommended)")
        self.stab_preset_var = tk.StringVar(value="Best Stability")
        self.border_var = tk.StringVar(value="Default")
        self.crop_type_var = tk.StringVar(value="Dynamic (Auto)")
        self.crop_ratio_var = tk.StringVar(value="10")
        self.video_codec_var = tk.StringVar(value="H264")
        self.audio_codec_var = tk.StringVar(value="Passthrough")
        self.format_var = tk.StringVar(value="MP4")
        self.export_quality_var = tk.StringVar(value="High")
        self.gop_var = tk.StringVar(value="30")
        self.output_dir_var = tk.StringVar(value=str(default_output_dir()))

        self._build()
        self._paint_sr_badge()
        self._paint_scale()
        self._paint_scale_mode()
        self._paint_apply_all()
        self._refresh_resolution()
        self.scale_mode_var.trace_add("write", self._paint_scale_mode)
        self.resolution_var.trace_add("write", self._refresh_resolution)
        self._start_website_listener()

    def _build(self) -> None:
        self.columnconfigure(0, weight=1)
        self.columnconfigure(1, weight=0, minsize=372)
        self.rowconfigure(0, weight=1)
        self.rowconfigure(1, weight=0)

        left = tk.Frame(self, bg=BG)
        left.grid(row=0, column=0, sticky="nsew")
        left.rowconfigure(0, weight=1)
        left.columnconfigure(0, weight=1)

        stage = tk.Frame(left, bg=STAGE, highlightbackground="#3a3a3a", highlightthickness=1)
        stage.grid(row=0, column=0, sticky="nsew", padx=12, pady=(12, 6))
        stage.rowconfigure(0, weight=1)
        stage.columnconfigure(0, weight=1)
        self.stage = stage
        self.stage_canvas = tk.Canvas(stage, bg=STAGE, highlightthickness=0, bd=0)
        self.stage_canvas.grid(row=0, column=0, sticky="nsew")
        self.stage_canvas.bind("<Configure>", self._redraw_stage)
        self.stage_canvas.bind("<Button-1>", self._on_stage_click)
        self._build_transport(stage).grid(row=1, column=0, sticky="ew", padx=8, pady=(0, 2))
        self.stage_caption = tk.Label(
            stage, text="", bg=STAGE, fg=TEXT, font=("Tahoma", 11, "bold"), justify="left", anchor="w"
        )
        self.stage_caption.grid(row=2, column=0, sticky="ew", padx=12, pady=(0, 4))
        self._steps(stage).grid(row=3, column=0, sticky="ew", padx=10, pady=(0, 10))

        self.log = tk.Text(
            left, height=5, wrap="word", bg="#141414", fg=TEXT, insertbackground=TEXT, relief="flat", font=("Consolas", 9)
        )
        self.log.grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 6))

        bottom = tk.Frame(self, bg="#141416", height=78)
        bottom.grid(row=1, column=0, sticky="ew")
        bottom.grid_propagate(False)
        self._tool_button(bottom, "Add Video", self._add_video).pack(side="left", padx=(10, 4), pady=8)
        self.strip = tk.Frame(bottom, bg="#141416")
        self.strip.pack(side="left", fill="both", expand=True, padx=6, pady=10)
        nav = tk.Frame(bottom, bg="#141416")
        nav.pack(side="right", padx=8)
        self.prev_button = tk.Button(
            nav, text="‹", command=lambda: self._shift_clip(-1), bg=FIELD, fg=TEXT, relief="flat", width=2, font=("Tahoma", 12)
        )
        self.prev_button.pack(side="left", padx=2)
        self.next_button = tk.Button(
            nav, text="›", command=lambda: self._shift_clip(1), bg=FIELD, fg=TEXT, relief="flat", width=2, font=("Tahoma", 12)
        )
        self.next_button.pack(side="left", padx=2)

        rail = tk.Frame(self, bg=RAIL, width=372)
        rail.grid(row=0, column=1, rowspan=2, sticky="nsew")
        rail.grid_propagate(False)
        rail.rowconfigure(0, weight=1)
        rail.columnconfigure(0, weight=1)
        self.scroll_canvas = tk.Canvas(rail, bg=RAIL, highlightthickness=0, bd=0)
        self.scroll_canvas.grid(row=0, column=0, sticky="nsew")
        self.scroll_bar = tk.Scrollbar(rail, orient="vertical", command=self.scroll_canvas.yview)
        self.scroll_bar.grid(row=0, column=1, sticky="ns")
        self.scroll_canvas.configure(yscrollcommand=self.scroll_bar.set)
        inner = tk.Frame(self.scroll_canvas, bg=RAIL)
        self._rail_window = self.scroll_canvas.create_window((0, 0), window=inner, anchor="nw")
        inner.bind("<Configure>", lambda _event: self.scroll_canvas.configure(scrollregion=self.scroll_canvas.bbox("all")))
        self.scroll_canvas.bind("<Configure>", lambda event: self.scroll_canvas.itemconfigure(self._rail_window, width=event.width))
        self.scroll_canvas.bind("<Enter>", lambda _event: self.bind_all("<MouseWheel>", self._on_wheel))
        self.scroll_canvas.bind("<Leave>", lambda _event: self.unbind_all("<MouseWheel>"))

        self._gpu_block(inner)
        tk.Frame(inner, bg=LINE, height=1).pack(fill="x", padx=12, pady=8)
        self._super_section(inner)
        self._interpolate_section(inner)
        self._stabilize_section(inner)
        self.apply_all_button = tk.Button(
            inner,
            text="Apply to All",
            command=self._apply_to_all,
            bg="#3a3a3c",
            fg=DIM,
            relief="flat",
            state="disabled",
            font=("Tahoma", 9),
            padx=8,
            pady=6,
        )
        self.apply_all_button.pack(fill="x", padx=28, pady=(10, 4))
        self._export_section(inner)

        run_holder = tk.Frame(rail, bg=RAIL)
        run_holder.grid(row=1, column=0, columnspan=2, sticky="e", padx=16, pady=10)
        self.run_canvas = tk.Canvas(run_holder, width=92, height=92, bg=RAIL, highlightthickness=0, bd=0)
        self.run_canvas.pack()
        self.run_canvas.bind("<Button-1>", self._on_run)
        self._paint_run(False)
        self._paint_play_button()
        self._refresh_time_labels()
        self._redraw_timeline()
        self._install_drops()
        self._rebuild_strip()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def _on_wheel(self, event) -> None:
        self.scroll_canvas.yview_scroll(int(-event.delta / 120), "units")

    def _gpu_block(self, parent: tk.Frame) -> None:
        block = tk.Frame(parent, bg=RAIL)
        block.pack(fill="x", padx=12, pady=(12, 0))
        block.columnconfigure(1, weight=1)
        tk.Label(block, text="GPU", bg=RAIL, fg=MUTED, font=("Tahoma", 9), width=14, anchor="w").grid(row=0, column=0, sticky="w", pady=3)
        self._dropdown(block, self.gpu_var, tuple(self._gpus)).grid(row=0, column=1, sticky="ew")
        tk.Label(block, text="Deinterlacing", bg=RAIL, fg=MUTED, font=("Tahoma", 9), width=14, anchor="w").grid(
            row=1, column=0, sticky="w", pady=3
        )
        self._dropdown(block, self.deinterlace_var, tuple(DEINTERLACE_VALUES)).grid(row=1, column=1, sticky="ew")

    def _super_section(self, parent: tk.Frame) -> None:
        body = self._section(parent, "Super Resolution", expanded=True, check=self.sr_enabled, on_check=self._on_sr_toggle, icon="model")
        self._labeled_dropdown(body, "AI Model", self.model_label, tuple(label for _style, label in self._model_choices), self._select_model)
        self.model_help = tk.Label(
            body, text=MODEL_HELP.get(self.style_var.get(), ""), bg=RAIL, fg=BUTTON_ON, font=("Tahoma", 8), wraplength=320, justify="left", anchor="w"
        )
        self.model_help.pack(fill="x", pady=(4, 6))
        self._check_row(body, "High Quality Mode", self.high_quality_var, self._on_high_quality)
        self._check_row(body, "Fast Mode", self.fast_var, self._on_fast)
        tk.Label(body, text="Model Settings", bg=RAIL, fg=TEXT, font=("Tahoma", 9, "bold")).pack(anchor="w", pady=(8, 4))
        scale_row = tk.Frame(body, bg=RAIL)
        scale_row.pack(fill="x", pady=2)
        tk.Label(scale_row, text="Scale", bg=RAIL, fg=MUTED, font=("Tahoma", 9), width=14, anchor="w").pack(side="left")
        self.scale_segment = Segmented(scale_row, self.scale_var, ((2, "2x"), (3, "3x"), (4, "4x")), command=self._on_scale)
        self.scale_segment.pack(side="left")
        self._radio_row(body, "Resolution", "resolution", self._resolution_extra)
        self._radio_row(body, "Enhance Video", "enhance", None)
        self._check_row(body, "Keep Original Color", self.keep_color_var, None)
        revert = tk.Label(body, text="Revert to original", bg=RAIL, fg=BUTTON_ON, font=("Tahoma", 9), cursor="hand2")
        revert.pack(anchor="w", pady=(4, 2))
        revert.bind("<Button-1>", lambda _event: self._revert())

    def _resolution_extra(self, row: tk.Frame) -> None:
        self.resolution_menu = self._dropdown(row, self.resolution_var, tuple(label for label, _w, _h in RESOLUTIONS))
        self.resolution_menu.pack(side="left", fill="x", expand=True, padx=(8, 0))

    def _interpolate_section(self, parent: tk.Frame) -> None:
        body = self._section(parent, "Frame Interpolation", expanded=False, check=self.fi_enabled, icon="frames")
        row = tk.Frame(body, bg=RAIL)
        row.pack(fill="x", pady=2)
        tk.Label(row, text="Set FPS", bg=RAIL, fg=MUTED, font=("Tahoma", 9), width=14, anchor="w").pack(side="left")
        Segmented(row, self.fi_factor, ((2, "2X"), (3, "3X"), (4, "4X"), (5, "5X"))).pack(side="left")
        self._check_row(body, "Slow Motion", self.slow_motion_var, None)
        self._check_row(body, "Skip Scene Changes", self.skip_scene_var, None)

    def _stabilize_section(self, parent: tk.Frame) -> None:
        body = self._section(parent, "Stabilization", expanded=False, check=self.stab_enabled, icon="camera")
        self._labeled_dropdown(body, "Mode", self.stab_mode_var, STAB_MODES, None)
        self._labeled_dropdown(body, "Preset", self.stab_preset_var, STAB_PRESETS, None)
        analyze = tk.Button(
            body, text="Analyze", command=self._analyze, bg=BUTTON, fg=TEXT, relief="flat", font=("Tahoma", 9), padx=8, pady=4
        )
        analyze.pack(fill="x", pady=6)
        self._labeled_dropdown(body, "Border Color", self.border_var, BORDER_COLORS, None)
        self._labeled_dropdown(body, "Crop Type", self.crop_type_var, CROP_TYPES, None)
        ratio = tk.Frame(body, bg=RAIL)
        ratio.pack(fill="x", pady=3)
        tk.Label(ratio, text="Crop Ratio", bg=RAIL, fg=MUTED, font=("Tahoma", 9), width=14, anchor="w").pack(side="left")
        tk.Entry(
            ratio, textvariable=self.crop_ratio_var, width=8, bg=FIELD, fg=TEXT, insertbackground=TEXT, relief="flat", font=("Tahoma", 9)
        ).pack(side="left", ipady=3)

    def _export_section(self, parent: tk.Frame) -> None:
        body = self._section(parent, "Export Settings", expanded=True, check=None, icon="gear", chevron_color=GOLD)
        self._labeled_dropdown(body, "Video Codec", self.video_codec_var, VIDEO_CODECS, None)
        self._labeled_dropdown(body, "Audio Codec", self.audio_codec_var, AUDIO_CODECS, None)
        self._labeled_dropdown(body, "Format", self.format_var, FORMATS, None)
        self._labeled_dropdown(body, "Quality Level", self.export_quality_var, QUALITY_LEVELS, self._on_export_quality)
        gop_row = tk.Frame(body, bg=RAIL)
        gop_row.pack(fill="x", pady=3)
        tk.Label(gop_row, text="GOP", bg=RAIL, fg=MUTED, font=("Tahoma", 9), width=14, anchor="w").pack(side="left")
        tk.Entry(
            gop_row, textvariable=self.gop_var, width=8, bg=FIELD, fg=TEXT, insertbackground=TEXT, relief="flat", font=("Tahoma", 9)
        ).pack(side="left", ipady=3)
        folder_head = tk.Frame(body, bg=RAIL)
        folder_head.pack(fill="x", pady=(8, 2))
        tk.Label(folder_head, text="Output Folder", bg=RAIL, fg=MUTED, font=("Tahoma", 9)).pack(side="left")
        tk.Button(
            folder_head, text="Open", command=self._open_folder, bg=BUTTON, fg=TEXT, relief="flat", font=("Tahoma", 8), padx=8
        ).pack(side="right")
        tk.Button(
            folder_head, text="Browse", command=self._browse_folder, bg=BUTTON, fg=TEXT, relief="flat", font=("Tahoma", 8), padx=8
        ).pack(side="right", padx=(0, 6))
        tk.Entry(
            body, textvariable=self.output_dir_var, bg=FIELD, fg=TEXT, insertbackground=TEXT, relief="flat", font=("Tahoma", 8)
        ).pack(fill="x", pady=(0, 8), ipady=4)

    def _section(self, parent, title, *, expanded, check, on_check=None, icon=None, chevron_color=MUTED):
        wrap = tk.Frame(parent, bg=RAIL)
        wrap.pack(fill="x", padx=12, pady=(4, 0))
        header = tk.Frame(wrap, bg=RAIL)
        header.pack(fill="x")
        if check is not None:
            BlueCheck(header, check, command=on_check).pack(side="left", padx=(0, 6))
        tk.Label(header, text=title, bg=RAIL, fg=TEXT, font=("Tahoma", 10, "bold")).pack(side="left")
        chevron = tk.Label(header, text="▾" if expanded else "▸", bg=RAIL, fg=chevron_color, font=("Tahoma", 10))
        chevron.pack(side="right")
        if icon:
            self._mini_icon(header, icon).pack(side="right", padx=4)
        if title == "Super Resolution":
            self.sr_badge = tk.Label(header, text="Enabled", bg=BUTTON_ON, fg="white", font=("Tahoma", 8, "bold"), padx=8, pady=1)
            self.sr_badge.pack(side="right", padx=4)
        body = tk.Frame(wrap, bg=RAIL)
        if expanded:
            body.pack(fill="x", padx=(22, 0), pady=(6, 2))

        def toggle(_event=None):
            if body.winfo_ismapped():
                body.pack_forget()
                chevron.configure(text="▸")
            else:
                body.pack(fill="x", padx=(22, 0), pady=(6, 2))
                chevron.configure(text="▾")

        header.bind("<Button-1>", toggle)
        chevron.bind("<Button-1>", toggle)
        for child in header.winfo_children():
            if not isinstance(child, BlueCheck):
                child.bind("<Button-1>", toggle)
        return body

    def _mini_icon(self, parent, kind: str) -> tk.Canvas:
        canvas = tk.Canvas(parent, width=16, height=16, bg=RAIL, highlightthickness=0, bd=0)
        if kind == "model":
            canvas.create_rectangle(2, 3, 14, 13, outline=BUTTON_ON)
            canvas.create_polygon(3, 12, 7, 7, 10, 10, 13, 6, 13, 12, fill=BUTTON_ON, outline="")
        elif kind == "frames":
            canvas.create_rectangle(1, 4, 7, 12, outline=GOLD)
            canvas.create_rectangle(5, 2, 11, 10, outline=GOLD)
            canvas.create_rectangle(9, 4, 15, 12, outline=GOLD)
        elif kind == "camera":
            canvas.create_rectangle(2, 5, 14, 13, outline=GOLD)
            canvas.create_oval(6, 6, 11, 11, outline=GOLD)
        else:
            canvas.create_oval(3, 3, 13, 13, outline=MUTED)
            canvas.create_oval(6, 6, 10, 10, outline=MUTED)
        return canvas

    def _dropdown(self, parent, variable, values, on_select=None) -> tk.Frame:
        frame = tk.Frame(parent, bg=FIELD, highlightthickness=1, highlightbackground="#3f3f42")
        frame._menu_open = True
        label = tk.Label(frame, textvariable=variable, bg=FIELD, fg=TEXT, anchor="w", font=("Tahoma", 9), padx=6)
        label.pack(side="left", fill="x", expand=True)
        chevron = tk.Label(frame, text="▾", bg=FIELD, fg=MUTED, font=("Tahoma", 8))
        chevron.pack(side="right", padx=4)
        menu = tk.Menu(frame, tearoff=0, bg=FIELD, fg=TEXT, activebackground=BUTTON_ON, activeforeground=TEXT, font=("Tahoma", 9))

        def choose(value: str) -> None:
            variable.set(value)
            if on_select:
                on_select(value)

        for value in values:
            menu.add_command(label=value, command=lambda item=value: choose(item))

        def post(_event=None):
            if not frame._menu_open:
                return
            menu.post(frame.winfo_rootx(), frame.winfo_rooty() + frame.winfo_height())

        def set_open(flag: bool) -> None:
            frame._menu_open = flag
            color = TEXT if flag else DIM
            label.configure(fg=color)

        frame.set_open = set_open
        for widget in (frame, label, chevron):
            widget.bind("<Button-1>", post)
        return frame

    def _labeled_dropdown(self, parent, label, variable, values, on_select) -> None:
        row = tk.Frame(parent, bg=RAIL)
        row.pack(fill="x", pady=3)
        tk.Label(row, text=label, bg=RAIL, fg=MUTED, font=("Tahoma", 9), width=14, anchor="w").pack(side="left")
        self._dropdown(row, variable, values, on_select).pack(side="left", fill="x", expand=True)

    def _check_row(self, parent, text, variable, command) -> None:
        row = tk.Frame(parent, bg=RAIL)
        row.pack(fill="x", pady=2)
        BlueCheck(row, variable, command=command).pack(side="left")
        label = tk.Label(row, text=text, bg=RAIL, fg=TEXT, font=("Tahoma", 9))
        label.pack(side="left", padx=6)
        label.bind("<Button-1>", lambda _event, box=row.winfo_children()[0]: box._toggle())

    def _radio_row(self, parent, text, value, extra) -> None:
        row = tk.Frame(parent, bg=RAIL)
        row.pack(fill="x", pady=2)
        radio = BlueRadio(row, self.scale_mode_var, value, command=self._paint_scale_mode)
        radio.pack(side="left")
        label = tk.Label(row, text=text, bg=RAIL, fg=TEXT, font=("Tahoma", 9))
        label.pack(side="left", padx=6)
        label.bind("<Button-1>", lambda _event: radio._choose())
        if extra:
            extra(row)

    def _steps(self, parent) -> tk.Frame:
        box = tk.Frame(parent, bg="#262628", highlightbackground="#3a3a3a", highlightthickness=1)
        line1 = tk.Frame(box, bg="#262628")
        line1.pack(fill="x", padx=8, pady=(6, 2))
        tk.Label(line1, text="Step 1. Drag the file here or click", bg="#262628", fg=TEXT, font=("Tahoma", 9)).pack(side="left")
        film = tk.Canvas(line1, width=18, height=14, bg="#262628", highlightthickness=0, bd=0, cursor="hand2")
        film.create_rectangle(1, 2, 14, 12, outline=TEXT)
        film.create_text(16, 3, text="+", fill=BUTTON_ON, font=("Tahoma", 7, "bold"))
        film.pack(side="left", padx=4)
        film.bind("<Button-1>", lambda _event: self._add_video())
        tk.Label(line1, text="button to load the video;", bg="#262628", fg=TEXT, font=("Tahoma", 9)).pack(side="left")
        line2 = tk.Frame(box, bg="#262628")
        line2.pack(fill="x", padx=8, pady=1)
        tk.Label(line2, text="Step 2.", bg="#262628", fg=TEXT, font=("Tahoma", 9)).pack(side="left")
        knobs = tk.Canvas(line2, width=28, height=14, bg="#262628", highlightthickness=0, bd=0)
        knobs.create_oval(2, 3, 10, 11, fill=GOLD, outline=GOLD)
        knobs.create_oval(14, 3, 22, 11, fill=GOLD, outline=GOLD)
        knobs.pack(side="left", padx=4)
        tk.Label(line2, text="knobs to set the cut time position;", bg="#262628", fg=TEXT, font=("Tahoma", 9)).pack(side="left")
        tk.Label(
            box, text="Step 3. Select desired feature and adjust settings;", bg="#262628", fg=TEXT, font=("Tahoma", 9), anchor="w"
        ).pack(fill="x", padx=8, pady=1)
        line4 = tk.Frame(box, bg="#262628")
        line4.pack(fill="x", padx=8, pady=(1, 6))
        tk.Label(line4, text="Step 4. Click", bg="#262628", fg=TEXT, font=("Tahoma", 9)).pack(side="left")
        run = tk.Canvas(line4, width=16, height=16, bg="#262628", highlightthickness=0, bd=0)
        run.create_oval(1, 1, 15, 15, fill=BUTTON_ON, outline=BUTTON_ON)
        run.pack(side="left", padx=4)
        tk.Label(line4, text="button to start processing.", bg="#262628", fg=TEXT, font=("Tahoma", 9)).pack(side="left")
        return box

    def _tool_button(self, parent, title, command) -> tk.Frame:
        frame = tk.Frame(parent, bg="#141416", cursor="hand2")
        icon = tk.Canvas(frame, width=36, height=26, bg="#141416", highlightthickness=0, bd=0)
        icon.create_rectangle(4, 4, 26, 22, outline=TEXT)
        icon.create_rectangle(8, 8, 14, 18, outline=MUTED)
        icon.create_text(30, 6, text="+", fill=BUTTON_ON, font=("Tahoma", 9, "bold"))
        icon.pack()
        label = tk.Label(frame, text=title, bg="#141416", fg=TEXT, font=("Tahoma", 8))
        label.pack()
        for widget in (frame, icon, label):
            widget.bind("<Button-1>", lambda _event: command())
        return frame

    def _build_transport(self, parent: tk.Frame) -> tk.Frame:
        box = tk.Frame(parent, bg=STAGE)
        row = tk.Frame(box, bg=STAGE)
        row.pack(fill="x")
        self.play_canvas = tk.Canvas(row, width=28, height=28, bg=STAGE, highlightthickness=0, bd=0, cursor="hand2")
        self.play_canvas.pack(side="left", padx=(4, 6))
        self.play_canvas.bind("<Button-1>", self._toggle_playback)
        self.timeline = tk.Canvas(row, height=28, bg=STAGE, highlightthickness=0, bd=0, cursor="hand2")
        self.timeline.pack(side="left", fill="x", expand=True)
        self.timeline.bind("<Configure>", lambda _event: self._redraw_timeline())
        self.timeline.bind("<ButtonPress-1>", self._on_timeline_press)
        self.timeline.bind("<B1-Motion>", self._on_timeline_drag)
        self.timeline.bind("<ButtonRelease-1>", self._on_timeline_release)
        labels = tk.Frame(box, bg=STAGE)
        labels.pack(fill="x", padx=(38, 8), pady=(0, 2))
        for column in range(4):
            labels.columnconfigure(column, weight=1)
        self.lab_start = self._time_label(labels, "00:00:00")
        self.lab_duration = self._time_label(labels, "00:00:00")
        self.lab_end = self._time_label(labels, "00:00:00")
        self.lab_fps = self._time_label(labels, "0")
        self.lab_start.grid(row=0, column=0, sticky="w")
        self.lab_duration.grid(row=0, column=1)
        self.lab_end.grid(row=0, column=2)
        self.lab_fps.grid(row=0, column=3, sticky="e")
        captions = tk.Frame(box, bg=STAGE)
        captions.pack(fill="x", padx=(38, 8))
        for column, text in enumerate(("Start", "Length", "End", "FPS")):
            captions.columnconfigure(column, weight=1)
            sticky = "w" if column == 0 else "e" if column == 3 else ""
            tk.Label(captions, text=text, bg=STAGE, fg=DIM, font=("Tahoma", 7)).grid(row=0, column=column, sticky=sticky)
        return box

    def _time_label(self, parent: tk.Frame, text: str) -> tk.Label:
        return tk.Label(parent, text=text, bg=STAGE, fg=TEXT, font=("Consolas", 9))

    def _install_drops(self) -> None:
        targets = [self.stage, self.stage_canvas, self.timeline, self.strip]
        if self._register_tkdnd(targets):
            return
        registered = False
        for widget in targets:
            registered = register_file_drop(widget, self._add_dropped_paths) or registered
        if not registered:
            self.write("File drop is unavailable on this window.")

    def _register_tkdnd(self, widgets) -> bool:
        try:
            self.tk.call("package", "require", "tkdnd")
        except tk.TclError:
            return False
        try:
            for widget in widgets:
                self.tk.call("tkdnd::drop_target", "register", widget, "DND_Files")
                widget.bind("<<Drop>>", self._on_drop)
        except tk.TclError:
            return False
        return True

    def _on_drop(self, event) -> None:
        data = getattr(event, "data", "")
        try:
            listed = self.tk.splitlist(data)
        except tk.TclError:
            listed = None
        if listed:
            self._add_dropped_paths(list(listed))
            return
        self._add_dropped_paths(data)

    def _add_dropped_paths(self, payload) -> None:
        for item in parse_drop_payload(payload):
            path = Path(item)
            if path.suffix.lower() not in VIDEO_EXTENSIONS:
                continue
            if not path.is_file():
                continue
            self._add_path(path)

    def _paint_play_button(self) -> None:
        canvas = getattr(self, "play_canvas", None)
        if canvas is None:
            return
        try:
            if not int(canvas.winfo_exists()):
                return
        except tk.TclError:
            return
        canvas.delete("all")
        canvas.create_oval(2, 2, 26, 26, outline=BUTTON_ON, width=2)
        if self._playing:
            canvas.create_rectangle(9, 8, 12, 20, fill="white", outline="")
            canvas.create_rectangle(16, 8, 19, 20, fill="white", outline="")
        else:
            canvas.create_polygon(11, 8, 11, 20, 20, 14, fill="white", outline="")

    def _redraw_stage(self, _event=None) -> None:
        canvas = self.stage_canvas
        width = max(canvas.winfo_width(), 10)
        height = max(canvas.winfo_height(), 10)
        if self.clips and self._poster_image is not None:
            canvas.delete("decor")
            if self._frame_item is None:
                self._frame_item = canvas.create_image(width // 2, height // 2, image=self._poster_image, tags="frame")
            else:
                canvas.itemconfigure(self._frame_item, image=self._poster_image)
                canvas.coords(self._frame_item, width // 2, height // 2)
            return
        self._frame_item = None
        canvas.delete("frame")
        canvas.delete("decor")
        if self.clips:
            canvas.create_text(
                width // 2, height // 2, text=self.clips[self.clip_index].name, fill=TEXT, font=("Tahoma", 12), tags="decor"
            )
            return
        canvas.create_text(width * 0.18, height * 0.28, text="♪", fill="#3c4148", font=("Tahoma", 28), tags="decor")
        left = width * 0.72
        top = height * 0.22
        canvas.create_rectangle(left, top, left + 46, top + 34, outline="#3c4148", width=2, tags="decor")
        cx, cy = width // 2, max(36, height // 2 - 8)
        canvas.create_oval(cx - 78, cy - 78, cx + 78, cy + 78, outline="#3a4554", width=2, dash=(3, 4), tags="decor")
        canvas.create_oval(cx - 34, cy - 34, cx + 34, cy + 34, outline=BUTTON_ON, width=3, tags="decor")
        canvas.create_polygon(cx - 8, cy - 12, cx - 8, cy + 12, cx + 14, cy, fill="white", tags="decor")

    def _on_stage_click(self, _event) -> None:
        if not self.clips:
            self._add_video()

    def _toggle_playback(self, _event=None) -> None:
        if self._playing:
            self._pause_playback()
            return
        self._start_playback()

    def _start_playback(self) -> None:
        path = self._current_path()
        if path is None or not str(path) or self.source_info is None:
            return
        start, end = self._in_point, self._out_point
        if end <= start:
            return
        if self._position >= end - 1e-3:
            self._position = start
        self._position = min(end, max(start, self._position))
        width, height = self._preview_wh()
        if width <= 0 or height <= 0:
            return
        self._frame_request += 1
        self._playing = True
        self._play_origin = self._position
        self._play_frames = 0
        self._paint_play_button()
        self._redraw_timeline()
        try:
            token = self._preview.play(path, self._position, end, width, height)
        except Exception as exc:
            self._playing = False
            self._paint_play_button()
            self.write(str(exc))
            return
        self.after(1, lambda: self._poll_playback(token))

    def _pause_playback(self) -> None:
        self._playing = False
        self._preview.close()
        path = self._current_path()
        if path is not None:
            self._clip_positions[str(path)] = self._position
        self._paint_play_button()

    def _stop_playback(self) -> None:
        self._playing = False
        self._frame_request += 1
        try:
            self._preview.close()
        except Exception:
            pass
        self._paint_play_button()

    def _poll_playback(self, token: int) -> None:
        if not self._alive() or not self._playing or token != self._preview.token:
            return
        try:
            item_token, blob = self._preview.queue.get_nowait()
        except queue.Empty:
            if self._preview.exhausted and token == self._preview.token:
                self._pause_playback()
                return
            self.after(15, lambda: self._poll_playback(token))
            return
        if item_token != token:
            self.after(1, lambda: self._poll_playback(token))
            return
        width, height = self._preview_wh()
        if blob and width and height and len(blob) == width * height * 3:
            self._show_rgb(blob, width, height)
        fps = self._media_fps() or 30.0
        self._play_frames += 1
        end = self._out_point
        self._position = min(end, self._play_origin + self._play_frames / fps)
        path = self._current_path()
        if path is not None:
            self._clip_positions[str(path)] = self._position
        self._redraw_timeline()
        if self._position >= end - 1e-4:
            self._pause_playback()
            return
        self.after(max(1, int(1000 / fps)), lambda: self._poll_playback(token))

    def _request_frame(self) -> None:
        if self._playing:
            return
        path = self._current_path()
        if path is None or self.source_info is None:
            return
        width, height = self._preview_wh()
        if width <= 0 or height <= 0:
            return
        self._frame_request += 1
        request = self._frame_request
        position = self._position
        self.after(60, lambda rid=request, pos=position: self._request_frame_now(rid, pos))

    def _request_frame_now(self, request: int, position: float) -> None:
        if request != self._frame_request or not self._alive() or self._playing:
            return
        path = self._current_path()
        if path is None:
            return
        width, height = self._preview_wh()
        if width <= 0 or height <= 0:
            return
        try:
            token = self._preview.grab(path, position, width, height)
        except Exception as exc:
            self.write(str(exc))
            return
        self.after(15, lambda: self._poll_grab(token, width, height))

    def _poll_grab(self, token: int, width: int, height: int) -> None:
        if not self._alive() or token != self._preview.token or self._playing:
            return
        try:
            item_token, blob = self._preview.queue.get_nowait()
        except queue.Empty:
            self.after(15, lambda: self._poll_grab(token, width, height))
            return
        if item_token != token or not blob:
            return
        self._show_rgb(blob, width, height)

    def _show_rgb(self, rgb: bytes, width: int, height: int) -> None:
        header = f"P6\n{width} {height}\n255\n".encode("ascii")
        try:
            image = tk.PhotoImage(master=self, data=header + rgb)
        except tk.TclError:
            return
        self._poster_image = image
        self._redraw_stage()

    def _media_duration(self) -> float:
        info = self.source_info or {}
        try:
            return max(0.0, float(info.get("duration") or 0.0))
        except (TypeError, ValueError):
            return 0.0

    def _media_fps(self) -> float:
        info = self.source_info or {}
        try:
            value = float(info.get("fps") or 0.0)
        except (TypeError, ValueError):
            return 0.0
        return value if value > 0 else 0.0

    def _preview_wh(self) -> tuple[int, int]:
        info = self.source_info or {}
        try:
            return preview_size(int(info.get("width") or 0), int(info.get("height") or 0))
        except (TypeError, ValueError):
            return 0, 0

    def _refresh_time_labels(self) -> None:
        if not hasattr(self, "lab_start"):
            return
        if not self.clips or self.source_info is None:
            self.lab_start.configure(text="00:00:00")
            self.lab_duration.configure(text="00:00:00")
            self.lab_end.configure(text="00:00:00")
            self.lab_fps.configure(text="0")
            return
        self.lab_start.configure(text=format_hms(self._in_point))
        self.lab_duration.configure(text=format_hms(self._out_point - self._in_point))
        self.lab_end.configure(text=format_hms(self._out_point))
        self.lab_fps.configure(text=format_fps(self.source_info.get("fps")))

    def _redraw_timeline(self) -> None:
        canvas = getattr(self, "timeline", None)
        if canvas is None:
            return
        try:
            if not int(canvas.winfo_exists()):
                return
        except tk.TclError:
            return
        canvas.delete("all")
        width = max(canvas.winfo_width(), 10)
        height = max(canvas.winfo_height(), 10)
        pad = 12
        y = height // 2
        right = max(pad + 1, width - pad)
        canvas.create_line(pad, y, right, y, fill="#3c4148", width=4, capstyle="round")
        duration = self._media_duration()
        if duration <= 0:
            return
        span = right - pad

        def px(seconds: float) -> float:
            return pad + (max(0.0, min(duration, seconds)) / duration) * span

        x0 = px(self._in_point)
        x1 = px(self._out_point)
        canvas.create_line(x0, y, x1, y, fill=GOLD, width=4, capstyle="round")
        canvas.create_rectangle(x0 - 3, y - 8, x0 + 3, y + 8, fill=GOLD, outline="")
        canvas.create_rectangle(x1 - 3, y - 8, x1 + 3, y + 8, fill=GOLD, outline="")
        xp = px(self._position)
        canvas.create_line(xp, y - 10, xp, y + 10, fill=BUTTON_ON, width=2)
        canvas.create_oval(xp - 4, y - 4, xp + 4, y + 4, fill=BUTTON_ON, outline="")

    def _timeline_edges(self) -> tuple[int, int]:
        width = max(self.timeline.winfo_width(), 10)
        pad = 12
        return pad, max(pad + 1, width - pad)

    def _time_at_x(self, x: int) -> float:
        duration = self._media_duration()
        pad, right = self._timeline_edges()
        span = max(1, right - pad)
        rel = (x - pad) / span
        return min(duration, max(0.0, rel * duration))

    def _x_for_time(self, seconds: float) -> float:
        duration = self._media_duration()
        pad, right = self._timeline_edges()
        if duration <= 0:
            return float(pad)
        return pad + (max(0.0, min(duration, seconds)) / duration) * (right - pad)

    def _hit_timeline(self, x: int) -> str:
        if self._media_duration() <= 0:
            return "play"
        in_x = self._x_for_time(self._in_point)
        out_x = self._x_for_time(self._out_point)
        in_dist = abs(x - in_x)
        out_dist = abs(x - out_x)
        if in_dist <= 8 and in_dist <= out_dist:
            return "in"
        if out_dist <= 8:
            return "out"
        return "play"

    def _on_timeline_press(self, event) -> None:
        if self._current_path() is None or self._media_duration() <= 0:
            return
        self._resume_after_drag = self._playing
        if self._playing:
            self._pause_playback()
        self._drag_target = self._hit_timeline(event.x)
        self._apply_timeline_x(event.x)

    def _on_timeline_drag(self, event) -> None:
        if not self._drag_target:
            return
        self._apply_timeline_x(event.x)

    def _on_timeline_release(self, event) -> None:
        if not self._drag_target:
            return
        self._apply_timeline_x(event.x)
        self._drag_target = None
        resume = self._resume_after_drag
        self._resume_after_drag = False
        if resume:
            self._start_playback()

    def _apply_timeline_x(self, x: int) -> None:
        duration = self._media_duration()
        fps = self._media_fps()
        moment = self._time_at_x(x)
        path = self._current_path()
        if self._drag_target == "in":
            start, end = clamp_range(moment, self._out_point, duration, fps, anchor="end")
            self._set_range(start, end)
            if self._position < start:
                self._position = start
                self._request_frame()
        elif self._drag_target == "out":
            start, end = clamp_range(self._in_point, moment, duration, fps, anchor="start")
            self._set_range(start, end)
            if self._position > end:
                self._position = end
                self._request_frame()
        else:
            self._position = min(self._out_point, max(self._in_point, moment))
            self._request_frame()
        if path is not None:
            self._clip_positions[str(path)] = self._position
        self._redraw_timeline()
        self._refresh_time_labels()

    def _set_range(self, start: float, end: float) -> None:
        self._in_point = start
        self._out_point = end
        path = self._current_path()
        if path is not None:
            self._clip_ranges[str(path)] = (start, end)

    def _remember_clip_playhead(self) -> None:
        path = self._current_path()
        if path is None:
            return
        key = str(path)
        self._clip_ranges[key] = (self._in_point, self._out_point)
        self._clip_positions[key] = self._position

    def _apply_clip_range(self, path: Path) -> None:
        info = self.source_info or {}
        try:
            duration = float(info.get("duration") or 0.0)
        except (TypeError, ValueError):
            duration = 0.0
        fps = self._media_fps()
        key = str(path)
        stored = self._clip_ranges.get(key, (0.0, duration))
        start, end = clamp_range(stored[0], stored[1], duration, fps)
        self._clip_ranges[key] = (start, end)
        self._in_point = start
        self._out_point = end
        position = 0.0 if key not in self._clip_positions else self._clip_positions[key]
        self._position = min(end, max(start, position))
        self._clip_positions[key] = self._position

    def _range_for(self, source: Path) -> tuple[float, float]:
        key = str(source)
        if key in self._clip_ranges:
            start, end = self._clip_ranges[key]
            return float(start), float(end)
        if self._current_path() == source:
            return float(self._in_point), float(self._out_point)
        return 0.0, 0.0

    def _alive(self) -> bool:
        try:
            return bool(self.winfo_exists())
        except tk.TclError:
            return False

    def _on_close(self) -> None:
        self.destroy()

    def _start_website_listener(self) -> None:
        if os.environ.get("XRAIENHANCE_SMOKE") == "1":
            return
        try:
            self._api_server = start_app_listener(self._on_website_job)
        except OSError:
            _host, port = app_bind()
            self.write(f"Website jobs are off: port {port} is already in use. Close the other XRAI job API and open this app again.")
            return
        port = self._api_server.server_address[1]
        token = " A token is required." if os.environ.get("XRAIENHANCE_API_TOKEN", "").strip() else ""
        host = self._api_server.server_address[0]
        where = f"port {port}" if host in {"0.0.0.0", ""} else f"{host}:{port}"
        self.write(f"Website jobs: listening on {where}.{token}")

    def _on_website_job(self, payload: dict) -> None:
        status = str(payload.get("status") or "")
        job_id = str(payload.get("id") or "")[:8]
        if status == "queued":
            line = f"Website job {job_id} queued."
        elif status == "running":
            line = f"Website job {job_id} started."
        elif status == "complete":
            line = f"Website job {job_id} finished."
        elif status == "failed":
            line = f"Website job {job_id} failed: {payload.get('error') or 'Enhance failed.'}"
        elif status == "canceled":
            line = f"Website job {job_id} canceled."
        else:
            return
        if not self._alive():
            return
        try:
            self.after(0, lambda text=line: self._write_if_alive(text))
        except tk.TclError:
            return

    def _write_if_alive(self, line: str) -> None:
        if self._alive():
            self.write(line)

    def _stop_website_jobs(self) -> None:
        server = self._api_server
        if server is None:
            return
        self._api_server = None
        stop_app_listener(server)

    def _paint_run(self, running: bool) -> None:
        canvas = self.run_canvas
        canvas.delete("all")
        if running:
            canvas.create_oval(8, 8, 84, 84, fill="#5a2420", outline="")
            canvas.create_oval(12, 12, 80, 80, fill="#c4473a", outline="#ffb0a8", width=3)
            canvas.create_text(46, 46, text="STOP", fill="white", font=("Tahoma", 12, "bold"))
        else:
            canvas.create_oval(6, 6, 86, 86, fill="#123a66", outline="")
            canvas.create_oval(10, 10, 82, 82, fill=BUTTON_ON, outline="#7eb6ff", width=3)
            canvas.create_text(46, 46, text="RUN", fill="white", font=("Tahoma", 13, "bold"))

    def _paint_sr_badge(self) -> None:
        if not hasattr(self, "sr_badge"):
            return
        if self.sr_enabled.get():
            self.sr_badge.configure(text="Enabled", bg=BUTTON_ON, fg="white")
        else:
            self.sr_badge.configure(text="Off", bg="#3a3a3c", fg=MUTED)

    def _on_sr_toggle(self) -> None:
        self._paint_sr_badge()
        self._paint_scale()

    def _paint_scale(self) -> None:
        style = self.style_var.get()
        if style == "copy" or not self.sr_enabled.get():
            allowed = {2, 3, 4}
        else:
            allowed = set(self._style_scales.get(style, set()))
        self.scale_segment.refresh(allowed)

    def _paint_scale_mode(self, *_args) -> None:
        if not self.winfo_exists() or not hasattr(self, "resolution_menu"):
            return
        self.resolution_menu.set_open(self.scale_mode_var.get() == "resolution")
        self._refresh_resolution()

    def _on_scale(self) -> None:
        self._paint_scale()
        self._refresh_resolution()

    def _select_model(self, label: str) -> None:
        for style, text in self._model_choices:
            if text == label:
                self.style_var.set(style)
                break
        self.model_help.configure(text=MODEL_HELP.get(self.style_var.get(), ""))
        self._paint_scale()
        self._refresh_resolution()

    def _on_high_quality(self) -> None:
        if self.high_quality_var.get():
            self.fast_var.set(False)
            self.export_quality_var.set("High")
        elif self.export_quality_var.get() == "High" and not self.fast_var.get():
            self.export_quality_var.set("Medium")

    def _on_fast(self) -> None:
        if self.fast_var.get():
            self.high_quality_var.set(False)
            self.export_quality_var.set("Fast")
        elif self.export_quality_var.get() == "Fast" and not self.high_quality_var.get():
            self.export_quality_var.set("Medium")

    def _on_export_quality(self, _value=None) -> None:
        level = self.export_quality_var.get()
        if level == "High":
            self.high_quality_var.set(True)
            self.fast_var.set(False)
        elif level == "Fast":
            self.fast_var.set(True)
            self.high_quality_var.set(False)
        else:
            self.high_quality_var.set(False)
            self.fast_var.set(False)

    def _resolution_size(self) -> tuple[int, int]:
        label = self.resolution_var.get()
        for name, width, height in RESOLUTIONS:
            if name == label:
                return width, height
        return 1920, 1080

    def _refresh_resolution(self, *_args) -> None:
        if not self.winfo_exists():
            return
        info = self.source_info
        if not info:
            self.stage_caption.configure(text="")
            return
        width, height = int(info["width"]), int(info["height"])
        from xraienhance.super_resolution import MODEL_IDS, SuperResolutionSettings, build_plan

        model = self.style_var.get()
        target_w, target_h = self._resolution_size()
        settings = SuperResolutionSettings(
            enabled=bool(self.sr_enabled.get()) and model != "copy",
            model_id=model if model in MODEL_IDS else "detail",
            high_quality=bool(self.high_quality_var.get()),
            fast=bool(self.fast_var.get()),
            mode="resolution" if self.scale_mode_var.get() == "resolution" else "scale",
            scale=int(self.scale_var.get()) if int(self.scale_var.get()) in (2, 3, 4) else 2,
            target_width=target_w,
            target_height=target_h,
            keep_original_color=bool(self.keep_color_var.get()),
            deinterlace=DEINTERLACE_VALUES.get(self.deinterlace_var.get(), "auto"),
            gpu_index=self._gpu_by_label.get(self.gpu_var.get()),
        )
        plan = build_plan(settings, width, height)
        text = (
            f"Original {width} × {height}\n"
            f"{resolution_caption(plan.output_width, plan.output_height)} · network {plan.network_scale}x"
        )
        self.stage_caption.configure(text=text)

    def _revert(self) -> None:
        labels = dict(self._model_choices)
        style = "detail" if "detail" in labels else self._model_choices[0][0]
        self.sr_enabled.set(True)
        self.style_var.set(style)
        self.model_label.set(labels[style])
        self.high_quality_var.set(True)
        self.fast_var.set(False)
        self.scale_var.set(2)
        self.scale_mode_var.set("resolution")
        self.resolution_var.set("1080P (1920 X 1080)")
        self.keep_color_var.set(False)
        self.export_quality_var.set("High")
        self.model_help.configure(text=MODEL_HELP.get(style, ""))
        self._paint_sr_badge()
        self._paint_scale()
        self._paint_scale_mode()
        path = self._current_path()
        if path is not None:
            self._load_poster(path)
        self.write("Reverted super resolution settings.")

    def _crop_ratio(self):
        try:
            value = float(str(self.crop_ratio_var.get()).strip())
        except ValueError:
            return None
        if not 0 <= value <= 100:
            return None
        if value.is_integer():
            return int(value)
        return value

    def _build_job(self, source: Path) -> dict:
        style = self.style_var.get()
        scale = int(self.scale_var.get())
        target_w, target_h = self._resolution_size()
        quality = QUALITY_FROM_LABEL.get(self.export_quality_var.get(), "high")
        codec = self.video_codec_var.get()
        gpu = self.gpu_var.get()
        encoder = encoder_for(codec, gpu)
        extension = self.format_var.get().lower()
        folder = Path(self.output_dir_var.get().strip() or str(default_output_dir()))
        audio = "aac" if self.audio_codec_var.get() == "AAC" else "passthrough"
        trim_start, trim_end = self._range_for(source)
        return {
            "input": str(source),
            "output": str(folder / f"{source.stem}-xrai.{extension}"),
            "tile": 768,
            "scale": scale,
            "encoder": encoder,
            "backend": "auto",
            "openvino_device": "CPU",
            "style": style,
            "quality": quality,
            "gpu": gpu,
            "gpu_index": self._gpu_by_label.get(gpu),
            "deinterlace": DEINTERLACE_VALUES.get(self.deinterlace_var.get(), "auto"),
            "super_resolution": {
                "enabled": bool(self.sr_enabled.get()),
                "style": style,
                "model": None,
                "high_quality": bool(self.high_quality_var.get()),
                "fast": bool(self.fast_var.get()),
                "scale_mode": self.scale_mode_var.get(),
                "scale": scale,
                "target_width": target_w,
                "target_height": target_h,
                "keep_original_color": bool(self.keep_color_var.get()),
            },
            "interpolate": {
                "enabled": bool(self.fi_enabled.get()),
                "factor": int(self.fi_factor.get()),
                "slow_motion": bool(self.slow_motion_var.get()),
                "skip_scene_changes": bool(self.skip_scene_var.get()),
            },
            "stabilize": {
                "enabled": bool(self.stab_enabled.get()),
                "mode": self.stab_mode_var.get(),
                "preset": self.stab_preset_var.get(),
                "border_color": self.border_var.get(),
                "crop_type": self.crop_type_var.get(),
                "crop_ratio": self._crop_ratio(),
                "analysis_path": self.analysis_path,
            },
            "export": {
                "video_codec": codec,
                "audio": audio,
                "format": extension,
                "quality": quality,
                "gop": int(str(self.gop_var.get()).strip() or "30"),
                "folder": str(folder),
            },
            # Per-clip in/out for this app: the user asked to adjust length. A full-file range skips the extra trim encode.
            "trim": {"start": float(trim_start), "end": float(trim_end)},
        }

    def _row_blocked(self) -> str | None:
        if not self.sr_enabled.get() or self.style_var.get() == "copy":
            return None
        allowed = self._style_scales.get(self.style_var.get(), set())
        scale = int(self.scale_var.get())
        if scale in allowed:
            return None
        label = dict(self._model_choices).get(self.style_var.get(), self.style_var.get())
        choices = ", ".join(f"{item}x" for item in sorted(allowed) if item in {2, 3, 4}) or "no 2x/3x/4x model"
        return f"{label} can run at {choices}."

    def _current_path(self) -> Path | None:
        if not self.clips:
            return None
        return self.clips[self.clip_index]

    def _add_video(self) -> None:
        path = filedialog.askopenfilename(
            title="Add video",
            filetypes=VIDEO_FILETYPES,
        )
        if path:
            self._add_path(Path(path))

    def _add_path(self, path: Path) -> None:
        if path in self.clips:
            self._select_clip(self.clips.index(path))
            return
        self.clips.append(path)
        self._select_clip(len(self.clips) - 1)

    def _select_clip(self, index: int) -> None:
        chosen = self.clips[index]
        if self._current_path() not in (None, chosen):
            self._remember_clip_playhead()
        self._stop_playback()
        self.clip_index = index
        path = self.clips[index]
        self.input_var.set(str(path))
        try:
            self.source_info = probe(path)
        except Exception as exc:
            self.source_info = None
            self.write(str(exc))
        self._apply_clip_range(path)
        self._poster_image = None
        self._frame_item = None
        self._refresh_resolution()
        self._rebuild_strip()
        self._paint_apply_all()
        self._refresh_time_labels()
        self._redraw_timeline()
        self._redraw_stage()
        self._request_frame()

    def _shift_clip(self, delta: int) -> None:
        if len(self.clips) < 2:
            return
        self._select_clip((self.clip_index + delta) % len(self.clips))

    def _rebuild_strip(self) -> None:
        for child in self.strip.winfo_children():
            child.destroy()
        if not self.clips:
            tk.Label(self.strip, text="No video yet", bg="#141416", fg=DIM, font=("Tahoma", 9)).pack(side="left", pady=16)
            self.prev_button.configure(state="disabled")
            self.next_button.configure(state="disabled")
            return
        self.prev_button.configure(state="normal" if len(self.clips) > 1 else "disabled")
        self.next_button.configure(state="normal" if len(self.clips) > 1 else "disabled")
        for index, path in enumerate(self.clips):
            selected = index == self.clip_index
            tk.Button(
                self.strip,
                text=path.name,
                command=lambda item=index: self._select_clip(item),
                bg=BUTTON_ON if selected else FIELD,
                fg=TEXT,
                relief="flat",
                font=("Tahoma", 8),
                padx=8,
                pady=4,
            ).pack(side="left", padx=2)

    def _paint_apply_all(self) -> None:
        if len(self.clips) >= 2:
            self.apply_all_button.configure(state="normal", bg=BUTTON, fg=TEXT)
        else:
            self.apply_all = False
            self.apply_all_button.configure(state="disabled", text="Apply to All", bg="#3a3a3c", fg=DIM)

    def _apply_to_all(self) -> None:
        if len(self.clips) < 2:
            return
        self.apply_all = True
        self.apply_all_button.configure(text="Applied to all")
        self.write(f"Apply to All: RUN will process {len(self.clips)} clips with these settings.")

    def _load_poster(self, source: Path) -> None:
        if self._current_path() != source:
            return
        self._request_frame()

    def _browse_folder(self) -> None:
        path = filedialog.askdirectory(initialdir=self.output_dir_var.get() or str(Path.home()))
        if path:
            self.output_dir_var.set(path)

    def _open_folder(self) -> None:
        folder = Path(self.output_dir_var.get().strip() or str(default_output_dir()))
        folder.mkdir(parents=True, exist_ok=True)
        self.output_dir_var.set(str(folder))
        os.startfile(folder)  # noqa: S606 - Windows shell open of the user's export folder

    def _analyze(self) -> None:
        source = self._current_path()
        if source is None:
            self.write("Open a video before Analyze.")
            return
        module = _load_stage("xraienhance.stabilization")
        if isinstance(module, Exception) or not hasattr(module, "analyze"):
            detail = module if isinstance(module, Exception) else "analyze() is missing"
            self.write(f"stabilization analyze skipped: {detail}")
            return
        ratio = self._crop_ratio()
        if ratio is None:
            self.write("Crop Ratio must be a number from 0 to 100.")
            return
        self.write("Stabilization: analyze started.")
        threading.Thread(target=self._analyze_thread, args=(str(source),), daemon=True).start()

    def _analyze_thread(self, source: str) -> None:
        module = _load_stage("xraienhance.stabilization")
        mode = self.stab_mode_var.get()
        preset = self.stab_preset_var.get()
        progress = lambda payload=None, **kwargs: self._after_progress(payload, kwargs)
        try:
            try:
                result = module.analyze(source, mode=mode, preset=preset, progress_cb=progress)
            except TypeError:
                result = module.analyze(source, mode=mode, preset=preset)
        except Exception as exc:
            self._after_log(f"stabilization analyze failed: {exc}")
            return
        path = _analysis_file(result)
        if path:
            self.after(0, lambda saved=path: self._store_analysis(saved))
        else:
            self._after_log("Stabilization analysis finished.")

    def _after_progress(self, payload, kwargs) -> None:
        if payload is None and kwargs:
            payload = kwargs
        if isinstance(payload, (int, float)) and not isinstance(payload, bool):
            percent = max(0, min(100, int(float(payload) * 100)))
            if percent % 25 == 0:
                self._after_log(f"stabilization analyze {percent}%.")
            return
        self._after_log(payload)

    def _store_analysis(self, path: str) -> None:
        self.analysis_path = path
        self.write(f"Stabilization analysis saved: {path}")

    def _after_log(self, payload) -> None:
        if isinstance(payload, dict):
            text = str(payload.get("message") or payload)
        else:
            text = str(payload)
        self.after(0, lambda line=text: self.write(line))

    def write(self, line: str) -> None:
        self.log.insert("end", line + "\n")
        self.log.see("end")

    def _show_worker_line(self, line: str) -> None:
        text = line.strip()
        if not text:
            return
        try:
            event = json.loads(text)
        except json.JSONDecodeError:
            self.write(text)
            return
        message = event.get("message")
        if message:
            self.write(str(message))
            return
        name = event.get("event")
        if name == "open" and event.get("out_width"):
            self.write(
                f"Open {event.get('width')}x{event.get('height')} -> {event.get('out_width')}x{event.get('out_height')} "
                f"encoder {event.get('encoder')} quality {event.get('quality')} GOP {event.get('gop')}."
            )
        elif name == "open":
            detail = ", ".join(f"{key}={value}" for key, value in event.items() if key != "event")
            self.write(f"Open {detail}")
        elif name == "frame":
            self.write(f"frame {event.get('index')} ({event.get('backend')})")
        elif name == "done":
            self.write(
                f"Done {event.get('output')} ({event.get('frames')} frames, {event.get('encoder')}, audio {event.get('audio')})."
            )
        elif name == "error":
            self.write(f"Error: {event.get('message')}")
        elif name == "decoded":
            return
        else:
            self.write(text)

    def _on_run(self, _event=None) -> None:
        if self.process is not None or self._queue or self._holding_slot or self._wait_after:
            self.stop()
        else:
            self.start()

    def start(self) -> None:
        if self.process is not None:
            return
        if not self.clips:
            self.write("Add a video first.")
            return
        blocked = self._row_blocked()
        if blocked:
            self.write(blocked)
            return
        try:
            gop = int(str(self.gop_var.get()).strip())
        except ValueError:
            self.write("GOP must be a whole number.")
            return
        if not 1 <= gop <= 1000:
            self.write("GOP must be from 1 to 1000.")
            return
        if self._crop_ratio() is None:
            self.write("Crop Ratio must be a number from 0 to 100.")
            return
        self.gop_var.set(str(gop))
        if self.apply_all and len(self.clips) > 1:
            self._queue = list(self.clips)
            self.write(f"RUN will process {len(self._queue)} clips.")
        else:
            current = self._current_path()
            if current is None:
                self.write("Add a video first.")
                return
            self._queue = [current]
        self._set_running(True)
        self._start_next()

    def _start_next(self) -> None:
        self._wait_after = None
        if not self._queue:
            self._announced_wait = False
            self._release_slot()
            self._set_running(False)
            self.apply_all = False
            self.apply_all_button.configure(text="Apply to All")
            self._paint_apply_all()
            return
        if not self._holding_slot:
            if not enhance_slot.try_acquire("ui"):
                if not self._announced_wait:
                    self._announced_wait = True
                    self.write("Waiting for a website enhance to finish.")
                self._wait_after = self.after(400, self._start_next)
                return
            self._holding_slot = True
            self._announced_wait = False
        source = self._queue.pop(0)
        folder = Path(self.output_dir_var.get().strip() or str(default_output_dir()))
        folder.mkdir(parents=True, exist_ok=True)
        job = self._build_job(source)
        self.job_path.write_text(json.dumps(job, indent=2), encoding="utf-8")
        self.write(f"Output {job['output']}")
        self.write(f"GPU {job['gpu']} (adapter {job.get('gpu_index')}) selects {job['encoder']}.")
        command = [sys.executable, "-m", "xraienhance", "--job", str(self.job_path)]
        self.write(" ".join(command))
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            self.process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                cwd=str(Path(__file__).resolve().parents[1]),
                creationflags=flags,
            )
        except OSError as exc:
            self.write(f"Could not start the enhance worker: {exc}")
            self._queue.clear()
            self._release_slot()
            self._set_running(False)
            return
        self.after(100, self.poll)

    def poll(self) -> None:
        process = self.process
        if process is None or process.stderr is None:
            return
        line = process.stderr.readline()
        if line:
            self._show_worker_line(line)
        if process.poll() is None:
            self.after(100, self.poll)
            return
        rest = process.stderr.read()
        if rest:
            for extra in rest.splitlines():
                self._show_worker_line(extra)
        self.write(f"worker exited {process.returncode}")
        failed = process.returncode not in (0, None)
        self.process = None
        if failed:
            self._queue.clear()
        if self._queue:
            self._start_next()
            return
        self._release_slot()
        self._set_running(False)
        self.apply_all = False
        self.apply_all_button.configure(text="Apply to All")
        self._paint_apply_all()

    def _set_running(self, running: bool) -> None:
        self._paint_run(running)

    def stop(self) -> None:
        self._queue.clear()
        self._announced_wait = False
        if self._wait_after:
            try:
                self.after_cancel(self._wait_after)
            except tk.TclError:
                pass
            self._wait_after = None
        if self.process is not None:
            self.process.terminate()
        else:
            self._release_slot()
        self._stop_playback()
        if self.process is None:
            try:
                self._set_running(False)
            except tk.TclError:
                pass

    def _release_slot(self) -> None:
        if self._holding_slot:
            self._holding_slot = False
            enhance_slot.release("ui")

    def _join_local_process(self) -> None:
        process = self.process
        if process is None:
            return
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                return

    def destroy(self) -> None:
        if self._closing:
            return
        self._closing = True
        try:
            self.stop()
            self._join_local_process()
        finally:
            try:
                self._stop_website_jobs()
            finally:
                super().destroy()


def main() -> None:
    App().mainloop()


if __name__ == "__main__":
    main()
