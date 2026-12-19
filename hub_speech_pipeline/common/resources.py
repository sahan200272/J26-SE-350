"""Hardware description and resource sampling (CPU, RAM, GPU utilisation, VRAM).

* :func:`hardware_info` - CPU model and cores, RAM, OS, Python/torch/CUDA versions and the
  NVIDIA GPUs (name, driver, total VRAM), recorded once per run.
* :class:`ResourceMonitor` - a background thread that samples this process's CPU and memory
  (``psutil``) and, when an NVIDIA GPU is present, GPU utilisation and memory (``nvidia-smi``,
  installed with the NVIDIA driver; a local process, no network). ``with monitor.stage("asr"):``
  labels the samples of one stage so each stage gets its own summary. torch's peak VRAM per
  stage is read from ``torch.cuda.max_memory_allocated`` when torch uses the GPU.

GPU utilisation from ``nvidia-smi`` is device-wide (all processes), sampled about once a
second: short stages may get no GPU sample. Summaries say how many samples they rest on.
"""

from __future__ import annotations

import contextlib
import os
import platform
import shutil
import statistics
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field

import psutil

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _nvidia_smi(query: str) -> list[list[str]] | None:
    exe = shutil.which("nvidia-smi")
    if exe is None:
        return None
    try:
        out = subprocess.run([exe, f"--query-gpu={query}", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=5, creationflags=_NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    return [[v.strip() for v in line.split(",")] for line in out.stdout.strip().splitlines() if line.strip()]


def _num(v: str):
    try:
        return float(v)
    except ValueError:
        return None  # "[N/A]" on some laptops


def cpu_name() -> str:
    if sys.platform == "win32":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
                return str(winreg.QueryValueEx(key, "ProcessorNameString")[0]).strip()
        except OSError:
            pass
    elif sys.platform.startswith("linux"):
        try:
            for line in open("/proc/cpuinfo", encoding="utf-8"):
                if line.startswith("model name"):
                    return line.split(":", 1)[1].strip()
        except OSError:
            pass
    return platform.processor() or "unknown"


def gpu_info() -> list[dict]:
    rows = _nvidia_smi("index,name,driver_version,memory.total")
    if rows:
        return [{"index": int(r[0]), "name": r[1], "driver": r[2], "vram_total_mb": _num(r[3])} for r in rows]
    try:  # no nvidia-smi on PATH: ask torch
        import torch

        if torch.cuda.is_available():
            return [{"index": i, "name": torch.cuda.get_device_name(i), "driver": None,
                     "vram_total_mb": round(torch.cuda.get_device_properties(i).total_memory / 2**20)}
                    for i in range(torch.cuda.device_count())]
    except ImportError:
        pass
    return []


def _os_name() -> str:
    version = platform.version()
    release = platform.release()
    if sys.platform == "win32":  # Python reports release "10" on Windows 11 too
        try:
            if int(version.split(".")[2]) >= 22000:
                release = "11"
        except (IndexError, ValueError):
            pass
    return f"{platform.system()} {release} ({version})"


def hardware_info() -> dict:
    vm = psutil.virtual_memory()
    info = {
        "os": _os_name(),
        "machine": platform.machine(),
        "cpu": cpu_name(),
        "cpu_physical_cores": psutil.cpu_count(logical=False),
        "cpu_logical_cores": psutil.cpu_count(logical=True),
        "ram_total_gb": round(vm.total / 2**30, 2),
        "python": platform.python_version(),
        "gpus": gpu_info(),
    }
    try:
        import torch

        info["torch"] = torch.__version__
        info["torch_cuda"] = torch.version.cuda
        info["torch_cuda_available"] = bool(torch.cuda.is_available())
    except ImportError:
        info["torch"] = None
    try:
        import ctranslate2

        info["ctranslate2"] = ctranslate2.__version__
    except ImportError:
        pass
    return info


@dataclass
class Sample:
    t: float
    stage: str | None
    proc_cpu_percent: float     # of one core; up to 100 x logical cores
    proc_rss_mb: float
    sys_cpu_percent: float
    sys_ram_used_percent: float
    gpu_util_percent: float | None = None
    gpu_mem_used_mb: float | None = None


def _stats(values: list[float]) -> dict | None:
    values = [v for v in values if v is not None]
    if not values:
        return None
    return {"mean": round(statistics.fmean(values), 1), "max": round(max(values), 1)}


@dataclass
class ResourceMonitor:
    interval_s: float = 0.5
    gpu_interval_s: float = 1.0
    gpu_index: int = 0
    samples: list[Sample] = field(default_factory=list)

    def __post_init__(self):
        self._proc = psutil.Process(os.getpid())
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._stage: str | None = None
        self._gpu = shutil.which("nvidia-smi") is not None
        self._last_gpu = (0.0, None, None)
        self._torch_peaks: dict[str, float] = {}
        self._cores = psutil.cpu_count(logical=True) or 1

    # -- sampling -----------------------------------------------------------------------
    def _gpu_sample(self, now: float):
        if not self._gpu:
            return None, None
        if now - self._last_gpu[0] >= self.gpu_interval_s:
            rows = _nvidia_smi("utilization.gpu,memory.used")
            if rows and len(rows) > self.gpu_index:
                self._last_gpu = (now, _num(rows[self.gpu_index][0]), _num(rows[self.gpu_index][1]))
            else:
                self._last_gpu = (now, None, None)
            return self._last_gpu[1], self._last_gpu[2]
        return None, None  # only fresh readings count

    def sample(self) -> Sample:
        now = time.perf_counter()
        gpu_util, gpu_mem = self._gpu_sample(now)
        with self._proc.oneshot():
            s = Sample(now, self._stage, self._proc.cpu_percent(None), self._proc.memory_info().rss / 2**20,
                       psutil.cpu_percent(None), psutil.virtual_memory().percent, gpu_util, gpu_mem)
        self.samples.append(s)
        return s

    def _run(self):
        while not self._stop.wait(self.interval_s):
            self.sample()

    def start(self) -> "ResourceMonitor":
        self._proc.cpu_percent(None)  # the first call only sets the reference point
        psutil.cpu_percent(None)
        self._thread = threading.Thread(target=self._run, name="resource-monitor", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join()
        self.sample()

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()

    @contextlib.contextmanager
    def stage(self, name: str):
        torch = _torch_cuda()
        if torch:
            torch.cuda.reset_peak_memory_stats()
        prev, self._stage = self._stage, name
        try:
            yield
        finally:
            self.sample()  # every stage gets at least one sample at its end
            self._stage = prev
            if torch:
                self._torch_peaks[name] = round(torch.cuda.max_memory_allocated() / 2**20, 1)

    # -- summaries ----------------------------------------------------------------------
    def mark(self) -> int:
        """Position to pass as ``since`` for summaries of what happens from now on."""
        return len(self.samples)

    def summary(self, stage: str | None = None, since: int = 0) -> dict:
        rows = [s for s in self.samples[since:] if stage is None or s.stage == stage]
        gpu_rows = [s for s in rows if s.gpu_util_percent is not None or s.gpu_mem_used_mb is not None]
        out = {
            "samples": len(rows),
            "process_cpu_percent": _stats([s.proc_cpu_percent for s in rows]),
            "process_cpu_percent_of_machine": _stats([s.proc_cpu_percent / self._cores for s in rows]),
            "process_rss_mb": _stats([s.proc_rss_mb for s in rows]),
            "system_cpu_percent": _stats([s.sys_cpu_percent for s in rows]),
            "system_ram_used_percent": _stats([s.sys_ram_used_percent for s in rows]),
            "gpu_samples": len(gpu_rows),
            "gpu_util_percent": _stats([s.gpu_util_percent for s in gpu_rows]),
            "gpu_mem_used_mb": _stats([s.gpu_mem_used_mb for s in gpu_rows]),
        }
        if stage is not None and stage in self._torch_peaks and rows:
            out["torch_peak_vram_mb"] = self._torch_peaks[stage]
        return out

    def stage_summaries(self, since: int = 0) -> dict:
        names = list(dict.fromkeys(s.stage for s in self.samples[since:] if s.stage))
        return {n: self.summary(n, since) for n in names}


def _torch_cuda():
    torch = sys.modules.get("torch")  # never import torch just to measure
    if torch is not None and torch.cuda.is_available() and torch.cuda.is_initialized():
        return torch
    return None
