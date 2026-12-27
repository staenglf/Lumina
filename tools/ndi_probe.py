"""NDI diagnosis: what does a source really deliver, before Lumina touches it?

    python tools/ndi_probe.py                     list sources
    python tools/ndi_probe.py "PC (Name)" [DIR]   probe one source (part of the name is enough)

Prints FourCC, size, stride and corner / centre pixels for each receive colour format, and stores the
frames in DIR (default: current folder) as PNG: <format>.png with alpha, <format>_rgb.png without.
"""

from __future__ import annotations

import ctypes
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtGui import QImage  # noqa: E402

from lumina.ndi import lib as ndi  # noqa: E402

FORMATS = {"RGBX_RGBA": 2, "BGRX_BGRA": 0, "UYVY_RGBA": 3, "FASTEST": 100}


def sources(lib, finder, seconds=4.0):
    end = time.time() + seconds
    found = {}
    while time.time() < end:
        lib.dll.NDIlib_find_wait_for_sources(finder, 500)
        n = ctypes.c_uint32(0)
        arr = lib.dll.NDIlib_find_get_current_sources(finder, ctypes.byref(n))
        for i in range(n.value):
            found[arr[i].p_ndi_name.decode(errors="replace")] = arr[i].p_url_address
    return found


def grab(lib, name, url, color, timeout=6.0, skip=5):
    """(fourcc, w, h, stride, raw bytes) of a settled frame, or None."""
    src = ndi.NDISource()
    src.p_ndi_name, src.p_url_address = name.encode(), url
    create = ndi.NDIRecvCreateV3(src, color, ndi.RECV_BANDWIDTH_HIGHEST, False, b"ndi_probe")
    recv = lib.dll.NDIlib_recv_create_v3(ctypes.byref(create))
    v = ndi.NDIVideoFrameV2()
    out, end = None, time.time() + timeout
    try:
        while time.time() < end:
            if lib.dll.NDIlib_recv_capture_v3(recv, ctypes.byref(v), None, None, 200) != ndi.FRAME_TYPE_VIDEO:
                continue
            cc = v.FourCC.to_bytes(4, "little").decode(errors="replace")
            size = v.line_stride_in_bytes * v.yres
            if cc == "UYVA":                      # UYVY plane followed by an 8-bit alpha plane
                size += v.xres * v.yres
            out = (cc, v.xres, v.yres, v.line_stride_in_bytes, ctypes.string_at(v.p_data, size))
            lib.dll.NDIlib_recv_free_video_v2(recv, ctypes.byref(v))
            skip -= 1
            if skip <= 0:
                break
    finally:
        lib.dll.NDIlib_recv_destroy(recv)
    return out


def main() -> int:
    lib = ndi.NDILib.get()
    print(ndi.NDILib.status())
    if lib is None:
        return 1
    finder = lib.dll.NDIlib_find_create_v2(ctypes.byref(ndi.NDIFindCreate(True, None, None)))
    found = sources(lib, finder)
    print("sources:", list(found))
    if len(sys.argv) < 2:
        return 0
    name = next((n for n in found if sys.argv[1].lower() in n.lower()), None)
    if name is None:
        print("source not found")
        return 1
    out = Path(sys.argv[2] if len(sys.argv) > 2 else ".")
    out.mkdir(parents=True, exist_ok=True)
    for label, color in FORMATS.items():
        got = grab(lib, name, found[name], color)
        if got is None:
            print(f"{label:10} no frame")
            continue
        cc, w, h, stride, raw = got
        print(f"{label:10} FourCC={cc} {w}x{h} stride={stride} (w*4={w * 4}, w*2={w * 2})")
        a = np.frombuffer(raw, np.uint8)
        pts = {"corner": (4, 4), "centre": (w // 2, h // 2)}
        if cc in ("RGBA", "RGBX", "BGRA", "BGRX"):
            px = a.reshape(h, stride)[:, :w * 4].reshape(h, w, 4)
            if cc.startswith("B"):
                px = px[..., [2, 1, 0, 3]]
            for k, (x, y) in pts.items():
                print(f"    {k:7} RGBA={px[y, x].tolist()}")
            vals, counts = np.unique(px.reshape(-1, 4), axis=0, return_counts=True)
            for i in np.argsort(-counts)[:6]:
                print(f"    {counts[i] / (w * h):6.1%} RGBA={vals[i].tolist()}")
            px = np.ascontiguousarray(px)
            QImage(px.data, w, h, w * 4, QImage.Format.Format_RGBA8888).save(str(out / f"{label}.png"))
            QImage(px.data, w, h, w * 4, QImage.Format.Format_RGBX8888).save(str(out / f"{label}_rgb.png"))
        elif cc in ("UYVY", "UYVA"):
            yuv = a[:stride * h].reshape(h, stride)
            for k, (x, y) in pts.items():
                x &= ~1
                u, y0, v, _ = yuv[y, x * 2:x * 2 + 4].tolist()
                alpha = int(a[stride * h + y * w + x]) if cc == "UYVA" else None
                print(f"    {k:7} Y={y0} U={u} V={v} A={alpha}")
    lib.dll.NDIlib_find_destroy(finder)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
