# PyInstaller build configuration for Lumina (one-folder build: dist/Lumina/Lumina.exe)
#   pyinstaller lumina.spec --noconfirm --clean
# -*- mode: python ; coding: utf-8 -*-

from PyInstaller.utils.hooks import collect_dynamic_libs, collect_submodules

hiddenimports = (
    collect_submodules("lumina")
    + collect_submodules("OpenGL.platform")
    + collect_submodules("OpenGL.arrays")
    + collect_submodules("OpenGL_accelerate")
    + collect_submodules("pythonosc")
    + ["OpenGL.GL", "PySide6.QtMultimedia", "rtmidi", "rtmidi._rtmidi"]
)

# PyAV ships FFmpeg as DLLs next to the package (delvewheel); make sure they are bundled.
# python-rtmidi is a compiled extension. The NDI runtime is NOT bundled (NDI license): Lumina finds
# an installed NDI 6 runtime, or a Processing.NDI.Lib.x64.dll placed in <app>/ndi (see docs/EXTENSIONS.md).
binaries = collect_dynamic_libs("av") + collect_dynamic_libs("rtmidi")
# onnxruntime-directml (Person Cutout) incl. DirectML.dll. The model itself is NOT bundled: Robust Video Matting
# is GPL-3.0. Users put it into %APPDATA%\Lumina\models (tools/get_matting_model.py, docs/BUILD.md).
binaries += collect_dynamic_libs("onnxruntime")

datas = [
    ("plugins", "plugins"),          # example effect plugins (user plugins go to %APPDATA%\Lumina\plugins)
    ("assets/lumina.png", "assets"),
]

# Large Qt modules Lumina does not use.
excludes = [
    "tkinter", "matplotlib", "PIL", "pytest",
    "sympy", "mpmath", "onnxruntime.transformers", "onnxruntime.quantization", "onnxruntime.tools",  # not needed to run models
    "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtWebEngineQuick", "PySide6.QtWebChannel",
    "PySide6.QtQuick", "PySide6.QtQml", "PySide6.QtQuickWidgets", "PySide6.QtQuick3D", "PySide6.QtPdf",
    "PySide6.QtPdfWidgets", "PySide6.Qt3DCore", "PySide6.Qt3DRender", "PySide6.QtCharts",
    "PySide6.QtDataVisualization", "PySide6.QtGraphs", "PySide6.QtDesigner", "PySide6.QtSql",
    "PySide6.QtTest", "PySide6.QtBluetooth", "PySide6.QtNfc", "PySide6.QtPositioning", "PySide6.QtLocation",
    "PySide6.QtSensors", "PySide6.QtSerialPort", "PySide6.QtRemoteObjects", "PySide6.QtScxml",
    "PySide6.QtTextToSpeech", "PySide6.QtWebSockets", "PySide6.QtHttpServer",
]

a = Analysis(
    ["main.py"],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Lumina",
    icon="assets/lumina.ico",
    console=False,          # windowed app; logs go to %APPDATA%\Lumina\lumina.log
    debug=False,
    strip=False,
    upx=False,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="Lumina",
)
