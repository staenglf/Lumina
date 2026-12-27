# Erweiterungen ab Version 0.2 – Schnittstellen & Bedienung

Dieses Dokument beschreibt alles, was mit dem Erweiterungsauftrag (Clip-Grid, Transform, Live-Eingänge,
Transitions/Crossfader, NDI, MIDI/OSC, BPM/Audio/Modulation, Effekte, Recording) hinzugekommen ist –
für Anwender (Bedienung) und Entwickler (Schnittstellen). Grundlagen der Architektur: [ARCHITECTURE.md](ARCHITECTURE.md).

---

## 1. Clip-Grid: Layer × Columns

```
Session
 └─ LayerStack (deck)            Spalten-Anzahl, Default-Transition, Crossfader
     └─ Layer                    Opacity, Blend Mode, Volume, Sichtbarkeit, Transition, aktiver Clip
         └─ clips[column] → Clip Quelle (MediaItem) + Effektkette + Transform + Opacity + Blend-Override
                                 + Playback (Speed, Loop, Retrigger, Fit)
```

* **Ein Layer spielt immer höchstens einen Clip** (wie Resolume). Launch = `Layer.trigger(column)`;
  eine ganze Spalte: `LayerStack.launch_column(c)`.
* Der Layer-Canvas hat die Größe der Komposition; der Clip wird darin per Fit-Modus und Transform platziert.
* **Bedienung** (Dock *Clips*, unten):
  Klick = Launch · `Ctrl`+Klick = nur auswählen · Ziehen = verschieben, mit `Ctrl` = kopieren ·
  Medien aus der Library oder dem Explorer auf Zellen ziehen · `Del`, `Ctrl+C/V/D`, `Enter` (Launch) ·
  Spaltenkopf klicken = Spalte starten · Rechtsklick auf Zelle / Layer / Spalte = alle Aktionen
  (Duplizieren, Transition, Crossfader A/B, MIDI/OSC Learn …) · Regler oben rechts = Zellgröße.
* Tastatur global: `Ctrl+1…9` Spalte starten, `Ctrl+Backspace` alles leeren, `Ctrl+Space` Tap,
  `Ctrl+Shift+Space` Resync.
* Zell-Badges: `VID` / `ANIM` / `IMG` / `CAM` / `NDI`, Anzahl Effekte (`FX n`), `XF` = Crossfader-Spalte,
  Dreieck = aktiv. Laufende Clips zeigen eine Live-Vorschau.

## 2. Transform pro Clip

Parameter (`lumina/clips/transform.py`, `TRANSFORM_SPECS`):

| Name | Bereich | Bedeutung |
|---|---|---|
| `pos_x`, `pos_y` | −2…2 | Verschiebung in Kompositionsbreiten/-höhen (UI zeigt Pixel) |
| `scale` | 0…8 | Uniform-Skalierung (multipliziert mit `scale_x/y`) |
| `scale_x`, `scale_y` | 0…8 | Achsen-Skalierung |
| `rotation` | −360…360° | Drehung um den Anker |
| `anchor_x`, `anchor_y` | −1…1 | Anker relativ zur Clip-Mitte |

* Inspector *Clip & Effects*: Regler + Zahlenfelder, *Reset*.
* **Gizmo** in der Composition-Ansicht (Checkbox *Transform handles*): Fläche ziehen = verschieben
  (`Shift` = Achse sperren), Ecken = uniform skalieren, Kanten = X/Y, runder Griff = drehen (`Shift` = 15°-Raster,
  Doppelklick = Rotation zurücksetzen), Pfeiltasten = 1 px (`Shift` = 10 px).
* Funktioniert identisch für Videos, Bilder, Webcams und NDI – der Transform wirkt erst nach der Effektkette
  auf dem fertigen Clip-Bild (`inverse_uv_matrix` im Layer-Shader, kein zusätzlicher Pass).

## 3. Eingänge

| Typ | Umsetzung |
|---|---|
| Dateien | MP4, MOV, AVI, MKV, WebM (PyAV/FFmpeg), PNG, JPG, GIF/WebP (auch animiert) |
| Webcam / USB-Kamera / Capture-Card | `lumina/inputs/camera.py` über Qt Multimedia (DirectShow/Media Foundation), NV12/YUV direkt auf die GPU |
| NDI | `lumina/ndi/receiver.py`, siehe Abschnitt 6 |

**Ein Gerät wird genau einmal geöffnet**, egal wie viele Clips/Layer es benutzen (`inputs/live.py`, `LiveHub`
mit Referenzzählung). Die Engine lädt das Bild eines Geräts pro Frame nur einmal hoch und teilt die Textur
(`share_key`). Library: Kamera-Symbol in der Toolbar → Kameras + gefundene NDI-Quellen.

**Neue Live-Quelle** (z. B. Spout, Screen Capture):

```python
from lumina.inputs.live import HUB, SharedCapture
from lumina.playback.frames import FrameData

class MyCapture(SharedCapture):
    def __init__(self, key, device):
        super().__init__(key); self.device = device
    def start(self):   # Thread starten; pro Bild:
        ...            # self.publish(FrameData.from_rgba(rgba_array))  (oder NV12/BGRA-Planes)
    def stop(self): ...

HUB.register_kind("mycap", MyCapture)     # MediaItem(kind="mycap", path=<device>) ist jetzt überall nutzbar
```

## 4. Blend Modes, Transitions, Crossfader

* Blend Mode pro Layer (Layer-Kopf) und optional pro Clip (Override im Inspector):
  Normal, Add, Multiply, Screen, Overlay, Difference, Lighten, Darken, Negate (`1-|1-a-b|`), Exclusion.
* **Composition Effects** (Inspector, Bereich *Composition effects*): eine eigene Effektkette auf dem fertigen
  Mix aller Layer, vor Mapping/Output (`session.master_fx`, Projektabschnitt `master_effects`). Presets,
  Modulation und MIDI/OSC-Learn funktionieren wie bei Clip-Effekten.
* **Mix effects (while playing)** pro Clip (`clip.mix_fx`, im Projekt `mix_effects`): wirken wie
  Composition-Effekte, aber nur solange der Clip der aktive Clip seines (sichtbaren) Layers ist. Damit
  schaltet sich z. B. der Farbverlauf eines Mehr-Layer-Looks mit der Spalte an und aus.
* **Transitions** beim Clip-Wechsel: Cut, Crossfade, Fade to Black, Fade to White, Dissolve; Dauer global
  (Toolbar im Grid) oder pro Layer (Kontextmenü *Transition*). Beide Clips laufen während der Überblendung
  weiter; die Mischung passiert im Layer-Shader (`LAYER_FS`) in einem Pass.
* **A/B-Crossfader** (Transport-Leiste): Spalte A und B wählen, *A/B* aktivieren, Fader bzw. MIDI/OSC
  (`global:crossfader`). Kurven: *Linear* / *Constant Power*.

## 5. BPM, Audio-Analyse, Modulation

* **Clock** (`lumina/sync/clock.py`): BPM manuell, Tap (Mittel der letzten Taps), ÷2/×2, Resync. Die Beat-Phase
  wird aus der Zeit berechnet → unabhängig von der Framerate.
* **Audio-Analyse** (`lumina/audio/analyzer.py`, Dock *Audio*): Quelle = interner Mix aller Layer oder ein
  Eingangsgerät (Mikrofon/Line-In). FFT 2048 mit Hann-Fenster, Bänder Bass (< 250 Hz), Mitten, Höhen
  (> 4 kHz), Lautstärke, Onset-Beat; Gain, Auto-Gain, Release (Glättung) und Beat-Empfindlichkeit einstellbar.
* **Modulation** (`lumina/modulation/`, Dock *Modulation* oder Rechtsklick auf einen Regler → *Modulate…*):

| Quelle | Kennung |
|---|---|
| LFO (Sinus, Dreieck, Säge, Rampe, Rechteck, Random S&H), BPM-synchron mit Teilung 1/32 … 8 Beats und Phase | `lfo.sine`, `lfo.triangle`, `lfo.saw`, `lfo.ramp`, `lfo.square`, `lfo.random` |
| Beat-Puls, Tap-Puls | `beat`, `tap` |
| Audio | `audio.bass`, `audio.mid`, `audio.high`, `audio.volume`, `audio.beat` |
| MIDI-Controller | `midi:cc/<kanal>/<nr>`, `midi:note/<kanal>/<nr>`, `midi:pb/<kanal>` |
| OSC-Adresse | `osc:/beliebige/adresse` |

  Pro Modulator: an/aus, Modus *add* (Stärke ±) oder *range* (Min/Max), Gain, Glättung, Invertieren.
  Modulation verändert **nicht** den gespeicherten Wert, sondern wird beim Rendern angewendet – Regler zeigen
  einen farbigen Punkt, wenn sie moduliert/gesteuert werden.

### Parameter-Adressen

Ein String benennt jeden steuerbaren Wert (`lumina/control/targets.py`, `resolve(session, address)`):

```
layer:<uid>:opacity | volume | visible | muted | playing | blend_mode
layer:<uid>:clear                          Aktion
layer:<uid>:launch:<column>                Aktion (Spalte 0-basiert)
clip:<uid>:opacity | speed | loop | transform.<pos_x|pos_y|scale|scale_x|scale_y|rotation|anchor_x|anchor_y>
clip:<uid>:launch                          Aktion
fx:<effekt-uid>:<param> | enabled
column:<index>:launch                      Aktion
global:crossfader | crossfader_enabled | bpm | transition_duration
global:tap | resync | clear_all            Aktionen
```

Modulation, MIDI-/OSC-Mappings und die Kontextmenüs der Regler verwenden alle dieselben Adressen.
Rechtsklick auf einen Regler → *Copy OSC command* liefert z. B. `/lumina/param fx:3f2a…:amount 0.5`.

## 6. NDI

* **Runtime**: Lumina bindet `Processing.NDI.Lib.x64.dll` per `ctypes` (`lumina/ndi/lib.py`). Die DLL wird
  aus Lizenzgründen **nicht** mitgeliefert. Gesucht wird in dieser Reihenfolge:
  `LUMINA_NDI_DLL` (voller Pfad) → `NDI_RUNTIME_DIR_V6/V5/V4` → `<Programmordner>\ndi\` → `<Programmordner>\` →
  NDI 6/5 Runtime bzw. NDI Tools unter *Program Files* → Resolume- und TouchDesigner-Installationen.
  Einfachster Weg für Anwender: **NDI Tools / NDI Runtime** von ndi.video installieren.
* **NDI In**: Quellen werden im Hintergrund gesucht (Dock *NDI* und Library-Kamera-Menü). Eine NDI-Quelle ist ein
  normaler Clip; mehrere Layer teilen sich einen Empfänger. Empfang mit `RGBX/RGBA`, Bandbreite *highest*,
  jeweils nur das neueste Bild (geringste Latenz).
* **NDI Out**: beliebig viele Ausgänge (Dock *NDI*), je Name, Quelle (*Composition*, *Output* = gemappter
  Beamer-Ausgang, oder ein einzelner Layer), Auflösung, FPS. Bildübernahme per asynchronem PBO-Readback
  (`FrameTap`), Senden in eigenem Thread mit Queue der Länge 2 (alte Bilder werden verworfen) → blockiert das
  Rendering nicht. Status zeigt gesendete Frames und Anzahl der Empfänger.

## 7. MIDI & OSC

* **MIDI** (python-rtmidi): Dock *Control* → *MIDI input* einschalten und Geräte anhaken (alle angehakt = auch später angeschlossene Geräte). *MIDI/OSC Learn*: Rechtsklick auf
  Regler, Clip, Spaltenkopf, Layer-Kopf oder Crossfader → *Learn*, dann Controller bewegen (`Esc` bricht ab).
  Modi: *absolute* (Fader/Knöpfe, Min/Max/Invert), *toggle* (Taste schaltet um), *trigger* (Aktionen).
  Note-On/Off und Pitch-Bend werden unterstützt.
* **OSC In** (UDP, Standard-Port 7000) mit festen Adressen – Layer und Spalten ab 1, Layer 1 = unterster:

```
/lumina/layer/<n>/opacity <0..1>        /lumina/layer/<n>/volume <0..1>
/lumina/layer/<n>/visible <0|1>         /lumina/layer/<n>/muted <0|1>
/lumina/layer/<n>/playing <0|1>         /lumina/layer/<n>/blend <index>
/lumina/layer/<n>/clear                 /lumina/layer/<n>/clip/<c>/launch
/lumina/column/<c>/launch               /lumina/clear
/lumina/crossfader <0..1>               /lumina/crossfader/enabled <0|1>
/lumina/bpm <bpm>                       /lumina/tap            /lumina/resync
/lumina/transition/duration <s>
/lumina/param <adresse> <0..1>          jeder Parameter über seine Adresse (Abschnitt 5)
/lumina/trigger <adresse>               jede Aktion über ihre Adresse
```

  Jede andere Adresse kann per OSC Learn frei zugeordnet werden.
* **OSC Out** (optional, Host/Port einstellbar, Standard 127.0.0.1:7001): `/lumina/beat <int>`, `/lumina/bpm`,
  `/lumina/crossfader`, `/lumina/layer/<n>/opacity`, `/lumina/layer/<n>/column` – jeweils bei Änderung.
* Zuordnungen werden im Projekt gespeichert; MIDI-Werte stehen zusätzlich als Modulationsquellen bereit.

## 8. Effekte

50 GPU-Effekte, beliebig verkettbar, jeder Parameter modulierbar und MIDI/OSC-steuerbar, Presets wie bisher.
Mitgelieferte Presets (`lumina/effects/factory_presets.py`): die RazziaCam-Looks aus TouchDesigner
(A = zwei Layer + Composition-Preset, B Comic, C Ghost).

| Kategorie | Effekte |
|---|---|
| Color | Brightness, Contrast, Saturation, Hue Rotate (auch kontinuierlich, °/s), Gamma, RGB Adjust, Invert RGB (pro Kanal), Grayscale, Colorize, Levels, Exposure, Heat / Thermal, LUT (`.cube`), Gradient Map (2–5 Stopps, Luma oder RGB getrennt) |
| Key & Mask | Person Cutout (nur Live-Quellen), Chroma Key, Auto Mask (Luma), Mask / Crop |
| Stylize | Pixelate, Posterize, Edge Detection (Farbe, Breite, *Draw on Image*), Threshold, LoRez, PointGrid, Dots, PolkaDot |
| Time | Trails (Feedback mit Drift/Zoom/Rotate/Blur), Delay RGB (Zeitversatz pro Kanal), Strobe |
| Glitch | Shift RGB, Shift Glitch |
| Distort | Displace (X/Y-Gewichtung), Distortion, Wave Warp, Goo, Twisted, Wave (Plugin-Beispiel) |
| Geometry | Mirror, Kaleidoscope, Tile, Slide, Tunnel, Stingy Sphere, Transform |
| Sonstige | Blur, Sharpen, Noise, Noise Bands, RGB Split, Vignette |

**Strobe-Sicherheit**: Standard ist ein ruhiger Strobe (1/2 Beat, 80 % Stärke). Über 3 Hz zeigt die Effektkarte
eine Warnung (Fotosensitivität); *Edit → Strobe Safety Limit…* begrenzt die maximale Frequenz global
(Standard 3 Hz, wird im Projekt gespeichert).

### Alpha in Effekten

Texturen enthalten *straight alpha*: Die Farbe durchsichtiger Pixel ist nur versteckt. Effekte, die mehrere Pixel oder
frühere Bilder kombinieren, müssen mit Alpha gewichten (`premul()`, `unpremul()`, `merge_rgb()` im Shader-Header), sonst
taucht ein freigestellter Hintergrund wieder auf. `tests/test_matting.py` prüft das für alle Effekte und Modi.
Bewusst deckend: Stingy Sphere mit Hintergrund *Black*/*Original*, Mattenansichten von Chroma Key und Auto Mask.

### Personenmaske (`matte=True`)

`EffectDefinition(matte=True)` erhält `u_matte` (Rotkanal) und `u_matte_state` (0 = hier nicht verfügbar, 1 = gültig,
2 = Modell liefert nichts). Die Maske kommt aus `lumina/ai/matting.py`: ein Thread, ein Bild Wartespeicher pro
Live-Quelle, Ergebnis immer Bild + Maske als Paar. Clips ohne solchen Effekt zeigen weiter das neueste Kamerabild.

### Effekt-Schnittstelle (`lumina/effects/base.py`)

```python
EffectDefinition(
    id="my_fx", name="My FX", category="Distort",
    params=(FloatParam("amount", "Amount", 0.5),
            FileParam("lut", "LUT", file_filter="LUT (*.cube)", loader="cube_lut")),
    glsl="vec4 effect(sampler2D t, vec2 uv) { ... }",   # p_<param> sind Uniforms
    passes=1,          # Mehrpass: u_pass abfragen
    feedback=False,    # True: u_prev = eigenes Ergebnis des letzten Frames (Trails)
    history=0,         # >0: Ringpuffer der letzten N Eingangsbilder; prepare liefert "_hist": [i, ...]
    history_taps=0,    #     → Sampler u_hist0..u_histN-1 (Delay RGB)
    uniforms=("u_flash",),             # zusätzliche float-Uniforms aus prepare()
    prepare=lambda values, ctx: {...}, # CPU-Hook pro Frame: ctx = t, dt, beat, bpm, audio, frame, rand, strobe_limit_hz
)
```

Globale Uniforms in jedem Effekt: `u_time`, `u_beat`, `u_bpm`, `u_audio` (vec4 bass/mid/high/volume),
`u_rand`, `u_resolution`, `u_texel`, `u_rate` (Bildlänge relativ zu 60 fps, z. B. 2.0 bei 30 fps: Feedback-Effekte skalieren ihre Schritte pro Bild damit). Datei-Parameter (`FileParam`, Kind `FILE`) werden über Ressourcen-Loader in Texturen
umgewandelt (`cube_lut`: 3D-LUT als 2D-Streifen, Breite N·N, Höhe N, `x = r + b·N`, `y = g`).
Helfer in `effects/builtin_more.py`: `WRAP_GLSL` (`sample_wrap` mit Clamp/Transparent/Repeat/Mirror,
`aspect()`, `rot2()`), `NOISE_GLSL`.

## 9. Recording

Dock *Record* (neben dem Inspector):

* Quellen gleichzeitig wählbar: *Composition* (Final Output), *Output* (gemappter Beamer-Ausgang), einzelne Layer –
  je eine Datei.
* Formate: MP4 / MOV / MKV (H.264), MOV ProRes 422 / 422 HQ, MOV HAP. Qualität Low / Medium / High / Very High, FPS,
  Auflösung (0 = Kompositionsgröße), Audio (interner Mix, AAC 48 kHz) an/aus, Zielordner + Name
  (Standard: `Videos\Lumina Recordings`).
* **H.264-Encoder**: *Auto* wählt den ersten funktionierenden Hardware-Encoder (Intel QSV, NVIDIA NVENC,
  AMD AMF), sonst libx264. Jeder Encoder wird einmalig mit einem Probe-Encode geprüft.
* Ablauf: *Record* öffnet zuerst alle Encoder (Status *starting*, Hardware-Encoder brauchen bis ~2,5 s),
  danach beginnt die Aufnahme ohne verlorene Startframes. *Pause* / *Stop*.
* Technik: `FrameTap` skaliert die Quelle auf der GPU, **konvertiert für H.264 direkt auf der GPU nach NV12
  (BT.709, Limited Range, im Container markiert)** und liest per PBO asynchron zurück; Encoder in eigenem
  Thread. Zeitstempel nach Wanduhr: bei Überlast werden Frames dupliziert, die Datei behält Echtzeit-Länge.

## 10. Projektdatei (Format v2)

`.lumina` bleibt JSON (Aufbau im Kopf von `lumina/project/io.py`). Neu in v2: Clips pro Layer (`clips` mit
Spaltenindex, Effekte, Transform, Playback), `deck` (Spalten, Transition, Dauer), `crossfader`, `clock`
(BPM, Taktart), `modulation`, `control` (MIDI/OSC-Einstellungen + Mappings), `audio_analysis`, `ndi.outputs`,
`recording`, `safety.strobe_limit_hz`. Neue Module können eigene Abschnitte über `EXTRA_SECTIONS` registrieren.

**Migration**: v1-Projekte (Lumina 0.1) werden beim Laden automatisch umgewandelt (`project/io.py:migrate`):
jeder alte Layer wird zu einem Layer mit genau einem Clip in Spalte 1 (Medium, Effektkette, Fit, Loop, Speed),
versteckte Flächen-Layer bleiben versteckt, Mapping und Output unverändert. Beim Speichern entsteht v2.
Abgesichert durch `tests/test_compat.py` mit einer echten, von Version 0.1 erzeugten Datei
(`tests/data/v1_project.lumina`).

## 11. Performance-Hinweise

* Videoframes werden ohne Kopie aus FFmpeg übernommen (`FrameData.owner` hält den Frame am Leben) und per
  **PBO-Ring** hochgeladen; das Kopieren in den PBO hält den GIL bewusst (≈1 ms statt Wartezeiten von bis zu 5 ms pro
  Aufruf). Notfalls abschaltbar: Umgebungsvariable `LUMINA_NO_PBO=1`.
* Alle periodischen UI-Aktualisierungen (Meter, Beat-Lampen, Live-Vorschauen) laufen über **eine** UI-Uhr
  (`ui/widgets.py:UiClock`), die an `RenderEngine.frame_rendered` hängt: Qt setzt das Hauptfenster dadurch einmal
  pro Frame statt mehrmals zusammen.
* Messwerte (Intel Iris Plus iGPU, 4-Kern-Laptop, Komposition 1920×1080):
  4 Layer 1080p30 mit je 2 Effekten: 60 fps (≈10 ms Renderzeit) · während Crossfades (8 Videos dekodieren): ~41 fps ·
  dazu 1080p-Aufnahme per QSV: ~46 fps (ohne Frame-Duplikate) · 8 Layer 1080p mit Effekten: 34–49 fps.
  Grenze ist auf dieser Hardware das gleichzeitige Dekodieren vieler 1080p-Videos auf der CPU.
