"""Render the application icon (assets/lumina.ico) from lumina.ui.icons.app_icon()."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtCore import QSize
    app = QGuiApplication(sys.argv[:1])  # noqa: F841
    from lumina.ui.icons import app_icon
    out = ROOT / "assets"
    out.mkdir(exist_ok=True)
    pm = app_icon().pixmap(QSize(256, 256))
    if not pm.save(str(out / "lumina.ico"), "ICO"):
        raise SystemExit("Qt could not write ICO")
    pm.save(str(out / "lumina.png"), "PNG")
    print("wrote", out / "lumina.ico")


if __name__ == "__main__":
    main()
