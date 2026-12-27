# Windows-EXE erstellen

## Einfachster Weg

Doppelklick auf **`build.bat`** im Projektordner. Das Skript

1. legt bei Bedarf eine virtuelle Umgebung `.venv` (Python 3.12) an,
2. installiert alle Abhängigkeiten aus `requirements-dev.txt`,
3. führt die Tests aus,
4. erzeugt das Programm-Icon,
5. baut mit PyInstaller nach **`dist\Lumina\Lumina.exe`**.

Den kompletten Ordner `dist\Lumina` kann man auf jeden Windows-10/11-PC (64 bit) kopieren und dort
`Lumina.exe` per Doppelklick starten – **Python muss dort nicht installiert sein**.

Optionen (PowerShell):

```powershell
powershell -ExecutionPolicy Bypass -File build.ps1 -SkipTests   # ohne Tests
powershell -ExecutionPolicy Bypass -File build.ps1 -Zip         # zusätzlich dist\Lumina-win64.zip
```

## Voraussetzungen auf dem Build-Rechner

- Windows 10/11 64 bit
- Entweder [uv](https://docs.astral.sh/uv/) (empfohlen, lädt Python 3.12 automatisch) **oder** eine
  Python-3.12-Installation (`py -3.12`).

## Was wird mitgeliefert?

| Komponente | Wie |
|---|---|
| Python-Laufzeit | PyInstaller bündelt den Interpreter |
| Qt / PySide6 | PyInstaller-Hooks; ungenutzte Qt-Module (WebEngine, Quick, 3D …) sind in `lumina.spec` ausgeschlossen |
| **FFmpeg** | steckt als DLLs im PyAV-Wheel (`av.libs`), wird über `collect_dynamic_libs("av")` eingesammelt – keine separate FFmpeg-Installation nötig |
| OpenGL | Systemtreiber (OpenGL ≥ 3.3, praktisch jede GPU seit ~2012); PyOpenGL + Beschleuniger werden gebündelt |
| MIDI / OSC | `python-rtmidi` (inkl. nativer Erweiterung) und `python-osc` werden gebündelt |
| Kameras | Qt Multimedia (Windows Media Foundation) – nichts zusätzlich nötig |
| Hardware-Encoder | über die FFmpeg-DLLs von PyAV (QSV/NVENC/AMF funktionieren, wenn Treiber + GPU sie unterstützen; sonst x264) |
| **NDI** | **nicht** gebündelt (Lizenz der NDI-Runtime). Anwender installieren die *NDI Tools*/*NDI Runtime*, oder legen `Processing.NDI.Lib.x64.dll` in `dist\Lumina\ndi\` (Weitergabe nur gemäß NDI-Lizenzbedingungen) |
| Person Cutout | `onnxruntime-directml` inkl. `DirectML.dll` wird gebündelt (ca. 60 MB). Das **Modell** ist **nicht** enthalten (Robust Video Matting, GPL-3.0): `tools\get_matting_model.py` lädt es nach `%APPDATA%\Lumina\models`, auf anderen PCs die Datei dorthin kopieren |
| Beispiel-Plugins | Ordner `plugins` |

## Warum „One-Folder“ statt einer einzelnen Datei?

Eine Ein-Datei-EXE müsste bei jedem Start ~300 MB in einen Temp-Ordner entpacken (langsamer Start,
Virenscanner-Fehlalarme). Der Ordner-Build startet sofort. Wer dennoch eine Einzeldatei möchte: in `lumina.spec`
die `COLLECT`-Stufe entfernen und `a.binaries, a.datas` direkt an `EXE(...)` übergeben (`exclude_binaries=False`).

## Fehlersuche

- **Selbsttest auf dem Zielrechner**: `Lumina.exe --selftest C:\Pfad\zu\Testvideos` prüft FFmpeg-Decoding,
  OpenGL, alle Effekte, Plugins, Clip-Grid/Spaltenwechsel, Mapping, eine kurze Testaufnahme, OSC/MIDI-Module,
  Kameras und die NDI-Runtime und schreibt das Ergebnis nach `%APPDATA%\Lumina\selftest.txt`
  (Exit-Code 0 = alles in Ordnung).
- Log: `%APPDATA%\Lumina\lumina.log`
- „OpenGL 3.3 is required“: Grafiktreiber aktualisieren (bei Remote-Desktop-Sitzungen steht oft nur OpenGL 1.1 zur Verfügung).
- Konsolen-Build zum Debuggen: in `lumina.spec` `console=True` setzen und neu bauen.
- GL-Fehlerprüfung aktivieren: Umgebungsvariable `LUMINA_GL_DEBUG=1`.
- Bildfehler/Abstürze beim Video-Upload mit exotischen Treibern: `LUMINA_NO_PBO=1` schaltet auf direkte Uploads.
- Person Cutout: `LUMINA_RVM_MODEL=C:\Pfad\modell.onnx` (anderer Ort), `LUMINA_MATTING_CPU=1` (ohne GPU, langsam).
- NDI-DLL an anderem Ort: `LUMINA_NDI_DLL=C:\Pfad\Processing.NDI.Lib.x64.dll`.
