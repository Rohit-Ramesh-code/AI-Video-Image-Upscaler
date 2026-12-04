"""Inference backends.

Order follows the names ImageAI::Init references: TensorRT, ONNX, then
OpenVINO. TensorRT engines are not built here. ONNX Runtime uses DirectML
on the NVIDIA GPU. OpenVINO reads the same ONNX files through read_model,
compile_model, set_input_tensor, start_async, and wait.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from xraienhance.color import nchw_array_to_rgb, rgb_bytes_to_nchw
from xraienhance.contracts import BACKEND_ORDER


_SESSIONS: dict[tuple, object] = {}
_COMPILED: dict[tuple[str, int, int, str], object] = {}
_OPENVINO_READY = False

_DEFAULT_OPENVINO = (
    Path.home()
    / "Downloads"
    / "openvino_toolkit_windows_2026.4.1.22982.07f9c262b05_x86_64"
)


def available_backends() -> list[str]:
    found = ["copy"]
    if _openvino_root() is not None:
        found.insert(0, "openvino")
    try:
        import onnxruntime  # noqa: F401

        found.insert(0, "onnx")
    except ImportError:
        pass
    return found


def _provider_list(gpu_index: int | None, fp16: bool) -> tuple[list, str]:
    """ONNX providers for one GPU index.

    DirectML stays FP32 because the open models are FP32 and DirectML has no
    FP16 switch. When Fast Mode asks for fp16 and CUDA is installed, CUDA is
    placed first with TF32 enabled. A negative index forces the CPU provider.
    """
    import onnxruntime as ort

    available = set(ort.get_available_providers())
    if gpu_index is not None and gpu_index < 0:
        return ["CPUExecutionProvider"], "fp32"
    device_id = "0" if gpu_index is None else str(gpu_index)
    providers: list = []
    precision = "fp32"
    cuda_options = {"device_id": device_id}
    if fp16:
        cuda_options["use_tf32"] = "1"
    if fp16 and "CUDAExecutionProvider" in available:
        providers.append(("CUDAExecutionProvider", cuda_options))
        precision = "tf32"
    if "DmlExecutionProvider" in available:
        providers.append(("DmlExecutionProvider", {"device_id": device_id}))
    if "CUDAExecutionProvider" in available and not (fp16 and providers and providers[0][0] == "CUDAExecutionProvider"):
        providers.append(("CUDAExecutionProvider", cuda_options))
    if "CPUExecutionProvider" in available or not providers:
        providers.append("CPUExecutionProvider")
    return providers, precision


def _session(model_path: str, gpu_index: int | None = None, fp16: bool = False):
    import onnxruntime as ort

    key = (model_path, gpu_index, bool(fp16))
    session = _SESSIONS.get(key)
    if session is None:
        providers, precision = _provider_list(gpu_index, fp16)
        options = ort.SessionOptions()
        options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        session = ort.InferenceSession(model_path, sess_options=options, providers=providers)
        session.xrai_precision = precision  # type: ignore[attr-defined]
        _SESSIONS[key] = session
    return session


def _openvino_root() -> Path | None:
    env = os.environ.get("XRAIENHANCE_OPENVINO")
    candidates = [Path(env)] if env else []
    candidates.append(_DEFAULT_OPENVINO)
    candidates.append(_DEFAULT_OPENVINO / _DEFAULT_OPENVINO.name)
    for candidate in candidates:
        if (candidate / "setupvars.bat").is_file():
            return candidate
        if candidate.is_dir():
            nested = sorted(candidate.glob("*/setupvars.bat"))
            if nested:
                return nested[0].parent
    return None


def _note(message: str) -> None:
    print(json.dumps({"event": "backend", "message": message}), file=sys.stderr, flush=True)


def prepare_openvino() -> None:
    global _OPENVINO_READY
    if _OPENVINO_READY:
        return
    root = _openvino_root()
    if root is None:
        raise RuntimeError("OpenVINO toolkit was not found. Set XRAIENHANCE_OPENVINO to the extracted folder.")
    release = root / "runtime" / "bin" / "intel64" / "Release"
    tbb = root / "runtime" / "3rdparty" / "tbb" / "bin"
    folders = [path for path in (release, tbb) if path.is_dir()]
    if not release.is_dir():
        raise RuntimeError(f"OpenVINO runtime is missing at {release}")
    os.environ["OPENVINO_LIB_PATHS"] = ";".join(str(path) for path in folders)
    os.environ["PATH"] = os.pathsep.join(str(path) for path in folders) + os.pathsep + os.environ.get("PATH", "")
    for folder in folders:
        os.add_dll_directory(str(folder))
    python_dir = str(root / "python")
    if python_dir not in sys.path:
        sys.path.insert(0, python_dir)
    _OPENVINO_READY = True


def openvino_devices() -> list[str]:
    prepare_openvino()
    import openvino as ov

    return list(ov.Core().available_devices)


def run_tile(
    rgb: bytes,
    width: int,
    height: int,
    backend: str,
    model_path: str | None,
    openvino_device: str = "CPU",
    gpu_index: int | None = None,
    fp16: bool = False,
) -> tuple[bytes, str]:
    if backend == "auto":
        backend = _auto_backend(model_path)
    if backend == "onnx" and model_path:
        session = _session(model_path, gpu_index, fp16)
        precision = getattr(session, "xrai_precision", "fp32")
        return _run_onnx(rgb, width, height, model_path, session), f"onnx:{precision}"
    if backend == "openvino" and model_path:
        return _run_openvino(rgb, width, height, model_path, openvino_device), f"openvino:{openvino_device}"
    if backend == "tensorrt":
        return rgb, "tensorrt-unavailable"
    return rgb, "copy"


def _auto_backend(model_path: str | None) -> str:
    if not model_path:
        return "copy"
    present = set(available_backends())
    for name in BACKEND_ORDER:
        if name in present and name != "tensorrt":
            return name
    return "copy"


def _run_onnx(rgb: bytes, width: int, height: int, model_path: str, session=None) -> bytes:
    import numpy as np

    tensor = rgb_bytes_to_nchw(rgb, width, height).reshape(1, 3, height, width)
    if session is None:
        session = _session(model_path)
    inputs = session.get_inputs()
    if len(inputs) != 1:
        raise ValueError(f"{model_path} expects {len(inputs)} inputs; the frame runner takes one RGB tile")
    output = session.run(None, {inputs[0].name: np.ascontiguousarray(tensor)})[0]
    out_h = int(output.shape[-2])
    out_w = int(output.shape[-1])
    return nchw_array_to_rgb(output, out_w, out_h)


def _compiled(model_path: str, width: int, height: int, device: str):
    key = (model_path, width, height, device)
    compiled = _COMPILED.get(key)
    if compiled is not None:
        return compiled
    prepare_openvino()
    _note(f"compiling {Path(model_path).name} {width}x{height} on {device}")
    import openvino as ov

    core = ov.Core()
    model = core.read_model(model_path)
    model.reshape({model.inputs[0].get_any_name(): [1, 3, height, width]})
    compiled = core.compile_model(model, device)
    _COMPILED[key] = compiled
    return compiled


def _run_openvino(rgb: bytes, width: int, height: int, model_path: str, device: str) -> bytes:
    prepare_openvino()
    import openvino as ov

    compiled = _compiled(model_path, width, height, device)
    tensor = rgb_bytes_to_nchw(rgb, width, height).reshape(1, 3, height, width)
    request = compiled.create_infer_request()
    request.set_input_tensor(ov.Tensor(tensor))
    request.start_async()
    request.wait()
    output = request.get_output_tensor().data
    out_h = int(output.shape[-2])
    out_w = int(output.shape[-1])
    return nchw_array_to_rgb(output, out_w, out_h)
