"""Keep the display and the PC awake while Lumina runs (no monitor standby, no sleep, no screen saver).

Uses a Windows power request (PowerCreateRequest / PowerSetRequest, the mechanism video players use;
visible in `powercfg /requests`) plus SetThreadExecutionState as a fallback. The screen saver is blocked
by answering WM_SYSCOMMAND SC_SCREENSAVE / SC_MONITORPOWER in Lumina's windows (native event filter).
Everything is released when Lumina exits; nothing is changed in the Windows settings.
"""

from __future__ import annotations

import ctypes
import logging
import sys

log = logging.getLogger(__name__)

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
ES_DISPLAY_REQUIRED = 0x00000002
POWER_REQUEST_DISPLAY_REQUIRED = 0
POWER_REQUEST_SYSTEM_REQUIRED = 1
POWER_REQUEST_CONTEXT_VERSION = 0
POWER_REQUEST_CONTEXT_SIMPLE_STRING = 0x1
WM_SYSCOMMAND = 0x0112
SC_SCREENSAVE = 0xF140
SC_MONITORPOWER = 0xF170


class _ReasonContext(ctypes.Structure):
    _fields_ = [("Version", ctypes.c_ulong), ("Flags", ctypes.c_ulong), ("SimpleReasonString", ctypes.c_wchar_p)]


class KeepAwake:
    def __init__(self, reason: str = "Lumina show is running"):
        self.reason = reason
        self._request = None
        self._ctx = None
        self._filter = None
        self.active = False
        self.method = ""

    def enable(self, app=None) -> bool:
        if self.active or sys.platform != "win32":
            return self.active
        k32 = ctypes.windll.kernel32
        try:
            self._ctx = _ReasonContext(POWER_REQUEST_CONTEXT_VERSION, POWER_REQUEST_CONTEXT_SIMPLE_STRING, self.reason)
            k32.PowerCreateRequest.restype = ctypes.c_void_p
            k32.PowerCreateRequest.argtypes = [ctypes.POINTER(_ReasonContext)]
            k32.PowerSetRequest.argtypes = [ctypes.c_void_p, ctypes.c_int]
            handle = k32.PowerCreateRequest(ctypes.byref(self._ctx))
            if handle and handle != ctypes.c_void_p(-1).value:
                ok = k32.PowerSetRequest(handle, POWER_REQUEST_DISPLAY_REQUIRED) and \
                    k32.PowerSetRequest(handle, POWER_REQUEST_SYSTEM_REQUIRED)
                if ok:
                    self._request = handle
                    self.method = "power request"
                else:
                    k32.CloseHandle(ctypes.c_void_p(handle))
        except Exception:  # noqa: BLE001
            log.debug("PowerCreateRequest failed", exc_info=True)
        if self._request is None:
            prev = k32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED)
            if not prev:
                log.warning("Could not prevent display standby")
                return False
            self.method = "execution state"
        if app is not None:
            self._install_filter(app)
        self.active = True
        log.info("Display standby and sleep blocked while Lumina runs (%s)", self.method)
        return True

    def disable(self) -> None:
        if not self.active:
            return
        k32 = ctypes.windll.kernel32
        if self._request is not None:
            k32.PowerClearRequest.argtypes = [ctypes.c_void_p, ctypes.c_int]
            k32.PowerClearRequest(self._request, POWER_REQUEST_DISPLAY_REQUIRED)
            k32.PowerClearRequest(self._request, POWER_REQUEST_SYSTEM_REQUIRED)
            k32.CloseHandle(ctypes.c_void_p(self._request))
            self._request = None
        else:
            k32.SetThreadExecutionState(ES_CONTINUOUS)
        if self._filter is not None:
            from PySide6.QtCore import QCoreApplication
            app = QCoreApplication.instance()
            if app is not None:
                app.removeNativeEventFilter(self._filter)
            self._filter = None
        self.active = False
        log.info("Display standby allowed again")

    def _install_filter(self, app) -> None:
        from PySide6.QtCore import QAbstractNativeEventFilter

        class _Filter(QAbstractNativeEventFilter):
            def nativeEventFilter(self, event_type, message):
                if event_type == b"windows_generic_MSG":
                    try:
                        from ctypes import wintypes
                        msg = wintypes.MSG.from_address(int(message))
                        if msg.message == WM_SYSCOMMAND and (msg.wParam & 0xFFF0) in (SC_SCREENSAVE,
                                                                                         SC_MONITORPOWER):
                            return True, 0          # swallow: no screen saver / monitor off
                    except Exception:  # noqa: BLE001
                        pass
                return False, 0

        self._filter = _Filter()
        app.installNativeEventFilter(self._filter)


KEEP_AWAKE = KeepAwake()
