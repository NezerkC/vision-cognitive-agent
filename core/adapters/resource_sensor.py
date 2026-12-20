"""Resource sensor: RAM (psutil), Windows commit charge (GetPerformanceInfo) and VRAM (NVML if installed).

Every probe is isolated: a missing or failing sensor yields ``None`` instead of raising.
"""

from __future__ import annotations

import ctypes
import logging
import sys

from core.domain.homeostasis import ResourceReading

logger = logging.getLogger("Interoception")
GB = 1024**3


def _free_ram_gb() -> float | None:
    import psutil

    return psutil.virtual_memory().available / GB


def _free_commit_gb() -> float | None:
    """CommitLimit - CommitTotal. When it hits zero, allocations (cudaMalloc included) fail on Windows."""
    if sys.platform != "win32":
        return None
    from ctypes import wintypes

    class PerformanceInformation(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD)]
        _fields_ += [
            (name, ctypes.c_size_t)
            for name in (
                "CommitTotal",
                "CommitLimit",
                "CommitPeak",
                "PhysicalTotal",
                "PhysicalAvailable",
                "SystemCache",
                "KernelTotal",
                "KernelPaged",
                "KernelNonpaged",
                "PageSize",
            )
        ]
        _fields_ += [(name, wintypes.DWORD) for name in ("HandleCount", "ProcessCount", "ThreadCount")]

    info = PerformanceInformation()
    info.cb = ctypes.sizeof(info)
    if not ctypes.windll.psapi.GetPerformanceInfo(ctypes.byref(info), info.cb):
        return None
    return (info.CommitLimit - info.CommitTotal) * info.PageSize / GB


def _free_vram_gb() -> float | None:
    """Largest free VRAM across NVIDIA GPUs; ``None`` unless pynvml (nvidia-ml-py) is already installed."""
    try:
        import pynvml
    except ImportError:
        return None
    pynvml.nvmlInit()
    try:
        count = pynvml.nvmlDeviceGetCount()
        frees = [pynvml.nvmlDeviceGetMemoryInfo(pynvml.nvmlDeviceGetHandleByIndex(i)).free for i in range(count)]
        return max(frees) / GB if frees else None
    finally:
        pynvml.nvmlShutdown()


def _probe(name: str, fn) -> float | None:
    try:
        value = fn()
        return None if value is None else round(float(value), 2)
    except Exception as e:
        logger.debug(f"Sensor '{name}' unavailable: {e}")
        return None


class SystemResourceSensor:
    def read(self) -> ResourceReading:
        return ResourceReading(
            free_commit_gb=_probe("commit", _free_commit_gb),
            free_ram_gb=_probe("ram", _free_ram_gb),
            free_vram_gb=_probe("vram", _free_vram_gb),
        )
