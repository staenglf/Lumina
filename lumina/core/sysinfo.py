"""Process statistics for the status bar and the soak test (Windows; harmless fallbacks elsewhere)."""

from __future__ import annotations

import ctypes
import sys
import threading


_API = None


def _api():
    """ctypes structure + bound function, created once: a new Structure class per call would leak
    (ctypes caches every class and its POINTER type forever)."""
    global _API
    if _API is None:
        from ctypes import wintypes

        class PMC(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
                (n, ctypes.c_size_t) for n in ("PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage",
                                               "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage",
                                               "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage")]
        k32 = ctypes.WinDLL("kernel32")
        get_proc = k32.GetCurrentProcess
        get_proc.restype = wintypes.HANDLE      # default c_int would truncate the pseudo handle
        info = ctypes.WinDLL("psapi").GetProcessMemoryInfo
        info.argtypes = [wintypes.HANDLE, ctypes.POINTER(PMC), wintypes.DWORD]
        handles = k32.GetProcessHandleCount
        handles.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        _API = (PMC, get_proc, info, handles)
    return _API


def _pmc():
    if sys.platform != "win32":
        return None
    pmc_cls, get_proc, info, _ = _api()
    pmc = pmc_cls()
    pmc.cb = ctypes.sizeof(pmc_cls)
    if not info(get_proc(), ctypes.byref(pmc), pmc.cb):
        return None
    return pmc


def memory_mb() -> float:
    """Resident memory (working set) of this process in MB."""
    pmc = _pmc()
    return pmc.WorkingSetSize / 1e6 if pmc else 0.0


def private_mb() -> float:
    """Committed private memory (grows with leaks even when Windows trims the working set)."""
    pmc = _pmc()
    return pmc.PagefileUsage / 1e6 if pmc else 0.0


def peak_memory_mb() -> float:
    pmc = _pmc()
    return pmc.PeakWorkingSetSize / 1e6 if pmc else 0.0


def handle_count() -> int:
    if sys.platform != "win32":
        return 0
    from ctypes import wintypes
    _, get_proc, _, handles = _api()
    n = wintypes.DWORD()
    return int(n.value) if handles(get_proc(), ctypes.byref(n)) else 0


def thread_count() -> int:
    return threading.active_count()
