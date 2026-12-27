# Lumina – Video Mixer & Projection Mapping

Lumina ist eine modulare Echtzeit-Videomixer- und Projection-Mapping-Software für Windows
(Python · PySide6 · OpenGL 3.3 · FFmpeg/PyAV).

## Funktionen (Version 0.2)

| Bereich | Umfang |
|---|---|
| **Media Library** | Import einzeln/mehrfach/Ordner/Drag & Drop · Standbild-Thumbnails · Suche · MP4, MOV, AVI, MKV, WebM, PNG, JPG, GIF, WebP (inkl. animiert) · **Webcams, USB-Kameras, Capture-Cards, NDI-Quellen, GoPro (WLAN), Folder Player** als Live-Eingänge |
| **Clip-Grid** | Resolume-artiges Raster aus Layern × Spalten · Live-Vorschau, Badges (Typ, FX, aktiv) · Spalten starten · Clips verschieben/kopieren/duplizieren/löschen per Drag & Drop und Tastatur · Zellgröße einstellbar |
| **Mixer / Layer** | Opacity, Blend Modes (Normal, Add, Multiply, Screen, Overlay, Difference, Lighten, Darken, Negate, Exclusion) pro Layer und optional pro Clip · Lautstärke/Mute · Transitions (Cut, Crossfade, Fade to Black/White, Dissolve) mit Dauer · **A/B-Crossfader** |
| **Transform** | Position, Skalierung (uniform/X/Y), Rotation, Anker pro Clip · Regler + Zahlenfelder · Maus-Gizmo in der Vorschau |
| **Effects** | **50 GPU-Effekte** (Farbe, Key & Mask, LUT-Import, Stylize, Feedback/Zeit, Glitch, Distort, Geometrie, Strobe mit Sicherheitslimit) · verkettbar · Presets · Plugin-Effekte |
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

## Person Cutout (Person freistellen)

*Add Effect → Key & Mask → Person Cutout* stellt Personen in **Live-Quellen** (GoPro, Kamera, NDI, Folder Player)
per neuronalem Netz frei. Der Hintergrund wird transparent, alle folgenden Effekte wirken nur auf die Person.

1. **Einmalig das Modell installieren** (nicht enthalten, Lizenz GPL-3.0):
   `.venv\Scripts\python.exe tools\get_matting_model.py`. Auf PCs ohne Python die Datei
   `rvm_mobilenetv3_fp16.onnx` nach `%APPDATA%\Lumina\models` kopieren.
2. Den Effekt **an den Anfang** der Kette setzen: Die Maske gehört zum unverzerrten Kamerabild.
3. **Vor dem Auftritt einmal starten.** Der allererste Lauf bereitet das Modell vor (bis ca. 1 Minute); solange gilt
   *On Failure*. Der Status steht in der Effektkarte.

| Regler | Wirkung |
|---|---|
| Show | Person · Mask (Fläche in *Mask / Line Color*) · Outline (nur Kontur, *Line Width*) |
| Threshold / Softness | ab wann etwas zur Person zählt / wie weich der Rand ist |
| Edge Shift | Rand enger (−) oder weiter (+) |
| Smoothing | beruhigt flackernde Ränder, zieht bei schneller Bewegung nach |
| Mask Rate (max) | begrenzt die Masken pro Sekunde und damit die GPU-Last |
| On Failure | Originalbild oder nichts, wenn das Modell nichts liefert |

Bild und Maske werden immer gemeinsam gezeigt. Die Person läuft deshalb mit der Geschwindigkeit des Modells: auf einer
Intel Iris Plus ca. 17 Bilder/s mit mindestens 60 ms zusätzlicher Verzögerung. Alles andere läuft mit voller Bildrate.
Dunkle Bilder werden nur für das Modell automatisch aufgehellt; mehr Licht auf der Person hilft trotzdem.

## Folder Player (Video-Ordner als Quelle)

Live-Eingang-Symbol der Media Library (oder Rechtsklick auf eine leere Grid-Zelle → *Insert live input*)
→ **Folder Player…** → Ordner wählen. Alle Videos des Ordners **inkl. Unterordner** laufen in zufälliger
Reihenfolge endlos (jeder Clip einmal, bevor sich etwas wiederholt; nie zweimal direkt hintereinander).

- Neue Dateien werden alle 5 s erkannt (sobald sie sich nicht mehr ändern), gelöschte fallen heraus.
- Der nächste Clip wird im Hintergrund vorgeladen – keine schwarzen Frames, kein Ruckeln beim Wechsel.
- Inspector → *Folder player*: **Crossfade** 0–3 s, **Random start point** (lange Clips starten an
  zufälliger Stelle), **Max duration** min–max (z. B. 20–60 s, pro Clip zufällig), **Skip**, **Pause**.
- Ton ist immer stumm (wird gar nicht dekodiert).
- Defekte Dateien werden übersprungen und im Log (`%APPDATA%\Lumina\lumina.log`) protokolliert.
- Wie eine Kamera: ein Ordner wird **einmal** dekodiert, egal wie viele Grid-Zellen ihn nutzen; jede
  Zelle hat ihre eigenen Effekte. Skip / Pause / Crossfade sind per MIDI/OSC steuerbar
  (`media:<uid>:skip | paused | crossfade`).

## Showbetrieb (stundenlang, unbeaufsichtigt)

- **Flash Guard** (*Edit → Flash Guard*, Standard: an): begrenzt schnelle Helligkeitswechsel des
  **gesamten Bildes** auf höchstens 3 Blitze pro Sekunde – egal, ob sie vom Strobe-Effekt, von
  LFO-modulierter Deckkraft, Flicker-Effekten, schnellen Clip-Wechseln oder blinkenden Videos kommen.
  Gemessen wird wie in WCAG 2.x (relative Luminanz, ≥ 10 % Änderung, ganzes Bild + vier Viertel).
  Ist das Kontingent verbraucht, wird der nächste Wechsel weich gedämpft, bis wieder Platz ist.
  Läuft komplett auf der GPU. *Edit → Flash Safety Limit…* setzt die Rate (der Guard erlaubt nie mehr als 3).
  Solange der Guard eingreift, zeigt die Statusleiste „⚡ flash guard“.
- **Kamera fällt aus** (abgesteckt, Treiberfehler, liefert keine Bilder mehr): Lumina verbindet sich
  automatisch neu und versucht es alle 2 s weiter; bis dahin bleibt das letzte Bild stehen.
  Die Kamera läuft in einem eigenen Thread – Öffnen, Schließen und Neuverbinden lassen das Bild nie ruckeln.
- **Spaltenwechsel ohne Neustart**: Kamera und Ordner-Player laufen nach dem letzten Clip noch 20 s
  weiter. Wer zwischen Spalten hin- und herschaltet, bekommt sie sofort wieder (kein Schwarzbild,
  der Ordner-Player spielt einfach weiter).
- **Audiogerät fällt aus** (Ausgang oder Analyse-Eingang): automatisch neu geöffnet. Wechselt Windows
  das Standardgerät, zieht Lumina mit. Fehlt das gewählte Eingangsgerät, wird vorübergehend das
  Standardgerät benutzt und später wieder zurückgeschaltet.
- **Kein Bildschirm-Standby** (*Edit → Prevent Display Sleep*, Standard: an): kein Monitor-Standby,
  kein Ruhezustand, kein Bildschirmschoner, solange Lumina läuft.
- **Letzter Zustand nach Neustart** (*Edit → Restore Last State on Startup*, Standard: an): Die Show
  wird laufend gesichert (`%APPDATA%\Lumina\last_state.lumina`, wenige Sekunden nach jeder Änderung,
  mindestens alle 30 s). Nach einem Neustart, Absturz oder Stromausfall öffnet Lumina sie genau so,
  wie sie war (gestartete Spalten, Crossfader, Mapping, Ordner-Player …), ohne Rückfrage-Dialog.
  Ungesicherte Änderungen bleiben als „ungespeichert“ markiert; *Save* speichert ins Originalprojekt.
  Mit `--no-restore` startet Lumina leer.
- **Statusleiste**: fps, Renderzeit, RAM (rot bei < 85 % der Ziel-fps). Der Tooltip zeigt Details:
  Speicherzuwachs seit Start, GPU-Objekte, Threads, Handles, Audio-Status, Autosave.
- **Lasttest**: `.venv\Scripts\python.exe tools\soak_test.py --hours 4 --out soak_output` spielt
  stundenlang eine wechselnde Show (Ordner-Player, Kamera, alle Effekte, Spaltenwechsel, Mapping, NDI,
  Aufnahmen) und schreibt `soak.csv` + `report.txt` (Leck-Steigungen, fps, Ruckler > 150 ms mit
  auslösender Aktion und Call-Stack, Ergebnis PASS/FAIL).
- Effekt-Shader werden nach dem Start im Hintergrund vorkompiliert (ein Effekt pro Frame, nur wenn
  Zeit übrig ist) – ein Effekt live hinzuzufügen ruckelt nicht.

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
  inputs/               Live-Eingänge: Kameras, GoPro (WLAN), Folder Player, gemeinsamer LiveHub (ein Gerät = eine Capture)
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
