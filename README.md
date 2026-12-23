# Lumina – Video Mixer & Projection Mapping

Lumina ist eine modulare Echtzeit-Videomixer- und Projection-Mapping-Software für Windows
(Python · PySide6 · OpenGL 3.3 · FFmpeg/PyAV).

## Funktionen (Version 0.2)

| Bereich | Umfang |
|---|---|
| **Media Library** | Import einzeln/mehrfach/Ordner/Drag & Drop · Standbild-Thumbnails · Suche · MP4, MOV, AVI, MKV, WebM, PNG, JPG, GIF, WebP (inkl. animiert) · **Webcams, USB-Kameras, Capture-Cards, NDI-Quellen, GoPro (WLAN)** als Live-Eingänge |
| **Clip-Grid** | Resolume-artiges Raster aus Layern × Spalten · Live-Vorschau, Badges (Typ, FX, aktiv) · Spalten starten · Clips verschieben/kopieren/duplizieren/löschen per Drag & Drop und Tastatur · Zellgröße einstellbar |
| **Mixer / Layer** | Opacity, Blend Modes (Normal, Add, Multiply, Screen, Overlay, Difference, Lighten, Darken, Negate, Exclusion) pro Layer und optional pro Clip · Lautstärke/Mute · Transitions (Cut, Crossfade, Fade to Black/White, Dissolve) mit Dauer · **A/B-Crossfader** |
| **Transform** | Position, Skalierung (uniform/X/Y), Rotation, Anker pro Clip · Regler + Zahlenfelder · Maus-Gizmo in der Vorschau |
| **Effects** | **47 GPU-Effekte** (Farbe, Key & Mask, LUT-Import, Stylize, Feedback/Zeit, Glitch, Distort, Geometrie, Strobe mit Sicherheitslimit) · verkettbar · Presets · Plugin-Effekte |
| **Sync & Modulation** | BPM-Clock (manuell, Tap, ÷2/×2, Resync) · Audio-FFT (Bass/Mitten/Höhen/Lautstärke/Beat) aus Mix oder Eingangsgerät · LFOs · jeder Parameter modulierbar (Stärke, Min/Max, Glättung, Invert) |
| **Steuerung** | MIDI (Learn, Fader/Knöpfe/Noten, Toggle/Trigger) · OSC In/Out mit festen und frei lernbaren Adressen |
| **NDI** | NDI In (Discovery, mehrere Layer teilen einen Empfänger) · beliebig viele NDI Outs (Komposition, Beamer-Ausgang oder Layer; Name, Auflösung, FPS) |
| **Recording** | Komposition, Beamer-Ausgang und/oder einzelne Layer · H.264 (Hardware-Encoder QSV/NVENC/AMF oder x264), ProRes, HAP · Audio · Pause |
| **Mapping** | Rechteck/Ellipse/Polygon · Corner-Pin, Perspektiv-Warp · Undo/Redo · Testbild · pro Fläche Komposition oder einzelner Layer als Quelle |
| **Output** | Display-Erkennung · Vollbild/Fenster · unabhängig vom Hauptfenster |
| **Projekte** | `.lumina` (JSON, Format v2) speichert alles oben Genannte · **Projekte aus Version 0.1 werden automatisch übernommen** |

Ausführliche Beschreibung aller neuen Funktionen und Schnittstellen: [docs/EXTENSIONS.md](docs/EXTENSIONS.md).

## Schnellstart (aus dem Quellcode)

```powershell
uv venv .venv --python 3.12          # oder: py -3.12 -m venv .venv
uv pip install --python .venv\Scripts\python.exe -r requirements-dev.txt
.venv\Scripts\python.exe main.py
```

Die EXE wird mit `build.bat` (Doppelklick) erzeugt – siehe [docs/BUILD.md](docs/BUILD.md).

## Bedienung in Kürze

1. **Medien importieren**: `Ctrl+I`, Drag & Drop aus dem Explorer oder Ordner ins Library-Panel ziehen.
   Kameras und NDI-Quellen über das Kamera-Symbol der Library.
2. **Clips anlegen**: Medium aus der Library auf eine Zelle im *Clips*-Grid ziehen (oder Doppelklick → aktueller
   Layer). **Klick auf eine Zelle startet den Clip**, Klick auf einen Spaltenkopf startet die ganze Spalte.
3. **Layer mischen** im Layer-Kopf links im Grid: Opacity, Blend Mode, Lautstärke; Transition oben im Grid.
4. **Clip bearbeiten** rechts unter *Clip & Effects*: Transform, Effekte (*Add Effect*), Playback.
   Transform auch direkt mit der Maus in der Composition-Ansicht.
5. **Takt & Crossfader** in der Transport-Leiste oben (BPM, Tap, A/B-Crossfader).
6. **Rechtsklick auf jeden Regler**: *Modulate…* (LFO/Beat/Audio), *MIDI / OSC Learn*, OSC-Befehl kopieren.
7. **Mapping** (Tab *Mapping* bzw. `F2`): Form zeichnen (`R`, `E`, `P`), mit `V` bearbeiten, `W` = Perspektive.
   Medium aus der Library auf eine Fläche ziehen → Fläche bekommt einen eigenen Layer.
8. **Output** (Dock *Output*): Beamer wählen, *Open Output* (`Ctrl+Shift+O`). **NDI** und **Record** haben eigene Docks.

Alle Tastenkürzel: *Help → Keyboard Shortcuts*.

## GoPro (WLAN) vor dem Auftritt verbinden

Getestet für die HERO9 Black (Open GoPro HTTP API). Die GoPro verhält sich in Lumina wie eine Webcam:
alle Effekte, Mix-Effekte und Transform funktionieren, mehrere Clips teilen sich einen Stream.

1. **GoPro einschalten**, *Einstellungen → Verbindungen → Drahtlose Verbindungen* einschalten.
   Beim ersten Mal den Rechner koppeln (*Gerät verbinden → GoPro Quik*), WLAN-Name und Passwort stehen
   unter *Kamerainfo*.
2. **Rechner mit dem WLAN der GoPro verbinden.** Dort gibt es kein Internet; der Rechner bekommt eine
   Adresse `10.5.5.x`. **VPN trennen** (z. B. Avira Phantom VPN) – ein aktives VPN leitet den Stream um.
3. **Verbindung prüfen** (empfohlen, ca. 25 s):
   `.venv\Scripts\python.exe tools\gopro_probe.py 10` – das Skript zeigt, ob die Kamera antwortet,
   ob UDP-Pakete auf Port 8554 ankommen und ob sie sich dekodieren lassen (Protokoll in
   `tools\gopro_probe.log`). Es ändert keine Einstellungen.
4. **In Lumina**: Kamera-Symbol der Media Library → *Cameras & capture devices* → **GoPro (WLAN)**,
   dann wie eine Webcam in eine Zelle ziehen. Der Stream startet erst, wenn ein Clip läuft, und stoppt,
   wenn kein Clip ihn mehr nutzt oder Lumina beendet wird.
5. **Status**: Die Kachel in der Library zeigt *connecting… / live / signal lost* und den Akkustand
   (Tooltip: Auflösung, fps, Grund bei Problemen); Statuswechsel erscheinen in der Statusleiste.
   Lumina sendet alle 3 s ein Keep-alive und verbindet sich nach einem Abbruch selbst neu.

Wenn *connecting… (no video on UDP 8554 (firewall / VPN?))* stehen bleibt: Die Kamera antwortet, aber
ihr Videostream kommt nicht an. Dann eingehendes UDP 8554 für das GoPro-WLAN erlauben (Windows-Firewall
**und** ggf. die Firewall der Sicherheitssoftware) und das VPN prüfen. Nur ein Programm kann Port 8554
gleichzeitig nutzen – vorher `ffplay` schließen.

Latenz: Lumina puffert nicht und zeigt immer das neueste Bild; hinkt die Dekodierung hinterher, werden
Zwischenbilder verworfen, bis sie aufgeholt hat. Gemessen mit simuliertem Stream: ~0,1 s vom Bild bis
Lumina, ohne Drift. Dazu kommt die Verzögerung der Kamera selbst.

## Projektstruktur

```
main.py                 Einstiegspunkt (Quellcode & PyInstaller)
lumina/
  app.py                Bootstrap, OpenGL-Konfiguration, Services (Engines)
  session.py            Gesamter Dokumentzustand (aggregiert alle Modelle)
  core/                 Parameter-Specs, Enums (Blend/Fit), Pfade, Logging, IDs
  media/                Library-Modell, Datei-Analyse (probe), Thumbnail-Service
  playback/             Decoder-Threads (PyAV), Bild-/GIF-Quellen, Clock, Audio-Mixer, Source-Registry
  layers/               Layer-Modell (Clips pro Spalte, Transitions), LayerStack (Deck)
  clips/                Clip-Modell, Transform
  mixing/               A/B-Crossfader
  inputs/               Live-Eingänge: Kameras, GoPro (WLAN), gemeinsamer LiveHub (ein Gerät = eine Capture)
  ndi/                  NDI-Runtime-Bindung (ctypes), Receiver + Discovery, Sender/Outputs
  sync/                 BPM-Clock, Tap Tempo
  audio/                Audio-Analyse (FFT-Bänder, Onset)
  modulation/           Modulatoren (LFO, Beat, Audio, MIDI, OSC) und ihre Anwendung beim Rendern
  control/              Parameter-Adressen, MIDI-/OSC-Mappings, Learn, MIDI-Eingang, OSC-Bridge
  capture/              FrameTap (GPU-Readback), Recording (PyAV-Encoder)
  effects/              Effekt-Definitionen (GLSL + Parameter + Hooks), Presets, Plugin-Loader
  render/               OpenGL-Helfer, Shader, RenderEngine, Texture-Views, Output-Fenster
  mapping/              Surface (Form + Warp), Geometrie/Homographie, MappingModel (+Undo)
  output/               Display-Erkennung, Output-Konfiguration und -Fenster
  project/              Projektdatei speichern/laden (versioniert)
  ui/                   Theme, Icons, Widgets und alle Panels
plugins/                Beispiel-Effekt-Plugin
tests/                  pytest (Decoder, Formate, GPU-Pipeline, Clips, Effekte, Steuerung, Recording,
                        Live-Eingänge, UI, Kompatibilität alter Projekte)
tools/                  Testmedien-Generator, GUI-Smoke-Test, Profiler, Icon
docs/                   Architektur, Erweiterungen/Schnittstellen, Build-Anleitung
```

Details: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) (Architektur) und
[docs/EXTENSIONS.md](docs/EXTENSIONS.md) (Clip-Grid, Transform, NDI, MIDI/OSC-Adressen, Modulation, Effekt-API,
Recording, Projektformat v2).

## Tests

```powershell
.venv\Scripts\python.exe tools\make_test_media.py   # einmalig: erzeugt testmedia/
.venv\Scripts\python.exe -m pytest tests -q          # Unit-, GPU-, UI- und Kompatibilitätstests
                                                     # (test_live nutzt Webcam/NDI, falls vorhanden)
.venv\Scripts\python.exe tools\smoke_test.py 15      # kompletter GUI-Durchlauf mit Screenshots
```

Logdatei: `%APPDATA%\Lumina\lumina.log`

**NDI** benötigt die NDI Runtime (z. B. über die kostenlosen *NDI Tools*); sie wird aus Lizenzgründen nicht
mitgeliefert. Ohne Runtime laufen alle anderen Funktionen normal.
