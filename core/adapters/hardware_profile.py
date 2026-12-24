"""Reads the GPU and memory of this PC, bandwidth included, without extra dependencies.

GPU data comes from NVML, the library that ships with the NVIDIA driver; other brands are reported as unknown.
Every probe is isolated: a missing or failing sensor yields ``None`` instead of raising.
"""

from __future__ import annotations

import ctypes
import json
import logging
import os
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import psutil

from core.domain.model_fit import GIB, HardwareProfile

logger = logging.getLogger("HardwareProfile")

_NVML_CLOCK_MEM = 2
_DATA_RATE = 2
"""Transfers per reported clock: NVML reports half of the data rate for GDDR and HBM memory."""
_MAX_CHANNELS = 2


@dataclass(frozen=True)
class Gpu:
    name: str
    total_bytes: int
    free_bytes: int
    bandwidth_gbs: float | None


def vram_bandwidth_gbs(bus_width_bits: int, max_clock_mhz: int) -> float | None:
    if not bus_width_bits or not max_clock_mhz:
        return None
    return round(bus_width_bits / 8 * max_clock_mhz * _DATA_RATE / 1000, 1)


def ram_bandwidth_gbs(module_speeds: list[int]) -> float | None:
    """From the speed of each module in MT/s. Assumes a desktop board: one 64-bit channel per module, up to two."""
    speeds = [speed for speed in module_speeds if speed]
    if not speeds:
        return None
    return round(min(speeds) * 8 * min(len(speeds), _MAX_CHANNELS) / 1000, 1)


class HardwareProbe:
    def __init__(self) -> None:
        self._ram_bandwidth: float | None = None

    def read(self) -> HardwareProfile:
        gpu = _probe("gpu", _read_gpu)
        ram = _probe("ram", psutil.virtual_memory)
        if self._ram_bandwidth is None:
            self._ram_bandwidth = ram_bandwidth_gbs(_probe("ram speed", _read_ram_speeds) or [])
        return HardwareProfile(
            gpu_name=gpu.name if gpu else None,
            vram_total_gb=gpu.total_bytes / GIB if gpu else None,
            vram_free_gb=gpu.free_bytes / GIB if gpu else None,
            vram_bandwidth_gbs=gpu.bandwidth_gbs if gpu else None,
            ram_total_gb=ram.total / GIB if ram else None,
            ram_free_gb=ram.available / GIB if ram else None,
            ram_bandwidth_gbs=self._ram_bandwidth,
        )


def _probe(name: str, read: Callable[[], Any]) -> Any:
    try:
        return read()
    except Exception as e:
        logger.debug(f"Hardware probe '{name}' unavailable: {e}")
        return None


class _Memory(ctypes.Structure):
    _fields_ = [("total", ctypes.c_ulonglong), ("free", ctypes.c_ulonglong), ("used", ctypes.c_ulonglong)]


def _read_gpu() -> Gpu | None:
    """The NVIDIA GPU with the most memory, or None when there is none."""
    if sys.platform == "win32":
        nvml = ctypes.WinDLL(os.path.join(os.environ["SYSTEMROOT"], "System32", "nvml.dll"))
    else:
        nvml = ctypes.CDLL("libnvidia-ml.so.1")
    _call(nvml.nvmlInit_v2)
    try:
        count = ctypes.c_uint()
        _call(nvml.nvmlDeviceGetCount_v2, ctypes.byref(count))
        gpus = [_read_device(nvml, index) for index in range(count.value)]
        return max(gpus, key=lambda gpu: gpu.total_bytes, default=None)
    finally:
        nvml.nvmlShutdown()


def _read_device(nvml, index: int) -> Gpu:
    device = ctypes.c_void_p()
    _call(nvml.nvmlDeviceGetHandleByIndex_v2, ctypes.c_uint(index), ctypes.byref(device))
    name = ctypes.create_string_buffer(96)
    _call(nvml.nvmlDeviceGetName, device, name, ctypes.c_uint(len(name)))
    memory = _Memory()
    _call(nvml.nvmlDeviceGetMemoryInfo, device, ctypes.byref(memory))

    def bandwidth() -> float | None:
        width, clock = ctypes.c_uint(), ctypes.c_uint()
        _call(nvml.nvmlDeviceGetMemoryBusWidth, device, ctypes.byref(width))
        _call(nvml.nvmlDeviceGetMaxClockInfo, device, ctypes.c_uint(_NVML_CLOCK_MEM), ctypes.byref(clock))
        return vram_bandwidth_gbs(width.value, clock.value)

    return Gpu(name.value.decode("utf-8", "replace"), memory.total, memory.free, _probe("vram bandwidth", bandwidth))


def _call(function, *arguments) -> None:
    status = function(*arguments)
    if status:
        raise OSError(f"{function.__name__} returned {status}")


def _read_ram_speeds() -> list[int]:
    """Configured speed of each memory module, in MT/s. Windows only."""
    if sys.platform != "win32":
        return []
    powershell = os.path.join(os.environ["SYSTEMROOT"], "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    query = "ConvertTo-Json @((Get-CimInstance Win32_PhysicalMemory).ConfiguredClockSpeed)"
    out = subprocess.check_output(
        [powershell, "-NoProfile", "-NonInteractive", "-Command", query],
        timeout=15,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    return [int(speed) for speed in json.loads(out) if speed]
