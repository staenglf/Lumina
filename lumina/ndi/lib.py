"""Minimal ctypes bindings for the NDI 5/6 runtime (Processing.NDI.Lib.x64.dll).

Only what Lumina needs: source discovery (find), video receive (recv) and video
send. The DLL is looked up in this order:

  1. LUMINA_NDI_DLL (full path to the DLL)
  2. NDI_RUNTIME_DIR_V6 / V5 / V4 (set by the official NDI Runtime / NDI Tools installer)
  3. an `ndi` folder next to Lumina.exe (place the runtime there yourself if you have
     the right to redistribute it under the NDI SDK license)
  4. well-known installs that ship the runtime: NDI Tools, TouchDesigner, Resolume

If none is found, NDI features report "NDI runtime not installed" with a link
to https://ndi.video/tools/ — nothing else in Lumina is affected.
"""

from __future__ import annotations

import ctypes
import logging
import os
import threading
from ctypes import POINTER, Structure, Union, c_bool, c_char_p, c_float, c_int, c_int64, c_uint32, c_void_p
from pathlib import Path

log = logging.getLogger(__name__)

DLL_NAME = "Processing.NDI.Lib.x64.dll"
DOWNLOAD_URL = "https://ndi.video/tools/"


def _fourcc(a, b, c, d) -> int:
    return ord(a) | (ord(b) << 8) | (ord(c) << 16) | (ord(d) << 24)


FOURCC_BGRA = _fourcc("B", "G", "R", "A")
FOURCC_BGRX = _fourcc("B", "G", "R", "X")
FOURCC_RGBA = _fourcc("R", "G", "B", "A")
FOURCC_RGBX = _fourcc("R", "G", "B", "X")
FOURCC_UYVY = _fourcc("U", "Y", "V", "Y")

RECV_COLOR_BGRX_BGRA = 0
RECV_COLOR_RGBX_RGBA = 2
RECV_COLOR_FASTEST = 100
RECV_BANDWIDTH_LOWEST = 0
RECV_BANDWIDTH_HIGHEST = 100
FRAME_FORMAT_PROGRESSIVE = 1
FRAME_TYPE_NONE, FRAME_TYPE_VIDEO, FRAME_TYPE_AUDIO, FRAME_TYPE_METADATA, FRAME_TYPE_ERROR = 0, 1, 2, 3, 4
FRAME_TYPE_STATUS_CHANGE = 100
TIMECODE_SYNTHESIZE = 0x7FFFFFFFFFFFFFFF


class _SourceAddr(Union):
    _fields_ = [("p_url_address", c_char_p), ("p_ip_address", c_char_p)]


class NDISource(Structure):
    _anonymous_ = ("addr",)
    _fields_ = [("p_ndi_name", c_char_p), ("addr", _SourceAddr)]


class NDIFindCreate(Structure):
    _fields_ = [("show_local_sources", c_bool), ("p_groups", c_char_p), ("p_extra_ips", c_char_p)]


class NDIRecvCreateV3(Structure):
    _fields_ = [("source_to_connect_to", NDISource), ("color_format", c_int), ("bandwidth", c_int),
                ("allow_video_fields", c_bool), ("p_ndi_recv_name", c_char_p)]


class _Stride(Union):
    _fields_ = [("line_stride_in_bytes", c_int), ("data_size_in_bytes", c_int)]


class NDIVideoFrameV2(Structure):
    _anonymous_ = ("stride",)
    _fields_ = [("xres", c_int), ("yres", c_int), ("FourCC", c_uint32), ("frame_rate_N", c_int),
                ("frame_rate_D", c_int), ("picture_aspect_ratio", c_float), ("frame_format_type", c_int),
                ("timecode", c_int64), ("p_data", c_void_p), ("stride", _Stride), ("p_metadata", c_char_p),
                ("timestamp", c_int64)]


class NDISendCreate(Structure):
    _fields_ = [("p_ndi_name", c_char_p), ("p_groups", c_char_p), ("clock_video", c_bool), ("clock_audio", c_bool)]


def _candidates() -> list[Path]:
    paths: list[Path] = []
    if os.environ.get("LUMINA_NDI_DLL"):
        paths.append(Path(os.environ["LUMINA_NDI_DLL"]))
    for var in ("NDI_RUNTIME_DIR_V6", "NDI_RUNTIME_DIR_V5", "NDI_RUNTIME_DIR_V4"):
        if os.environ.get(var):
            paths.append(Path(os.environ[var]) / DLL_NAME)
    try:
        from lumina.core.paths import app_dir
        paths.append(app_dir() / "ndi" / DLL_NAME)
        paths.append(app_dir() / DLL_NAME)
    except Exception:  # noqa: BLE001
        pass
    pf = [Path(os.environ.get("ProgramFiles", r"C:\Program Files")),
          Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))]
    for base in pf:
        paths += [base / "NDI" / "NDI 6 Runtime" / "v6" / DLL_NAME, base / "NDI" / "NDI 5 Runtime" / "v5" / DLL_NAME,
                  base / "NDI" / "NDI 6 Tools" / "Runtime" / DLL_NAME, base / "NDI" / "NDI 5 Tools" / "Runtime" / DLL_NAME,
                  base / "Derivative" / "TouchDesigner" / "bin" / DLL_NAME]
        if base.exists():
            for d in sorted(base.glob("Resolume*")):
                paths.append(d / DLL_NAME)
            for d in sorted(base.glob("Derivative/TouchDesigner*/bin")):
                paths.append(d / DLL_NAME)
    return paths


def find_runtime() -> Path | None:
    return next((p for p in _candidates() if p.is_file()), None)


class NDILib:
    """Loaded runtime with typed function pointers. Use `get()` for the shared instance."""

    _instance: "NDILib | None" = None
    _failed: str | None = None
    _lock = threading.Lock()

    def __init__(self, path: Path):
        self.path = path
        dll = ctypes.CDLL(str(path))
        self.dll = dll
        f = dll
        f.NDIlib_initialize.restype = c_bool
        f.NDIlib_version.restype = c_char_p
        f.NDIlib_find_create_v2.argtypes = [POINTER(NDIFindCreate)]
        f.NDIlib_find_create_v2.restype = c_void_p
        f.NDIlib_find_destroy.argtypes = [c_void_p]
        f.NDIlib_find_get_current_sources.argtypes = [c_void_p, POINTER(c_uint32)]
        f.NDIlib_find_get_current_sources.restype = POINTER(NDISource)
        f.NDIlib_find_wait_for_sources.argtypes = [c_void_p, c_uint32]
        f.NDIlib_find_wait_for_sources.restype = c_bool
        f.NDIlib_recv_create_v3.argtypes = [POINTER(NDIRecvCreateV3)]
        f.NDIlib_recv_create_v3.restype = c_void_p
        f.NDIlib_recv_destroy.argtypes = [c_void_p]
        f.NDIlib_recv_capture_v3.argtypes = [c_void_p, POINTER(NDIVideoFrameV2), c_void_p, c_void_p, c_uint32]
        f.NDIlib_recv_capture_v3.restype = c_int
        f.NDIlib_recv_free_video_v2.argtypes = [c_void_p, POINTER(NDIVideoFrameV2)]
        f.NDIlib_send_create.argtypes = [POINTER(NDISendCreate)]
        f.NDIlib_send_create.restype = c_void_p
        f.NDIlib_send_destroy.argtypes = [c_void_p]
        f.NDIlib_send_send_video_v2.argtypes = [c_void_p, POINTER(NDIVideoFrameV2)]
        f.NDIlib_send_get_no_connections.argtypes = [c_void_p, c_uint32]
        f.NDIlib_send_get_no_connections.restype = c_int
        if not f.NDIlib_initialize():
            raise RuntimeError("NDIlib_initialize failed (CPU not supported?)")
        self.version = f.NDIlib_version().decode(errors="replace")

    @classmethod
    def get(cls) -> "NDILib | None":
        with cls._lock:
            if cls._instance is None and cls._failed is None:
                path = find_runtime()
                if path is None:
                    cls._failed = "NDI runtime not installed"
                else:
                    try:
                        cls._instance = NDILib(path)
                        log.info("NDI runtime %s (%s)", cls._instance.version, path)
                    except Exception as exc:  # noqa: BLE001
                        cls._failed = f"NDI runtime failed to load: {exc}"
                        log.warning(cls._failed)
            return cls._instance

    @classmethod
    def status(cls) -> str:
        lib = cls.get()
        if lib is None:
            return cls._failed or "NDI unavailable"
        return f"NDI {lib.version.split()[-1]} · {lib.path.parent}"
