"""Super-resolution, deinterlace, and GPU settings.

Option names come from the Winxvideo AI install's UI strings. The models are
the open-weight files already listed in models/catalog.json. This module does
not load or vendor any weights from that product.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass

from xraienhance.catalog import resolve_named
from xraienhance.contracts import QUALITY_FAST, QUALITY_HIGH, QUALITY_MEDIUM

# aiproc.exe and Winxvideo AI.exe both contain this exact avfilter graph.
# mode=0 keeps one frame per frame. parity=auto. deint=0 deinterlaces every
# frame that enters the filter. It sits on DeinterlaceFilterTool, which is a
# separate graph from DgScaleFilterTool (scale=%d:%d) and from super-resolution.
YADIF = "yadif=mode=0:parity=auto:deint=0"

# "Off" and "Auto" are labels on DgCommonParamWidget next to "Deinterlacing".
# No separate "Force" label was in that string table. force always inserts the
# one observed yadif graph. auto inserts it only when the stream is interlaced.
DEINTERLACE_MODES = ("off", "auto", "force")
INTERLACED_FIELD_ORDERS = frozenset({"tt", "bb", "tb", "bt"})

RESOLUTION_PRESETS: tuple[tuple[str, int, int], ...] = (
    ("480P", 720, 480),
    ("720P", 1280, 720),
    ("1080P", 1920, 1080),
    ("2K", 2560, 1440),
    ("4K", 3840, 2160),
)
PRESET_BY_NAME = {name: (width, height) for name, width, height in RESOLUTION_PRESETS}
DEFAULT_PRESET = "1080P"

# Clear names for the open models. maps_from is the product label this id stands in for.
MODELS: tuple[dict, ...] = (
    {
        "id": "detail",
        "label": "Detail GAN",
        "maps_from": "Gen Detail v3",
        "description": (
            "GAN detail model. More sharpness, deblur, and denoise. "
            "High Quality uses Real-ESRGAN x2plus or x4plus. "
            "Fast Mode at 4x uses the lighter realesr-general-x4v3 network."
        ),
    },
    {
        "id": "smooth",
        "label": "Smooth denoise",
        "maps_from": "Real Smooth v3",
        "description": (
            "Denoise-first model. High Quality uses Real-ESRGAN WDN x4v3 or SCUNet PSNR. "
            "The product text calls the matching control a diffusion model. This stack does not."
        ),
    },
    {
        "id": "anime",
        "label": "Anime",
        "maps_from": "Anime",
        "description": "Anime video model (realesr-animevideov3). 2x and 3x resize a 4x result.",
    },
    {
        "id": "general",
        "label": "General fast",
        "maps_from": "Fast Mode model variant",
        "description": "Lighter general 4x network, realesr-general-x4v3. Also used when Fast Mode is on at 4x.",
    },
)
MODEL_IDS = tuple(item["id"] for item in MODELS)
_NVIDIA = 0x10DE
_AMD = 0x1002
_INTEL = 0x8086
_DXGI_SOFTWARE = 2


def list_models() -> list[dict]:
    """Runnable super-resolution choices. Each dict has id, label, maps_from, description."""
    return [dict(item) for item in MODELS]


def deinterlace_filter(mode: str, field_order: str | None) -> str | None:
    """FFmpeg filter inserted before any upscale. None means the graph is skipped."""
    name = (mode or "off").strip().lower()
    if name not in DEINTERLACE_MODES:
        raise ValueError(f"deinterlace must be one of {DEINTERLACE_MODES}")
    if name == "off":
        return None
    if name == "auto":
        order = (field_order or "").strip().lower()
        if order not in INTERLACED_FIELD_ORDERS:
            return None
        return YADIF
    return YADIF


def deinterlace_vf(mode: str, field_order: str | None, width: int, height: int) -> tuple[str | None, int, int]:
    """Filter string and the RGB size decode will emit.

    yadif wants even dimensions. An odd frame is padded, filtered, then cropped
    back, so the decoded size stays the source size. The filter is still ahead
    of any later scale.
    """
    filt = deinterlace_filter(mode, field_order)
    if filt is None:
        return None, width, height
    even_w = width + (width % 2)
    even_h = height + (height % 2)
    if (even_w, even_h) == (width, height):
        return filt, width, height
    return f"pad={even_w}:{even_h},{filt},crop={width}:{height}", width, height


@dataclass
class SuperResolutionSettings:
    """Controls the super-resolution panel. scale and target are both stored.

    ``mode`` picks which one is used. ``resolution`` fits the preset.
    ``scale`` multiplies width and height by 2, 3, or 4.
    """

    enabled: bool = True
    model_id: str = "detail"
    high_quality: bool = True
    fast: bool = False
    mode: str = "resolution"
    scale: int = 2
    target_width: int = 1920
    target_height: int = 1080
    keep_original_color: bool = False
    deinterlace: str = "auto"
    gpu_index: int | None = None

    def __post_init__(self) -> None:
        self.mode = str(self.mode).strip().lower()
        if self.mode not in ("resolution", "scale"):
            raise ValueError("mode must be 'resolution' or 'scale'")
        self.scale = int(self.scale)
        if self.scale not in (1, 2, 3, 4):
            raise ValueError("scale must be 1, 2, 3, or 4")
        self.model_id = str(self.model_id)
        if self.model_id not in MODEL_IDS:
            raise ValueError(f"model_id must be one of {MODEL_IDS}")
        self.deinterlace = str(self.deinterlace).strip().lower()
        if self.deinterlace not in DEINTERLACE_MODES:
            raise ValueError(f"deinterlace must be one of {DEINTERLACE_MODES}")
        self.target_width = int(self.target_width)
        self.target_height = int(self.target_height)
        if self.target_width < 2 or self.target_height < 2:
            raise ValueError("target resolution must be at least 2x2")
        self.enabled = bool(self.enabled)
        self.high_quality = bool(self.high_quality)
        self.fast = bool(self.fast)
        self.keep_original_color = bool(self.keep_original_color)
        if self.gpu_index is not None:
            self.gpu_index = int(self.gpu_index)

    def revert_defaults(self) -> None:
        """Reset every super-resolution field to the panel defaults."""
        fresh = SuperResolutionSettings()
        self.__dict__.update(fresh.__dict__)

    def to_dict(self) -> dict:
        return {
            "enabled": self.enabled,
            "model_id": self.model_id,
            "high_quality": self.high_quality,
            "fast": self.fast,
            "mode": self.mode,
            "scale": self.scale,
            "target_width": self.target_width,
            "target_height": self.target_height,
            "keep_original_color": self.keep_original_color,
            "deinterlace": self.deinterlace,
            "gpu_index": self.gpu_index,
        }

    @classmethod
    def from_dict(cls, payload: dict) -> SuperResolutionSettings:
        known = {key: payload[key] for key in cls.__dataclass_fields__ if key in payload}
        return cls(**known)


@dataclass(frozen=True)
class SuperResPlan:
    """Resolved knobs. model_file is a project-relative open-weight path, or None."""

    enabled: bool
    model_id: str
    model_file: str | None
    network_scale: int
    output_width: int
    output_height: int
    content_width: int
    content_height: int
    tile: int
    overlap: int
    denoise_strength: float
    denoise_file: str | None
    fp16: bool
    quality: str
    keep_original_color: bool
    deinterlace: str
    gpu_index: int | None
    mode: str
    scale: int | None
    target_width: int | None
    target_height: int | None

    def describe(self) -> str:
        precision = "tf32-or-fp32" if self.fp16 else "fp32"
        model = self.model_file or "no model"
        return (
            f"{self.mode} {self.output_width}x{self.output_height} "
            f"network {self.network_scale}x tile {self.tile} overlap {self.overlap} "
            f"denoise {self.denoise_strength:.2f} {precision} {model}"
        )


def _quality_tile(settings: SuperResolutionSettings) -> tuple[str, int, int, float, bool]:
    """Encoder quality, tile, overlap, denoise strength, fp16 request.

    High Quality and Fast are independent checkboxes. Each one changes a real
    knob: tile size, overlap, denoise strength, the 4x model file, fp16/TF32,
    and the encoder preset.
    """
    if settings.high_quality and settings.fast:
        quality, tile, overlap, fp16 = QUALITY_HIGH, 768, 16, True
    elif settings.high_quality:
        quality, tile, overlap, fp16 = QUALITY_HIGH, 512, 32, False
    elif settings.fast:
        quality, tile, overlap, fp16 = QUALITY_FAST, 1024, 8, True
    else:
        quality, tile, overlap, fp16 = QUALITY_MEDIUM, 768, 16, False
    denoise = 0.35 if settings.high_quality else 0.0
    if not settings.enabled:
        denoise = 0.0
    return quality, tile, overlap, denoise, fp16


def _fit_content(src_w: int, src_h: int, target_w: int, target_h: int) -> tuple[int, int]:
    ratio = min(target_w / src_w, target_h / src_h)
    content_w = min(target_w, max(1, int(round(src_w * ratio))))
    content_h = min(target_h, max(1, int(round(src_h * ratio))))
    return content_w, content_h


def _network_choice(model_id: str, enlarge: float, fast: bool) -> tuple[str, int, int]:
    """Return catalog id, catalog scale, and the scale the network emits.

    There is no runnable 3x ONNX file. A 3x request runs a 4x network and the
    frame is resized to 3x afterwards. Fast Mode at 4x swaps in the lighter
    general network when that file is the fast variant of detail or smooth.
    """
    if model_id == "anime":
        return "anime", 4, 4
    if model_id == "general":
        return "general", 4, 4
    if enlarge <= 1.01:
        if model_id == "smooth":
            return "smooth", 1, 1
        return "detail", 1, 1
    if model_id == "smooth":
        if fast:
            return "general", 4, 4
        return "smooth", 4, 4
    if enlarge <= 2.0 and not fast:
        return "detail", 2, 2
    if enlarge <= 2.0 and fast:
        return "detail", 2, 2
    if fast:
        return "general", 4, 4
    return "detail", 4, 4


def build_plan(settings: SuperResolutionSettings, src_width: int, src_height: int) -> SuperResPlan:
    if src_width < 1 or src_height < 1:
        raise ValueError("source size must be positive")
    quality, tile, overlap, denoise, fp16 = _quality_tile(settings)
    if settings.mode == "scale":
        content_w = src_width * settings.scale
        content_h = src_height * settings.scale
        output_w, output_h = content_w, content_h
        enlarge = float(settings.scale)
        active_scale: int | None = settings.scale
        target_w: int | None = None
        target_h: int | None = None
    else:
        content_w, content_h = _fit_content(src_width, src_height, settings.target_width, settings.target_height)
        output_w, output_h = settings.target_width, settings.target_height
        enlarge = content_w / src_width
        active_scale = None
        target_w, target_h = settings.target_width, settings.target_height

    model_file: str | None = None
    denoise_file: str | None = None
    network_scale = 1
    if settings.enabled:
        catalog_id, catalog_scale, network_scale = _network_choice(settings.model_id, enlarge, settings.fast)
        model_file = _relative(resolve_named(catalog_id, catalog_scale))
        if denoise > 0 and network_scale != 1:
            denoise_id = "smooth" if settings.model_id == "smooth" else "detail"
            denoise_file = _relative(resolve_named(denoise_id, 1))
        if network_scale == 1 and denoise > 0:
            denoise_file = None
    return SuperResPlan(
        enabled=settings.enabled,
        model_id=settings.model_id,
        model_file=model_file,
        network_scale=network_scale if settings.enabled else 1,
        output_width=output_w,
        output_height=output_h,
        content_width=content_w,
        content_height=content_h,
        tile=tile,
        overlap=overlap,
        denoise_strength=denoise,
        denoise_file=denoise_file,
        fp16=fp16,
        quality=quality,
        keep_original_color=settings.keep_original_color,
        deinterlace=settings.deinterlace,
        gpu_index=settings.gpu_index,
        mode=settings.mode,
        scale=active_scale,
        target_width=target_w,
        target_height=target_h,
    )


def _relative(path) -> str:
    from xraienhance.catalog import project_root

    resolved = path.resolve()
    root = project_root()
    try:
        return resolved.relative_to(root).as_posix()
    except ValueError:
        return str(resolved)


def resize_rgb(rgb: bytes, src_w: int, src_h: int, dst_w: int, dst_h: int) -> bytes:
    """Bilinear resize of packed RGB24."""
    if src_w < 1 or src_h < 1 or dst_w < 1 or dst_h < 1:
        raise ValueError("resize size must be positive")
    if len(rgb) < src_w * src_h * 3:
        raise ValueError("RGB buffer is shorter than width*height*3")
    if (src_w, src_h) == (dst_w, dst_h):
        return rgb[: src_w * src_h * 3]
    import numpy as np

    image = np.frombuffer(rgb, dtype=np.uint8, count=src_w * src_h * 3).reshape(src_h, src_w, 3).astype(np.float32)
    ys = np.linspace(0, src_h - 1, dst_h)
    xs = np.linspace(0, src_w - 1, dst_w)
    y0 = np.floor(ys).astype(np.int32)
    x0 = np.floor(xs).astype(np.int32)
    y1 = np.clip(y0 + 1, 0, src_h - 1)
    x1 = np.clip(x0 + 1, 0, src_w - 1)
    wy = (ys - y0).astype(np.float32).reshape(dst_h, 1, 1)
    wx = (xs - x0).astype(np.float32).reshape(1, dst_w, 1)
    top = image[y0][:, x0] * (1.0 - wx) + image[y0][:, x1] * wx
    bot = image[y1][:, x0] * (1.0 - wx) + image[y1][:, x1] * wx
    out = top * (1.0 - wy) + bot * wy
    return np.clip(np.rint(out), 0, 255).astype(np.uint8).tobytes()


def pad_rgb(rgb: bytes, src_w: int, src_h: int, dst_w: int, dst_h: int) -> bytes:
    """Center the frame on a black canvas of the preset size."""
    if (src_w, src_h) == (dst_w, dst_h):
        return rgb[: src_w * src_h * 3]
    if src_w > dst_w or src_h > dst_h:
        raise ValueError("pad target is smaller than the frame")
    import numpy as np

    image = np.frombuffer(rgb, dtype=np.uint8, count=src_w * src_h * 3).reshape(src_h, src_w, 3)
    canvas = np.zeros((dst_h, dst_w, 3), dtype=np.uint8)
    y = (dst_h - src_h) // 2
    x = (dst_w - src_w) // 2
    canvas[y : y + src_h, x : x + src_w] = image
    return canvas.tobytes()


def list_gpus() -> list[dict]:
    """Video adapters plus a CPU entry.

    ``index`` is the DXGI adapter index DirectML and CUDA use as device_id.
    CPU is -1. Exactly one entry has ``default`` true: the NVIDIA adapter with
    the most dedicated memory, otherwise the largest hardware GPU, otherwise CPU.
    Names come from the machine. Nothing is hardcoded to one card.
    If DXGI lists the same card more than once, the first index is kept.
    """
    devices = _dxgi_adapters()
    if not devices:
        devices = _wmi_adapters()
    devices = _unique_adapters(devices)
    devices.append(
        {
            "index": -1,
            "name": "CPU",
            "vendor": "cpu",
            "kind": "cpu",
            "default": False,
            "dedicated_bytes": 0,
        }
    )
    _mark_default(devices)
    return devices


def settings_from_job(job: dict) -> SuperResolutionSettings:
    """Read the worker job. Accepts this module's keys and the UI job shape.

    The UI stores ``scale_mode`` as ``resolution`` or ``enhance``, ``style``
    as the model id, and ``gpu`` as a device name. ``enhance`` is scale mode.
    """
    raw = job.get("super_resolution")
    if not isinstance(raw, dict):
        raw = {}
    mode = str(raw.get("mode") or raw.get("scale_mode") or "scale").strip().lower()
    if mode in {"enhance", "enhance_video", "scale"}:
        mode = "scale"
    elif mode != "resolution":
        mode = "scale"
    model_id = str(raw.get("model_id") or raw.get("style") or job.get("style") or "detail")
    enabled = bool(raw.get("enabled", model_id not in {"", "copy"}))
    if model_id in {"", "copy"} or model_id not in MODEL_IDS:
        if model_id not in MODEL_IDS:
            model_id = "detail"
        if raw.get("style") == "copy" or job.get("style") == "copy":
            enabled = False
    scale = int(raw.get("scale") or job.get("scale") or 2)
    if scale not in (1, 2, 3, 4):
        scale = 2
    target_w = int(raw.get("target_width") or 1920)
    target_h = int(raw.get("target_height") or 1080)
    gpu_index = raw.get("gpu_index", job.get("gpu_index"))
    if gpu_index is None and job.get("gpu"):
        gpu_index = gpu_index_for_name(str(job["gpu"]))
    if "high_quality" in raw or "fast" in raw:
        high_quality = bool(raw.get("high_quality"))
        fast = bool(raw.get("fast"))
    else:
        quality = str(job.get("quality") or "high").lower()
        high_quality = quality == "high"
        fast = quality == "fast"
    return SuperResolutionSettings(
        enabled=enabled,
        model_id=model_id,
        high_quality=high_quality,
        fast=fast,
        mode=mode,
        scale=scale,
        target_width=target_w,
        target_height=target_h,
        keep_original_color=bool(raw.get("keep_original_color")),
        deinterlace=_normalize_deinterlace(job.get("deinterlace") or raw.get("deinterlace") or "auto"),
        gpu_index=None if gpu_index is None else int(gpu_index),
    )


def _normalize_deinterlace(mode: object) -> str:
    name = str(mode or "auto").strip().lower()
    if name == "yadif":
        return "force"
    if name in DEINTERLACE_MODES:
        return name
    return "auto"


def gpu_index_for_name(name: str) -> int | None:
    """Match a dropdown label to a DXGI index. CPU is -1. Unknown names are None."""
    text = name.strip().lower()
    if not text:
        return None
    if text == "cpu" or text.startswith("cpu "):
        return -1
    for device in list_gpus():
        label = device["name"].strip().lower()
        if text == label or text.startswith(label + " #"):
            return int(device["index"])
    return None


def default_gpu_index() -> int:
    for device in list_gpus():
        if device["default"]:
            return int(device["index"])
    return -1


def _unique_adapters(devices: list[dict]) -> list[dict]:
    """Keep the first DXGI index when a driver lists one card more than once."""
    seen: set[tuple] = set()
    unique: list[dict] = []
    for device in devices:
        if device["kind"] == "gpu":
            key = (device["name"], device["vendor"], int(device["dedicated_bytes"]))
            if key in seen:
                continue
            seen.add(key)
        unique.append(device)
    return unique


def _mark_default(devices: list[dict]) -> None:
    hardware = [item for item in devices if item["kind"] == "gpu"]
    nvidia = [item for item in hardware if item["vendor"] == "nvidia"]
    pool = nvidia or hardware
    if pool:
        chosen = max(pool, key=lambda item: int(item["dedicated_bytes"]))
    else:
        chosen = next(item for item in devices if item["kind"] == "cpu")
    for item in devices:
        item["default"] = item is chosen


def _vendor(vendor_id: int) -> str:
    if vendor_id == _NVIDIA:
        return "nvidia"
    if vendor_id == _AMD:
        return "amd"
    if vendor_id == _INTEL:
        return "intel"
    return "other"


class _LUID(ctypes.Structure):
    _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]


class _DXGI_ADAPTER_DESC1(ctypes.Structure):
    _fields_ = [
        ("Description", ctypes.c_wchar * 128),
        ("VendorId", wintypes.UINT),
        ("DeviceId", wintypes.UINT),
        ("SubSysId", wintypes.UINT),
        ("Revision", wintypes.UINT),
        ("DedicatedVideoMemory", ctypes.c_uint64),
        ("DedicatedSystemMemory", ctypes.c_uint64),
        ("SharedSystemMemory", ctypes.c_uint64),
        ("AdapterLuid", _LUID),
        ("Flags", wintypes.UINT),
    ]


def _com_vtable(interface: ctypes.c_void_p):
    """First pointer of a COM object is its vtable."""
    header = ctypes.cast(interface, ctypes.POINTER(ctypes.c_void_p))
    return ctypes.cast(header[0], ctypes.POINTER(ctypes.c_void_p))


def _dxgi_adapters() -> list[dict]:
    try:
        return _dxgi_adapters_unchecked()
    except (OSError, AttributeError, ValueError):
        return []


def _dxgi_adapters_unchecked() -> list[dict]:
    try:
        dxgi = ctypes.WinDLL("dxgi.dll")
    except OSError:
        return []
    guid = _guid(0x770AAE78, 0xF26F, 0x4DBA, (0xA8, 0x29, 0x25, 0x3C, 0x83, 0xD1, 0xB3, 0x87))
    factory = ctypes.c_void_p()
    create = dxgi.CreateDXGIFactory1
    create.argtypes = [ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)]
    create.restype = ctypes.c_long
    if create(ctypes.byref(guid), ctypes.byref(factory)) < 0 or not factory:
        return []
    release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)
    factory_vt = _com_vtable(factory)
    enum_adapters = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)
    )(factory_vt[12])
    devices: list[dict] = []
    try:
        index = 0
        while index < 16:
            adapter = ctypes.c_void_p()
            code = enum_adapters(factory, index, ctypes.byref(adapter))
            if code < 0 or not adapter:
                break
            adapter_vt = _com_vtable(adapter)
            try:
                get_desc = ctypes.WINFUNCTYPE(
                    ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(_DXGI_ADAPTER_DESC1)
                )(adapter_vt[10])
                desc = _DXGI_ADAPTER_DESC1()
                if get_desc(adapter, ctypes.byref(desc)) < 0:
                    break
                software = bool(int(desc.Flags) & _DXGI_SOFTWARE)
                name = str(desc.Description).strip("\x00 ").strip() or f"Adapter {index}"
                devices.append(
                    {
                        "index": index,
                        "name": name,
                        "vendor": "software" if software else _vendor(int(desc.VendorId)),
                        "kind": "software" if software else "gpu",
                        "default": False,
                        "dedicated_bytes": int(desc.DedicatedVideoMemory),
                    }
                )
            finally:
                release(adapter_vt[2])(adapter)
            index += 1
        return devices
    finally:
        release(factory_vt[2])(factory)


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    ]


def _guid(data1: int, data2: int, data3: int, data4: tuple[int, ...]) -> _GUID:
    return _GUID(data1, data2, data3, (ctypes.c_ubyte * 8)(*data4))


def _wmi_adapters() -> list[dict]:
    """Fallback names when DXGI cannot be loaded. Indexes follow the WMI order."""
    import json
    import subprocess

    script = (
        "Get-CimInstance Win32_VideoController | "
        "Select-Object Name, AdapterCompatibility, AdapterRAM | ConvertTo-Json -Compress"
    )
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-Command", script],
            capture_output=True,
            text=True,
            check=False,
            timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if result.returncode != 0 or not result.stdout.strip():
        return []
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError:
        return []
    rows = payload if isinstance(payload, list) else [payload]
    devices: list[dict] = []
    for index, row in enumerate(rows):
        name = str(row.get("Name") or f"Adapter {index}")
        compat = str(row.get("AdapterCompatibility") or "")
        vendor = "other"
        blob = f"{name} {compat}".lower()
        if "nvidia" in blob:
            vendor = "nvidia"
        elif "amd" in blob or "radeon" in blob or "advanced micro" in blob:
            vendor = "amd"
        elif "intel" in blob:
            vendor = "intel"
        ram = row.get("AdapterRAM")
        try:
            dedicated = int(ram) if ram is not None else 0
        except (TypeError, ValueError):
            dedicated = 0
        if dedicated < 0:
            dedicated = 0
        devices.append(
            {
                "index": index,
                "name": name,
                "vendor": vendor,
                "kind": "gpu",
                "default": False,
                "dedicated_bytes": dedicated,
            }
        )
    return devices
