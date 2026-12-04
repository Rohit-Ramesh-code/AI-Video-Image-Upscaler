"""Resolve installed open-weight models by style and scale.

The files under models/ are substitutes with their own licenses. They are not
Winxvideo AI weights.
"""

from __future__ import annotations

import json
from pathlib import Path


def project_root() -> Path:
    return Path(__file__).resolve().parents[1]


def catalog_file() -> Path:
    return project_root() / "models" / "catalog.json"


def load_catalog() -> dict:
    return json.loads(catalog_file().read_text(encoding="utf-8"))


def resolve_named(model_id: str, scale: int) -> Path:
    """Open-weight file for a super-resolution id.

    ``general`` is realesr-general-x4v3, the lighter 4x network. It has no
    style key in the catalog, so it is not returned by resolve_onnx.
    """
    if model_id == "general":
        if scale != 4:
            raise ValueError("the general model is 4x only")
        return project_root() / "models" / "onnx" / "realesr-general-x4v3.onnx"
    return resolve_onnx(model_id, scale)


def resolve_onnx(style: str, scale: int) -> Path:
    catalog = load_catalog()
    matches = [
        entry
        for entry in catalog["onnx"]
        if entry.get("style") == style and entry.get("scale") == scale and entry.get("runnable")
    ]
    if not matches:
        available = sorted(
            f"{entry['style']} x{entry['scale']}"
            for entry in catalog["onnx"]
            if entry.get("runnable") and entry.get("style")
        )
        raise ValueError(
            f"no runnable ONNX model for style {style!r} at scale {scale}. Installed pairs: {available}"
        )
    return project_root() / matches[0]["file"]
