"""CPU/GPU selection for the hub (GPU in scope, CPU fallback; Nisal's decision 2026-12-19).

Two back ends need a GPU separately:

* ``ctranslate2`` (faster-whisper, the WhisperX decoder): CUDA 12 + cuDNN 9 DLLs.
* ``torch`` (wav2vec2 alignment, pyannote diarization, GLiNER): a CUDA build of torch.

``resolve_device("auto")`` picks ``cuda`` only when the back end reports a usable GPU and
``cpu`` otherwise. Asking for ``cuda`` on a machine without one is an error, not a silent
fallback, so a GPU measurement can never quietly be a CPU measurement.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

CHOICES = ("auto", "cpu", "cuda")


class DeviceUnavailable(RuntimeError):
    pass


def _torch_dll_dir() -> Path | None:
    try:
        import torch
    except ImportError:
        return None
    lib = Path(torch.__file__).parent / "lib"
    return lib if lib.is_dir() else None


def prepare_ctranslate2_cuda() -> None:
    """Windows: let ctranslate2 find cuBLAS/cuDNN in a CUDA torch build's ``lib`` folder.

    CTranslate2's Windows wheels load ``cublas64_12.dll`` and the cuDNN 9 DLLs from the DLL
    search path; a CUDA build of torch ships both. Harmless on CPU-only machines."""
    if sys.platform != "win32":
        return
    lib = _torch_dll_dir()
    if lib is not None and any(lib.glob("cublas64_*.dll")):
        os.add_dll_directory(str(lib))
        os.environ["PATH"] = str(lib) + os.pathsep + os.environ.get("PATH", "")


def torch_cuda_available() -> bool:
    try:
        import torch
    except ImportError:
        return False
    return bool(torch.cuda.is_available())


def ctranslate2_cuda_available() -> bool:
    try:
        prepare_ctranslate2_cuda()
        import ctranslate2
        return ctranslate2.get_cuda_device_count() > 0
    except Exception:  # noqa: BLE001 - a broken CUDA install means "no GPU" for auto
        return False


def resolve_device(requested: str = "auto", backend: str = "torch") -> str:
    if requested not in CHOICES:
        raise ValueError(f"device must be one of {CHOICES}, not {requested!r}")
    if requested == "cpu":
        return "cpu"
    available = ctranslate2_cuda_available() if backend == "ctranslate2" else torch_cuda_available()
    if available:
        return "cuda"
    if requested == "cuda":
        why = ("ctranslate2 finds no CUDA device (needs an NVIDIA GPU, driver, and the CUDA 12 cuBLAS "
               "and cuDNN 9 DLLs, e.g. from a CUDA build of torch)" if backend == "ctranslate2"
               else "torch.cuda.is_available() is False (CPU-only torch build or no NVIDIA GPU)")
        raise DeviceUnavailable(f"--device cuda requested but {why}")
    return "cpu"


def default_compute_type(device: str) -> str:
    """int8 on CPU (as measured in E0/H1); float16 on GPU (the faster-whisper GPU default)."""
    return "float16" if device == "cuda" else "int8"
