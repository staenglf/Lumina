"""Threaded FFmpeg (PyAV) video decoder with seamless looping and audio extraction."""

from __future__ import annotations

import logging
import threading
from collections import deque

import av
import numpy as np

from lumina.playback.audio_buffer import AudioBuffer, SAMPLE_RATE
from lumina.playback.clock import PlaybackClock
from lumina.playback.frames import FrameData, frame_from_av
from lumina.playback.source import MediaSource

log = logging.getLogger(__name__)

QUEUE_FRAMES = 8          # normal decode-ahead depth
QUEUE_FRAMES_MAX = 48     # extended depth while audio is starving (bad interleaving)
AUDIO_LOOKAHEAD = 0.35    # seconds of audio we want buffered beyond the clock
RESYNC_THRESHOLD = 0.6    # seconds; beyond this the clock follows the decoder

# FFmpeg's native VP8/VP9 decoders ignore the alpha plane of WebM files, only libvpx decodes it
ALPHA_DECODERS = {"vp8": "libvpx", "vp9": "libvpx-vp9"}
ALPHA_DECODER_THREADS = 4


def alpha_decoder(stream):
    """Separate decoder for VP8/VP9 streams flagged with an alpha channel, or None (use the stream's own)."""
    name = ALPHA_DECODERS.get(stream.codec_context.name)
    if name is None or not any(k.lower() == "alpha_mode" and v == "1" for k, v in stream.metadata.items()):
        return None
    try:
        cc = av.CodecContext.create(name, "r")
        cc.thread_count = ALPHA_DECODER_THREADS
        cc.open()
        return cc
    except (av.error.FFmpegError, ValueError) as exc:
        log.warning("%s is not available, the video plays without transparency: %s", name, exc)
        return None


class VideoFileSource(MediaSource):
    def __init__(self, path: str, loop: bool = True, with_audio: bool = True, max_dim: int = 0):
        super().__init__()
        self.path = path
        self._container = av.open(path)
        self._vstream = self._container.streams.video[0]
        cc = self._vstream.codec_context
        cc.thread_type = "AUTO"
        self._alpha_cc = alpha_decoder(self._vstream)
        self.width, self.height = cc.width, cc.height
        self._fps = float(self._vstream.average_rate) if self._vstream.average_rate else 30.0
        tb = self._vstream.time_base
        self._base = float(self._vstream.start_time * tb) if self._vstream.start_time is not None else 0.0
        if self._vstream.duration is not None:
            self._duration = float(self._vstream.duration * tb)
        elif self._container.duration:
            self._duration = self._container.duration / 1_000_000
        else:
            self._duration = 0.0

        self._astream = None
        self._audio: AudioBuffer | None = None
        if with_audio and self._container.streams.audio:
            self._astream = self._container.streams.audio[0]
            self._audio = AudioBuffer()
            self._resampler = av.AudioResampler(format="flt", layout="stereo", rate=SAMPLE_RATE)

        self._clock = PlaybackClock()
        self._cond = threading.Condition()
        self._frames: deque[FrameData] = deque()
        self._current: FrameData | None = None
        self._loop = loop
        self._stop = False
        self._seek_req: float | None = None
        self._eof = False
        self._loop_len = self._duration
        self.error: str | None = None

        self._thread = threading.Thread(target=self._run, name=f"decode:{path[-40:]}", daemon=True)
        self._thread.start()

    # --- MediaSource API ------------------------------------------------
    @property
    def audio(self) -> AudioBuffer | None:
        return self._audio

    @property
    def duration(self) -> float:
        return self._loop_len or self._duration

    @property
    def playing(self) -> bool:
        return self._clock.running

    @property
    def finished(self) -> bool:
        with self._cond:
            return self._eof and not self._loop and not self._frames

    def play(self) -> None:
        if self.finished:
            self.seek(0.0)
        self._clock.start()

    def pause(self) -> None:
        self._clock.pause()

    def set_speed(self, speed: float) -> None:
        self.speed = float(speed)
        self._clock.set_rate(speed)

    def set_loop(self, loop: bool) -> None:
        with self._cond:
            self._loop = loop
            self._cond.notify_all()

    def seek(self, seconds: float) -> None:
        seconds = max(0.0, min(float(seconds), max(self.duration - 1e-3, 0.0)))
        with self._cond:
            self._seek_req = seconds
            self._frames.clear()
            self._eof = False
            self._cond.notify_all()
        if self._audio:
            self._audio.clear()
        self._clock.set(seconds)
        self.audio_cursor = None

    def timeline_position(self) -> float:
        return self._clock.position()

    def position(self) -> float:
        pos = self._clock.position()
        length = self.duration
        return pos % length if length > 0 else pos

    def current_frame(self) -> FrameData | None:
        pos = self._clock.position()
        with self._cond:
            popped = False
            if self._frames and self._frames[0].pts > pos + RESYNC_THRESHOLD and self._current is not None \
                    and self._current.pts < pos - RESYNC_THRESHOLD:
                # stale state (e.g. after seek) - jump the clock to the decoder
                self._clock.set(self._frames[0].pts)
                pos = self._frames[0].pts
            while self._frames and self._frames[0].pts <= pos:
                self._current = self._frames.popleft()
                popped = True
            if self._current is None and self._frames:
                self._current = self._frames.popleft()
                popped = True
            if popped:
                self._cond.notify_all()
            starving = not self._frames and not self._eof and self._current is not None
        if starving and self._current.pts < pos - RESYNC_THRESHOLD and self._clock.running:
            # decoder can't keep up: slow down instead of freezing forever
            self._clock.set(self._current.pts)
        if self._eof and not self._loop and not self._frames and self._clock.running:
            self._clock.pause()
        return self._current

    def last_frame(self) -> FrameData | None:
        return self._current

    def close(self) -> None:
        with self._cond:
            self._stop = True
            self._cond.notify_all()
        self._thread.join(timeout=2.0)
        try:
            self._container.close()
        except Exception:  # noqa: BLE001
            pass

    # --- decoder thread -------------------------------------------------
    def _queue_full(self) -> bool:
        n = len(self._frames)
        if n < QUEUE_FRAMES:
            return False
        if self._audio is not None and n < QUEUE_FRAMES_MAX:
            if self._audio.ahead(self._clock.position()) < AUDIO_LOOKAHEAD:
                return False
        return True

    def _push_video(self, data: FrameData) -> bool:
        with self._cond:
            while not self._stop and self._seek_req is None and self._queue_full():
                self._cond.wait(0.05)
            if self._stop or self._seek_req is not None:
                return False
            self._frames.append(data)
        return True

    def _decode(self, packet) -> list:
        if self._alpha_cc is not None and packet.stream.type == "video":
            return self._alpha_cc.decode(packet)
        return packet.decode()

    def _run(self) -> None:
        streams = [self._vstream] + ([self._astream] if self._astream is not None else [])
        epoch = 0.0           # timeline offset of the current loop pass
        skip_until = -1.0     # drop frames before this (after seeking)
        frame_dur = 1.0 / self._fps if self._fps > 0 else 1 / 30
        last_end = 0.0
        demux = self._container.demux(*streams)
        try:
            while True:
                with self._cond:
                    if self._stop:
                        return
                    seek_to = self._seek_req
                    if seek_to is None and self._eof:
                        if self._loop:
                            self._eof = False
                            seek_to = "loop"
                        else:
                            self._cond.wait(0.1)
                            continue
                if seek_to is not None:
                    if seek_to == "loop":
                        epoch += max(last_end, frame_dur)
                        self._loop_len = max(last_end, frame_dur)
                        target = 0.0
                    else:
                        epoch, target = 0.0, float(seek_to)
                        skip_until = target - 1e-3
                    self._container.seek(int((target + self._base) * av.time_base), backward=True)
                    if self._alpha_cc is not None:
                        self._alpha_cc.flush_buffers()      # the container only flushes its own decoders
                    demux = self._container.demux(*streams)
                    with self._cond:
                        if seek_to != "loop":
                            self._seek_req = None
                            self._frames.clear()
                if seek_to != "loop" and seek_to is not None and self._audio:
                    self._audio.clear()

                try:
                    packet = next(demux)
                except StopIteration:
                    with self._cond:
                        self._eof = True
                        self._cond.notify_all()
                    continue

                try:
                    decoded = self._decode(packet)
                except av.error.InvalidDataError:
                    continue
                for frame in decoded:
                    if frame.time is None:
                        continue
                    t = float(frame.time) - self._base
                    if packet.stream.type == "video":
                        last_end = max(last_end, t + frame_dur)
                        if t + epoch < skip_until:
                            continue
                        if not self._push_video(frame_from_av(frame, t + epoch)):
                            break
                    elif self._audio is not None:
                        if t + epoch < skip_until:
                            continue
                        for rf in self._resampler.resample(frame):
                            pcm = rf.to_ndarray().reshape(-1, 2).astype(np.float32, copy=False)
                            self._audio.push(t + epoch, pcm)
                            t += len(pcm) / SAMPLE_RATE
                if skip_until >= 0 and self._frames:
                    skip_until = -1.0
        except Exception as exc:  # noqa: BLE001
            self.error = str(exc)
            log.exception("Decoder failed for %s", self.path)
