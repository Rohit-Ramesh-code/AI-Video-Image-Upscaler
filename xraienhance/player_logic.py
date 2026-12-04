"""Drop parsing, timeline labels, and the trim decision for this app.

Pure functions. No Tk and no FFmpeg.
"""

from __future__ import annotations

import math
from pathlib import PurePath
from urllib.parse import unquote, urlparse

# Same extensions the file dialog offers as video. "All files" is a separate choice.
VIDEO_EXTENSIONS = frozenset({".mp4", ".mkv", ".mov", ".avi", ".m4v", ".webm"})
VIDEO_FILETYPES = [("Video", "*.mp4 *.mkv *.mov *.avi *.m4v *.webm"), ("All", "*.*")]

# A full-file range is "about 0" through the probed duration, within this many seconds.
_FULL_RANGE_SECONDS = 0.05


def parse_drop_payload(data) -> list[str]:
    """Turn a tkdnd path list or a text/uri-list blob into local paths.

    tkdnd wraps paths that contain spaces in braces. A uri-list is CRLF-separated
    ``file:`` URIs with percent-encoding, plus optional ``#`` comment lines.
    A single unbraced path is kept whole, spaces included.
    """
    if data is None:
        return []
    if isinstance(data, bytes):
        data = data.decode("utf-8", "surrogateescape")
    if isinstance(data, (list, tuple)):
        paths: list[str] = []
        for item in data:
            paths.extend(parse_drop_payload(item))
        return [path for path in paths if path]
    text = str(data).strip().lstrip("\ufeff")
    if not text or _only_comments(text):
        return []
    if "\x00" in text:
        parts = [part for part in text.split("\x00") if part.strip()]
        if len(parts) > 1:
            return parse_drop_payload(parts)
        text = parts[0].strip() if parts else ""
        if not text:
            return []
    if _is_uri_list(text):
        return [path for path in (_file_uri_to_path(item) for item in _uri_lines(text)) if path]
    if text.startswith("{") or text.startswith('"') or _multiple_bare_paths(text):
        return [path for path in (_normalize_token(item) for item in _parse_tcl_list(text)) if path]
    return [text]


def format_hms(seconds: float | None) -> str:
    """Whole seconds as HH:MM:SS. The timeline defaults in the reference build use this width."""
    total = _whole_seconds(seconds)
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def format_fps(fps: float | None) -> str:
    try:
        value = float(fps)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return "0"
    if not math.isfinite(value) or value <= 0:
        return "0"
    if abs(value - round(value)) < 0.001:
        return str(int(round(value)))
    return f"{value:.3f}".rstrip("0").rstrip(".") or "0"


def min_span(duration: float, fps: float | None) -> float:
    """0.1s, or one frame when that is longer. Never longer than the file."""
    duration = _finite(duration, 0.0)
    span = 0.1
    rate = _finite(fps, 0.0) if fps is not None else 0.0
    if rate > 0:
        span = max(span, 1.0 / rate)
    if duration > 0:
        span = min(span, duration)
    return span


def clamp_range(
    start: float,
    end: float,
    duration: float,
    fps: float | None,
    anchor: str = "end",
) -> tuple[float, float]:
    """Keep in <= out, inside the file, and at least ``min_span`` apart.

    ``anchor`` is the edge that should stay put when the two would cross.
    Dragging the left handle anchors the right edge, and the reverse.
    """
    duration = max(0.0, _finite(duration, 0.0))
    if duration <= 0:
        return 0.0, 0.0
    start_s = min(duration, max(0.0, _finite(start, 0.0)))
    end_s = min(duration, max(0.0, _finite(end, duration)))
    if end_s < start_s:
        if anchor == "start":
            end_s = start_s
        else:
            start_s = end_s
    span = min_span(duration, fps)
    if end_s - start_s >= span:
        return start_s, end_s
    if anchor == "start":
        end_s = min(duration, start_s + span)
        if end_s - start_s < span:
            start_s = max(0.0, end_s - span)
    else:
        start_s = max(0.0, end_s - span)
        if end_s - start_s < span:
            end_s = min(duration, start_s + span)
    return start_s, end_s


def should_trim(start: float | None, end: float | None, duration: float | None) -> bool:
    """True when the job range is a partial trim.

    Skip the extra encode when start is about 0 and end is missing or within
    about 0.05s of the probed duration. Unknown duration with a zero start
    stays on the full-file path.
    """
    start_s = 0.0 if start is None else _finite(start, 0.0)
    if start_s > _FULL_RANGE_SECONDS:
        return True
    if end is None or end == "":
        return False
    end_s = _optional_finite(end)
    if end_s is None:
        return False
    dur = _optional_finite(duration)
    if dur is None or dur <= 0:
        return False
    return abs(end_s - dur) > _FULL_RANGE_SECONDS + 1e-6


def preview_size(width: int, height: int, max_width: int = 480) -> tuple[int, int]:
    """Even preview size, max width about 480, matching the poster scale."""
    try:
        src_w = int(width)
        src_h = int(height)
    except (TypeError, ValueError):
        return 0, 0
    if src_w <= 0 or src_h <= 0:
        return 0, 0
    if src_w > max_width:
        src_h = max(1, int(round(src_h * max_width / src_w)))
        src_w = max_width
    if src_w % 2:
        src_w -= 1
    if src_h % 2:
        src_h -= 1
    return max(2, src_w), max(2, src_h)


def _only_comments(text: str) -> bool:
    saw_comment = False
    for line in _raw_lines(text):
        stripped = line.strip()
        if not stripped:
            continue
        if not stripped.startswith("#"):
            return False
        saw_comment = True
    return saw_comment


def _is_uri_list(text: str) -> bool:
    for line in _raw_lines(text):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        return stripped.lower().startswith("file:")
    return False


def _raw_lines(text: str) -> list[str]:
    return text.replace("\r\n", "\n").replace("\r", "\n").split("\n")


def _uri_lines(text: str) -> list[str]:
    lines = []
    for line in _raw_lines(text):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        lines.append(stripped)
    return lines


def _file_uri_to_path(uri: str) -> str:
    if not uri.lower().startswith("file:"):
        return uri
    parsed = urlparse(uri)
    path = unquote(parsed.path or "")
    host = parsed.netloc
    if host.lower() == "localhost":
        host = ""
    if path.startswith("/") and len(path) >= 3 and path[2] == ":":
        path = path[1:]
    if host:
        path = f"//{host}{path}"
    return path


def _parse_tcl_list(text: str) -> list[str]:
    items: list[str] = []
    index = 0
    length = len(text)
    while index < length:
        while index < length and text[index] in " \t\r\n":
            index += 1
        if index >= length:
            break
        if text[index] == "{":
            depth = 1
            index += 1
            start = index
            while index < length and depth:
                if text[index] == "{":
                    depth += 1
                elif text[index] == "}":
                    depth -= 1
                    if depth == 0:
                        break
                index += 1
            items.append(text[start:index])
            if index < length and text[index] == "}":
                index += 1
        elif text[index] == '"':
            index += 1
            start = index
            while index < length and text[index] != '"':
                index += 1
            items.append(text[start:index])
            if index < length:
                index += 1
        else:
            start = index
            while index < length and text[index] not in " \t\r\n":
                index += 1
            items.append(text[start:index])
    return items


def _multiple_bare_paths(text: str) -> bool:
    """Space-separated tkdnd paths. A single path may contain spaces and is not split."""
    if any(ch in text for ch in "\r\n{}"):
        return False
    parts = text.split()
    if len(parts) < 2:
        return False
    return all(_is_path_token(part) for part in parts)


def _is_path_token(part: str) -> bool:
    name = PurePath(part).name
    has_sep = "/" in part or "\\" in part or (len(part) > 2 and part[1] == ":")
    return has_sep and "." in name


def _normalize_token(item: str) -> str:
    text = item.strip()
    if text.lower().startswith("file:"):
        return _file_uri_to_path(text)
    return text


def _whole_seconds(seconds: float | None) -> int:
    value = _finite(0.0 if seconds is None else seconds, 0.0)
    if value <= 0:
        return 0
    return int(value + 0.5)


def _finite(value, default: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(number):
        return default
    return number


def _optional_finite(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number
