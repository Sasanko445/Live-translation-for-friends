# -*- coding: utf-8 -*-
"""Диагностика ресурсов: сколько памяти занимает процесс и что с GPU.

Пишется в лог раз в минуту, чтобы после неожиданного закрытия было видно,
росла ли память и не заканчивалась ли она перед падением.
"""

from __future__ import annotations

import ctypes
import shutil
import subprocess
from ctypes import wintypes

_CREATE_NO_WINDOW = 0x08000000


class _PROCESS_MEMORY_COUNTERS_EX(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
        ("PrivateUsage", ctypes.c_size_t),
    ]


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", wintypes.DWORD),
        ("dwMemoryLoad", wintypes.DWORD),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def process_memory_mb() -> tuple[float, float] | None:
    """(текущий RSS, пиковый RSS) процесса в МБ."""
    try:
        counters = _PROCESS_MEMORY_COUNTERS_EX()
        counters.cb = ctypes.sizeof(counters)
        kernel32 = ctypes.windll.kernel32
        psapi = ctypes.windll.psapi
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        psapi.GetProcessMemoryInfo.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(_PROCESS_MEMORY_COUNTERS_EX),
            wintypes.DWORD,
        ]
        psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
        if not psapi.GetProcessMemoryInfo(
            kernel32.GetCurrentProcess(),
            ctypes.byref(counters),
            counters.cb,
        ):
            return None
        return (
            counters.WorkingSetSize / (1024 * 1024),
            counters.PeakWorkingSetSize / (1024 * 1024),
        )
    except Exception:  # noqa: BLE001
        return None


def physical_memory_gb() -> tuple[float, float] | None:
    """(занято, всего) физической памяти в ГБ."""
    try:
        status = _MEMORYSTATUSEX()
        status.dwLength = ctypes.sizeof(status)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return None
        total = status.ullTotalPhys / (1024 ** 3)
        used = (status.ullTotalPhys - status.ullAvailPhys) / (1024 ** 3)
        return used, total
    except Exception:  # noqa: BLE001
        return None


def gpu_memory_gb() -> tuple[float, float] | None:
    """(занято, всего) памяти GPU по данным nvidia-smi."""
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    try:
        output = subprocess.run(
            [
                exe,
                "--query-gpu=memory.used,memory.total",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=3,
            creationflags=_CREATE_NO_WINDOW,
        )
        line = (output.stdout or "").strip().splitlines()[0]
        used, total = (float(part.strip()) for part in line.split(","))
        return used / 1024.0, total / 1024.0
    except Exception:  # noqa: BLE001
        return None


def health_line() -> str:
    parts = []
    rss = process_memory_mb()
    if rss:
        parts.append(f"память процесса {rss[0]:.0f} МБ (пик {rss[1]:.0f})")
    ram = physical_memory_gb()
    if ram:
        parts.append(f"RAM {ram[0]:.1f}/{ram[1]:.1f} ГБ")
    gpu = gpu_memory_gb()
    if gpu:
        parts.append(f"VRAM {gpu[0]:.1f}/{gpu[1]:.1f} ГБ")
    return "Ресурсы: " + ", ".join(parts) if parts else "Ресурсы: нет данных"
