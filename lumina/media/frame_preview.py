"""Small CPU previews of decoded frames (clip grid live thumbnails, live-input thumbnails).

Frames stay in their native layout (YUV / NV12 / RGBA); for a ~160 px preview
we subsample with numpy strides and convert only the few remaining pixels.
"""

from __future__ import annotations

import numpy as np
from PySide6.QtGui import QImage

from lumina.playback.frames import BGRA, BGRX, NV12, YUV420, FrameData


def frame_to_qimage(frame: FrameData, max_width: int = 160) -> QImage | None:
    if frame is None or frame.width <= 0 or frame.height <= 0:
        return None
    step = max(2, int(frame.width / max_width) // 2 * 2) if frame.width > max_width else 2
    w, h = frame.width, frame.height
    try:
        if frame.fmt in (YUV420, NV12):
            y = frame.planes[0][:h:step, :w:step].astype(np.float32)
            if frame.fmt == YUV420:
                u = frame.planes[1][: (h + 1) // 2: step // 2, : (w + 1) // 2: step // 2].astype(np.float32)
                v = frame.planes[2][: (h + 1) // 2: step // 2, : (w + 1) // 2: step // 2].astype(np.float32)
            else:
                uv = frame.planes[1][: (h + 1) // 2: step // 2, : ((w + 1) // 2) * 2]
                u = uv[:, 0::2][:, :: step // 2].astype(np.float32)
                v = uv[:, 1::2][:, :: step // 2].astype(np.float32)
            hh, ww = min(y.shape[0], u.shape[0]), min(y.shape[1], u.shape[1])
            y, u, v = y[:hh, :ww], u[:hh, :ww] - 128, v[:hh, :ww] - 128
            if not frame.full_range:
                y = (y - 16) * 1.164
            if frame.bt709:
                r, g, b = y + 1.5748 * v, y - 0.1873 * u - 0.4681 * v, y + 1.8556 * u
            else:
                r, g, b = y + 1.402 * v, y - 0.344 * u - 0.714 * v, y + 1.772 * u
            rgb = np.clip(np.dstack([r, g, b]), 0, 255).astype(np.uint8)
        else:
            arr = frame.planes[0]
            if arr.ndim == 2:   # (h, bytes per line)
                arr = arr[:, : w * 4].reshape(h, w, 4)
            sub = arr[::step, ::step]
            if frame.fmt in (BGRA, BGRX):
                rgb = sub[..., [2, 1, 0]]
            else:
                rgb = sub[..., :3]
            rgb = np.ascontiguousarray(rgb)
    except (IndexError, ValueError):
        return None
    rgb = np.ascontiguousarray(rgb)
    hh, ww = rgb.shape[:2]
    return QImage(rgb.data, ww, hh, ww * 3, QImage.Format.Format_RGB888).copy()
