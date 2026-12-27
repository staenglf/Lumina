# Architektur

## Leitprinzipien

1. **Modelle sind reiner Zustand** (`Session`, `Layer`, `Surface`, …) und kennen weder GPU noch Widgets.
   Sie melden Änderungen über Qt-Signale.
2. **Engines beobachten Modelle**: `PlaybackManager` (Decoder pro Layer), `RenderEngine` (GPU),
   `AudioEngine`, `OutputManager`. Die UI ändert ausschließlich Modelle – nie Engines direkt.
3. **Alles Bildverarbeitende läuft auf der GPU**, die CPU dekodiert nur.
4. **Erweiterungspunkte sind Registries** (Effekte, Quellen-Typen, Blend Modes) statt `if/else`-Ketten.

```
            ┌──────────────────── UI (lumina/ui) ────────────────────┐
            │ Library · Preview · Clip-Grid · Inspector · Transport  │
            │ Mapping-Editor · Output/NDI/Record · Audio/Control/Mod │
            └───────┬───────────────────────────────────────┬────────┘
                    │ ändert nur Modelle                     │ zeigt Texturen
                    ▼                                        │
  ┌─────────────────────── Session (Modelle) ───────────────────────┐
  │ MediaLibrary · LayerStack(Layer→Clips) · Crossfader · Clock     │
  │ Modulation · Control(MIDI/OSC) · AudioSettings · NdiOutputs     │
  │ RecordSettings · MappingModel · OutputConfig · Presets          │
  └───┬──────────────┬──────────────┬──────────────┬────────────────┘
      │ Signale      │              │              │
      ▼              ▼              ▼              ▼
 PlaybackManager  RenderEngine   ControlManager  AudioAnalyzer ◄── AudioEngine (Mix-Tap) / Eingangsgerät
 (Decoder/Clip,   (Offscreen-GL, (MIDI-Thread,   │
  LiveHub für      60-Hz-Deadline, OSC-Thread)   └─► ModulationEngine (beim Rendern ausgewertet)
  Kamera/NDI)      FrameTaps) ──► OutputWindow · NdiOutputManager · RecordManager
```

## Wichtige technische Entscheidungen

| Entscheidung | Begründung |
|---|---|
| **PyAV statt ffmpeg-Subprozess** | Direkter Zugriff auf dekodierte Planes ohne Pipe-Kopien; das Wheel bringt die FFmpeg-DLLs mit → kein separates FFmpeg bei Nutzern. |
| **Ein Decoder-*Thread* pro Video, kein Prozess** | FFmpeg gibt beim Dekodieren den GIL frei; Threads teilen Speicher, Frames müssen nicht serialisiert werden. Codec-interne Multithreads (`thread_type=AUTO`). |
| **YUV 4:2:0 wird roh hochgeladen**, Farbkonvertierung im Shader (BT.601/709, Limited/Full Range) | Spart pro Frame und Layer einen teuren CPU-`swscale`-Durchlauf und ~60 % Upload-Bandbreite gegenüber RGBA. |
| **Ein zentraler OpenGL-3.3-Core-Offscreen-Kontext** + `AA_ShareOpenGLContexts` | Layer, Effekte, Komposition und Mapping werden genau einmal pro Takt gerendert; Vorschau, Editor und Beamer-Fenster zeigen nur noch geteilte Texturen. Der Output ist damit unabhängig vom Hauptfenster. GL-Fences synchronisieren die Kontexte. |
| **Effekte = GLSL-Funktion + `ParamSpec`s** | Uniforms und UI-Regler werden automatisch generiert. Ein neuer Effekt sind ~10 Zeilen; Plugins brauchen keinen Zugriff auf GL-Code. |
| **Ping-Pong-Framebuffer** für Effektketten und Blend Modes | Blend Modes wie Overlay/Difference brauchen den Hintergrund als Textur; fixed-function Blending reicht nicht. |
| **Mapping: Stencil-Maske + Homographie pro Pixel** | Das Polygon (auch konkav/selbstüberschneidend) wird per Stencil-Invert maskiert; der Fragment-Shader rechnet die *inverse* Homographie des Warp-Vierecks → perspektivisch exakt (keine Dreiecks-Affin-Artefakte). |
| **Mapping-Koordinaten normalisiert (0–1)** im Output-Canvas, Canvas = native Auflösung des gewählten Displays | Projekt bleibt gültig, wenn sich die Beamer-Auflösung ändert; Rotationen rechnen im Pixelraum (kein Verzerren bei 16:9). |
| **Pro Fläche: Komposition *oder* ein Layer als Quelle** | Flächen nutzen damit automatisch alle Layer-Funktionen (Loop, Play/Pause, Effekte, Opacity, Blend). „Medium auf Fläche ziehen“ erzeugt einen eigenen (in der Komposition ausgeblendeten) Layer. |
| **Audio: eigener Thread, Cursor-basiertes Mischen** | Jeder Layer hat einen Sample-Cursor, der lückenlos weiterläuft und nur bei Drift (>80 ms, Pause, Seek) auf die Video-Clock resynchronisiert. |
| **Overlays als Raster-Kind-Widget** über der GL-View | `QPainter` direkt auf `QOpenGLWidget` blockiert (~15 ms) bis die GPU fertig ist – gemessen und behoben. |
| **Clip = Quelle + Effekte + Transform + Playback**, Layer = Mischkanal | Wie Resolume: Spalten wechseln Inhalte, Layer-Einstellungen bleiben. Transitions und Crossfader mischen zwei Clip-Texturen im Layer-Shader in einem Pass. |
| **Ein Gerät, eine Capture** (`LiveHub`, Referenzzählung, geteilte Textur) | Eine Webcam lässt sich unter Windows meist nur einmal öffnen; mehrere Layer mit derselben Kamera kosten so weder Gerät noch Upload doppelt. |
| **Modulation zur Renderzeit** statt Werte zu überschreiben | Gespeicherte Werte bleiben stabil (Projekt, Undo, UI), Modulation ist jederzeit abschaltbar. |
| **Eine Adresse pro Parameter** (`control/targets.py`) | Modulation, MIDI, OSC und Kontextmenüs teilen einen Mechanismus; neue Parameter sind automatisch steuerbar. |
| **FrameTap: GPU-Skalierung + asynchroner PBO-Readback** | NDI-Out und Recording blockieren das Rendering nicht; für H.264 rechnet die GPU gleich nach NV12 um (⅜ der Datenmenge, kein CPU-swscale). |
| **PBO-Uploads, Zero-Copy-Frames, GIL-haltende Kopie** | Direkte `glTexSubImage2D` aus dem RAM blockierten auf dem iGPU ~0,85 ms pro 1080p-Plane; ctypes-Aufrufe, die den GIL abgeben, warteten bis 5 ms auf Decoder-Threads. |
| **Eine UI-Uhr für periodische Repaints** | Fenster mit `QOpenGLWidget` werden bei jedem Repaint komplett per GL zusammengesetzt; getrennte Timer kosteten bis zu 10 fps. |
| **Deadline-Timer statt fester Intervalle** | Konstante Bildrate unabhängig von der Renderdauer; bei Überlast kein „Aufholen“. |
| **Projektformat JSON mit `version` + `migrate()`** | Lesbar, diff-bar, abwärtskompatibel erweiterbar. Medienpfade absolut **und** relativ zum Projekt. |

## Datenfluss eines Frames

1. Decoder-Thread: `demux → decode → FrameData(Y,U,V planes, pts)` in eine Queue (8 Frames, bis 48 wenn Audio
   hinterherhängt). Beim Loop läuft die Zeitachse monoton weiter (`epoch`), daher nahtlos.
2. `RenderEngine.render()` (GUI-Thread, 60 Hz): Modulation auswerten (LFO/Beat/Audio/MIDI/OSC), Transitions
   fortschreiben, pro benötigtem Clip `source.current_frame()` → bei neuem Frame Kopie in einen gemappten PBO
   (alle Clips gesammelt) → Textur-Upload → Convert-Pass → Effekt-Passes (mit Feedback/History) → Clip-Textur.
3. Layer-Pass: aktiver Clip (und während Transition/Crossfader der zweite) mit Fit + Transform in den
   Layer-Canvas; danach Composite-Pass je sichtbarem Layer (Opacity, Blend Mode), dann die
   Composition-Effektkette (`session.master_fx`) auf dem Mix.
4. Output-Pass: pro Fläche Stencil-Maske + Surface-Shader; ohne Mapping die Komposition (Fit).
5. FrameTaps (NDI, Recording) lesen asynchron zurück; Fence → Views/Output-Fenster zeichnen die Texturen;
   `frame_rendered` treibt die UI-Uhr.

## Erweitern – Rezepte

### Neuer Effekt
In `lumina/effects/builtin.py` (oder als Plugin-Datei in `%APPDATA%\Lumina\plugins\`):
```python
register_effect(EffectDefinition(
    id="mirror", name="Mirror", category="Distort",
    params=(ChoiceParam("axis", "Axis", ("Horizontal", "Vertical")),),
    glsl="""
vec4 effect(sampler2D t, vec2 uv) {
    if (p_axis == 0) uv.x = 0.5 - abs(uv.x - 0.5); else uv.y = 0.5 - abs(uv.y - 0.5);
    return texture(t, uv);
}"""))
```
UI, Presets und Projekt-Speicherung funktionieren automatisch. Mehrpass-Effekte: `passes=2` und `u_pass` abfragen.

### Neue Eingangsquelle (Spout, Screen Capture, Generator)
Für Live-Geräte `SharedCapture` ableiten und mit `HUB.register_kind(...)` registrieren (Beispiele: Kamera,
NDI) – Details und Code in [EXTENSIONS.md](EXTENSIONS.md#3-eingänge). Für dateiartige Quellen weiterhin
`MediaSource` implementieren und `register_source_kind(kind, factory)` aufrufen.

### Steuerung (MIDI / OSC / Automation)
Jeder Parameter und jede Aktion hat eine Adresse (`layer:<uid>:opacity`, `fx:<uid>:amount`, `column:2:launch` …,
siehe `control/targets.py`). Neue Controller-Arten übergeben Werte an `ControlManager.post(source, key, value)`;
Mapping, Learn, Modulation und Speichern funktionieren dann ohne weitere Änderungen. Adressliste:
[EXTENSIONS.md](EXTENSIONS.md#5-bpm-audio-analyse-modulation).

### Neuer Blend Mode
Namen an `core/enums.BLEND_MODES` anhängen und die Formel in `render/shaders.BLEND_FUNCS` ergänzen.

### Mehrere unabhängige Outputs
`OutputManager` verwaltet heute ein Fenster und einen Canvas. Für mehrere Outputs wird `MappingModel` pro Output
instanziiert (Liste in der `Session`), die Engine rendert pro Output einen Ping-Pong-Puffer; die Fenster-Klasse ist
bereits unabhängig.

### Neues Panel
Widget in `lumina/ui/` anlegen, im `MainWindow` per `_add_dock(...)` registrieren. Panels bekommen `services`
(Session + Engines) und reagieren auf Modell-Signale.

## Grenzen der aktuellen Version / nächste Schritte

- Kein globales Undo (Mapping hat Undo/Redo).
- Audio folgt der Video-Clock; sehr lange Laufzeiten mit stark schwankender Last können kurze Audio-Resyncs erzeugen.
  In Aufnahmen liegt der Ton systembedingt um ca. 0,1 s (Puffer des Audio-Mixers) hinter dem Bild.
- Hardware-Decoding (DXVA2/D3D11VA) ist bewusst nicht aktiv: gemessen war es auf der Test-Hardware für 1080p
  langsamer als Software-Decoding (Kopie aus dem GPU-Speicher + Format-Wandlung). Sinnvoll erst für viele 4K-Videos
  oder mit D3D11-GL-Interop (kein Rücklesen) – wäre der nächste größere Performance-Schritt.
- Ein Codec-Wechsel nach HAP/DXV auf der Wiedergabeseite (GPU-dekomprimierbare Formate) würde die CPU-Grenze bei
  vielen gleichzeitigen Videos deutlich anheben.
- Person Cutout: Modell und Rendern teilen sich die GPU. Ein Absturz im Grafiktreiber beendet auch Lumina (kein eigener Prozess).
- Slide-Effekt: Ändern der Geschwindigkeit während des Laufens springt (Position = Zeit × Geschwindigkeit).
- Kanten-Softness (Edge Blending) und Bezier-Kanten für Mapping-Flächen sind noch nicht umgesetzt.
- Mehrere unabhängige Beamer-Outputs mit eigenem Mapping (siehe Rezept oben); NDI-Outs gibt es bereits beliebig viele.
