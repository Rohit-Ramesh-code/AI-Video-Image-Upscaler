"""Video stabilization.

Two Pass is ffmpeg vidstabdetect, then vidstabtransform reading that file.
One Pass is a single ffmpeg deshake graph. Preset numbers are a clean-room
map onto those filters; see docs/features/stabilization.md.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Callable, Mapping, NamedTuple

from xraienhance.ffmpeg_io import FfmpegError, ffmpeg_path, ffprobe_path, probe

DEFAULT_MODE = "Two Pass (Recommended)"
DEFAULT_PRESET = "Best Stability"
DEFAULT_BORDER = "Default"
DEFAULT_CROP = "Dynamic (Auto)"
DEFAULT_CROP_RATIO = 10.0

# String-table order from the stabilizer form.
MODES = ("One Pass", "Two Pass (Recommended)")
PRESETS = ("Best Stability", "Fastest", "Balanced", "Minimum Crop")
# Default is the shown selection. Replicate then Reflect follow the border label.
BORDER_COLORS = ("Default", "Replicate", "Reflect")
# Nearby source-string order. The shown selection is Dynamic (Auto).
CROP_TYPES = ("Fixed (Auto)", "Dynamic (Auto)", "Customize")

# accuracy is always >= shakiness, which vidstabdetect requires.
_PRESETS: dict[str, dict[str, float | int | str]] = {
    "Best Stability": {
        "shakiness": 10,
        "accuracy": 15,
        "stepsize": 6,
        "smoothing": 48,
        "optalgo": "opt",
        "interpol": "bicubic",
        "maxangle": -1,
        "shift_fraction": 1.0,
        "deshake_blocksize": 4,
        "deshake_search": "exhaustive",
    },
    "Fastest": {
        "shakiness": 1,
        "accuracy": 1,
        "stepsize": 12,
        "smoothing": 6,
        "optalgo": "avg",
        "interpol": "linear",
        "maxangle": 0.2,
        "shift_fraction": 0.5,
        "deshake_blocksize": 16,
        "deshake_search": "less",
    },
    "Balanced": {
        "shakiness": 5,
        "accuracy": 9,
        "stepsize": 6,
        "smoothing": 15,
        "optalgo": "opt",
        "interpol": "bilinear",
        "maxangle": 0.5,
        "shift_fraction": 0.75,
        "deshake_blocksize": 8,
        "deshake_search": "exhaustive",
    },
    "Minimum Crop": {
        "shakiness": 4,
        "accuracy": 8,
        "stepsize": 6,
        "smoothing": 10,
        "optalgo": "gauss",
        "interpol": "bilinear",
        "maxangle": 0.05,
        "shift_fraction": 0.25,
        "deshake_blocksize": 8,
        "deshake_search": "exhaustive",
    },
}

_OPTZOOM = {
    "Fixed (Auto)": 1,
    "Dynamic (Auto)": 2,
    "Customize": 0,
}
_DESHAKE_EDGE = {
    "Default": "blank",
    "Replicate": "clamp",
    "Reflect": "mirror",
}
# vidstabtransform can fill black or keep the existing edge. It cannot mirror,
# so Two Pass Reflect uses the same black fill as Default.
_VIDSTAB_CROP = {
    "Default": "black",
    "Replicate": "keep",
    "Reflect": "black",
}

ProgressCb = Callable[[float], None]


class Analysis(NamedTuple):
    """First-pass transform file and the options used to write it."""

    path: Path
    mode: str
    preset: str


def ui_defaults() -> dict[str, object]:
    """Values the Stabilization section shows in the reference screenshot."""
    return {
        "section": "Stabilization",
        "enabled": False,
        "mode": DEFAULT_MODE,
        "preset": DEFAULT_PRESET,
        "border_color": DEFAULT_BORDER,
        "crop_type": DEFAULT_CROP,
        "crop_ratio": 10,
    }


def preset_params(preset: str) -> Mapping[str, float | int | str]:
    _choice(preset, PRESETS, "preset")
    return _PRESETS[preset]


def crop_shift_pixels(width: int, height: int, crop_ratio: float, fraction: float) -> int:
    """Pixels of shift vidstab may apply for this crop ratio and preset fraction.

    ``crop_ratio`` is a percent. 10 on a 1920×1080 frame with fraction 1 is 108.
    The result is clamped to vidstabtransform's maxshift range, 0 through 500.
    """
    ratio = _ratio(crop_ratio)
    if width <= 0 or height <= 0:
        raise ValueError("frame size must be positive")
    if fraction < 0:
        raise ValueError("shift fraction must be >= 0")
    span = min(int(width), int(height))
    pixels = int(round(span * (ratio / 100.0) * float(fraction)))
    return max(0, min(500, pixels))


def dynamic_zoom_speed(crop_ratio: float) -> float:
    """Percent of zoom change per frame. Crop ratio 10 is 0.25."""
    return _ratio(crop_ratio) / 40.0


def deshake_radius(crop_ratio: float, fraction: float) -> int:
    """deshake rx/ry.

    This ffmpeg build rejects a radius that is not a multiple of 16, even
    though the help text says any integer from 0 through 64. Crop ratio 10
    and fraction 1 stay on the filter default, 16. Any positive budget that
    would round to 0 is raised to 16.
    """
    ratio = _ratio(crop_ratio)
    if fraction < 0:
        raise ValueError("shift fraction must be >= 0")
    raw = 16.0 * (ratio / 10.0) * float(fraction)
    snapped = int(round(raw / 16.0)) * 16
    if ratio > 0 and snapped < 16:
        snapped = 16
    return max(0, min(64, snapped))


def transform_options(
    preset: str,
    crop_type: str,
    border_color: str,
    crop_ratio: float,
    width: int,
    height: int,
) -> dict[str, float | int | str]:
    """vidstabtransform arguments for one stabilize call."""
    params = preset_params(preset)
    _choice(crop_type, CROP_TYPES, "crop type")
    _choice(border_color, BORDER_COLORS, "border color")
    ratio = _ratio(crop_ratio)
    zoom = ratio if crop_type == "Customize" else 0.0
    return {
        "smoothing": int(params["smoothing"]),
        "optalgo": str(params["optalgo"]),
        "interpol": str(params["interpol"]),
        "maxangle": params["maxangle"],
        "maxshift": crop_shift_pixels(width, height, ratio, float(params["shift_fraction"])),
        "optzoom": _OPTZOOM[crop_type],
        "zoom": zoom,
        "zoomspeed": dynamic_zoom_speed(ratio),
        "crop": _VIDSTAB_CROP[border_color],
    }


def detect_filter(analysis_file: Path, preset: str) -> str:
    """Detect filter. ffmpeg must be started in ``analysis_file``'s directory.

    A drive-letter colon would be read as another filter option, so the
    graph carries only the file name.
    """
    params = preset_params(preset)
    return (
        "vidstabdetect="
        f"result={_vf_token(Path(analysis_file).name)}:"
        f"shakiness={int(params['shakiness'])}:"
        f"accuracy={int(params['accuracy'])}:"
        f"stepsize={int(params['stepsize'])}:"
        "fileformat=ascii"
    )


def transform_filter(
    analysis_file: Path,
    preset: str,
    border_color: str,
    crop_type: str,
    crop_ratio: float,
    width: int,
    height: int,
) -> str:
    options = transform_options(preset, crop_type, border_color, crop_ratio, width, height)
    graph = (
        "vidstabtransform="
        f"input={_vf_token(Path(analysis_file).name)}:"
        f"smoothing={options['smoothing']}:"
        f"optalgo={options['optalgo']}:"
        f"maxshift={options['maxshift']}:"
        f"maxangle={_num(float(options['maxangle']))}:"
        f"crop={options['crop']}:"
        f"optzoom={options['optzoom']}:"
        f"zoom={_num(float(options['zoom']))}:"
        f"zoomspeed={_num(float(options['zoomspeed']))}:"
        f"interpol={options['interpol']}"
    )
    return _even_frame(graph, width, height)


def deshake_filter(
    preset: str,
    border_color: str,
    crop_ratio: float,
    width: int,
    height: int,
) -> str:
    params = preset_params(preset)
    _choice(border_color, BORDER_COLORS, "border color")
    radius = deshake_radius(crop_ratio, float(params["shift_fraction"]))
    graph = (
        "deshake="
        f"rx={radius}:ry={radius}:"
        f"edge={_DESHAKE_EDGE[border_color]}:"
        f"blocksize={int(params['deshake_blocksize'])}:"
        f"search={params['deshake_search']}"
    )
    return _even_frame(graph, width, height)


def analyze(
    input_path,
    *,
    mode: str = DEFAULT_MODE,
    preset: str = DEFAULT_PRESET,
    progress_cb: ProgressCb | None = None,
) -> Analysis:
    """Estimate motion and write an ASCII vidstab transform file.

    The file can be passed to ``stabilize`` as ``analysis_path`` before export.
    """
    _choice(mode, MODES, "mode")
    preset_params(preset)
    source = Path(input_path)
    _require_file(source)
    _report(progress_cb, 0.0)
    probe(source)
    destination = _analysis_destination(source)
    destination.parent.mkdir(parents=True, exist_ok=True)
    _run(
        [
            ffmpeg_path(),
            "-nostdin",
            "-y",
            "-v",
            "error",
            "-i",
            str(source),
            "-an",
            "-vf",
            detect_filter(destination, preset),
            "-f",
            "null",
            _null_sink(),
        ],
        cwd=destination.parent,
    )
    if not destination.is_file() or destination.stat().st_size <= 0:
        raise FfmpegError(f"vidstabdetect wrote no transforms: {destination}")
    _report(progress_cb, 1.0)
    return Analysis(destination, mode, preset)


def stabilize(
    input_path,
    output_path,
    *,
    mode: str = DEFAULT_MODE,
    preset: str = DEFAULT_PRESET,
    border_color: str = DEFAULT_BORDER,
    crop_type: str = DEFAULT_CROP,
    crop_ratio: float = DEFAULT_CROP_RATIO,
    analysis_path=None,
    progress_cb: ProgressCb | None = None,
) -> Path:
    """Write a stabilized MP4. Audio is copied, or AAC when copy is refused."""
    _choice(mode, MODES, "mode")
    preset_params(preset)
    _choice(border_color, BORDER_COLORS, "border color")
    _choice(crop_type, CROP_TYPES, "crop type")
    _ratio(crop_ratio)
    source = Path(input_path)
    target = Path(output_path)
    _require_file(source)
    if source.resolve() == target.resolve():
        raise ValueError("output path must be different from the input")
    _report(progress_cb, 0.0)
    info = probe(source)
    width = int(info["width"])
    height = int(info["height"])
    if mode == "Two Pass (Recommended)":
        transforms = _two_pass_file(
            source,
            preset,
            analysis_path,
            progress_cb,
        )
        graph = transform_filter(
            transforms,
            preset,
            border_color,
            crop_type,
            crop_ratio,
            width,
            height,
        )
    else:
        graph = deshake_filter(preset, border_color, crop_ratio, width, height)
    target.parent.mkdir(parents=True, exist_ok=True)
    work = None
    if mode == "Two Pass (Recommended)":
        work = transforms.parent
    _encode(source, target, graph, _has_audio(source), cwd=work)
    _report(progress_cb, 1.0)
    return target


def _two_pass_file(source: Path, preset: str, analysis_path, progress_cb: ProgressCb | None) -> Path:
    if analysis_path is None:
        found = analyze(source, mode="Two Pass (Recommended)", preset=preset)
        _report(progress_cb, 0.5)
        return found.path
    path = analysis_path.path if isinstance(analysis_path, Analysis) else Path(analysis_path)
    if not path.is_file() or path.stat().st_size <= 0:
        raise FfmpegError(f"analysis file is missing: {path}")
    return path


def _analysis_destination(source: Path) -> Path:
    return source.with_suffix(".xrai-stab.trf")


def _encode(source: Path, target: Path, graph: str, has_audio: bool, cwd: Path | None) -> None:
    video = [
        ffmpeg_path(),
        "-nostdin",
        "-y",
        "-v",
        "error",
        "-i",
        str(source),
        "-vf",
        graph,
        "-map",
        "0:v:0",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "18",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
    ]
    if not has_audio:
        _run([*video, "-an", str(target)], cwd=cwd)
        return
    copied = _run_checked([*video, "-map", "0:a:0", "-c:a", "copy", str(target)], cwd=cwd)
    if copied is None:
        return
    target.unlink(missing_ok=True)
    _run(
        [
            *video,
            "-map",
            "0:a:0",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-ar",
            "44100",
            "-ac",
            "2",
            str(target),
        ],
        cwd=cwd,
    )


def _has_audio(path: Path) -> bool:
    import json
    import subprocess

    result = subprocess.run(
        [
            ffprobe_path(),
            "-v",
            "error",
            "-select_streams",
            "a:0",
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
    if result.returncode != 0:
        return False
    streams = json.loads(result.stdout or "{}").get("streams") or []
    return bool(streams)


def _run(command: list[str], cwd: Path | None = None) -> None:
    error = _run_checked(command, cwd)
    if error is not None:
        raise FfmpegError(error)


def _run_checked(command: list[str], cwd: Path | None = None) -> str | None:
    import subprocess

    result = subprocess.run(command, capture_output=True, text=True, check=False, cwd=cwd)
    if result.returncode == 0:
        return None
    detail = (result.stderr or result.stdout or "ffmpeg failed").strip()
    return detail[-800:]


def _even_frame(graph: str, width: int, height: int) -> str:
    if width % 2 == 0 and height % 2 == 0:
        return graph
    return graph + ",scale=trunc(iw/2)*2:trunc(ih/2)*2"


def _vf_token(name: str) -> str:
    escaped = []
    for char in name:
        if char in "\\':,;[] ":
            escaped.append("\\" + char)
        else:
            escaped.append(char)
    return "".join(escaped)


def _num(value: float) -> str:
    if value.is_integer():
        return str(int(value))
    return f"{value:.4g}"


def _ratio(crop_ratio: float) -> float:
    if isinstance(crop_ratio, bool) or not isinstance(crop_ratio, (int, float)):
        raise ValueError("crop ratio must be a number from 0 through 100")
    ratio = float(crop_ratio)
    if ratio != ratio or ratio < 0 or ratio > 100:
        raise ValueError("crop ratio must be from 0 through 100")
    return ratio


def _choice(value: str, options: tuple[str, ...], label: str) -> None:
    if value not in options:
        raise ValueError(f"unknown {label}: {value}")


def _require_file(path: Path) -> None:
    if not path.is_file():
        raise FileNotFoundError(path)


def _report(progress_cb: ProgressCb | None, fraction: float) -> None:
    if progress_cb is not None:
        progress_cb(fraction)


def _null_sink() -> str:
    return "NUL" if os.name == "nt" else "/dev/null"
