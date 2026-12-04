"""Session audio recording + smooth continuous playback."""

from __future__ import annotations

import threading
import time

import numpy as np
import sounddevice as sd


class SessionRecorder:
    """Circular mono float32 buffer. Time = abs_sample / sample_rate."""

    def __init__(self, sample_rate: int = 44100, max_seconds: float = 600.0) -> None:
        self.sample_rate = int(sample_rate)
        self.max_seconds = float(max_seconds)
        self.capacity = max(1, int(self.max_seconds * self.sample_rate))
        self._lock = threading.Lock()
        self._buf = np.zeros(self.capacity, dtype=np.float32)
        self._write = 0
        self._filled = 0
        self._abs_write = 0

    def reset(self, sample_rate: int | None = None) -> None:
        with self._lock:
            if sample_rate is not None and int(sample_rate) != self.sample_rate:
                self.sample_rate = int(sample_rate)
                self.capacity = max(1, int(self.max_seconds * self.sample_rate))
                self._buf = np.zeros(self.capacity, dtype=np.float32)
            else:
                self._buf.fill(0)
            self._write = 0
            self._filled = 0
            self._abs_write = 0

    def write(self, mono: np.ndarray) -> None:
        if mono is None or len(mono) == 0:
            return
        chunk = np.asarray(mono, dtype=np.float32).reshape(-1)
        n = len(chunk)
        with self._lock:
            if n >= self.capacity:
                self._buf[:] = chunk[-self.capacity :]
                self._write = 0
                self._filled = self.capacity
                self._abs_write += n
                return
            end = self._write + n
            if end <= self.capacity:
                self._buf[self._write : end] = chunk
            else:
                first = self.capacity - self._write
                self._buf[self._write :] = chunk[:first]
                self._buf[: n - first] = chunk[first:]
            self._write = end % self.capacity
            self._filled = min(self.capacity, self._filled + n)
            self._abs_write += n

    def duration(self) -> float:
        with self._lock:
            return self._filled / float(self.sample_rate)

    def time_range(self) -> tuple[float, float]:
        with self._lock:
            end = self._abs_write / float(self.sample_rate)
            start = max(0.0, end - self._filled / float(self.sample_rate))
            return start, end

    def samples_from_abs(self, abs_start: int, max_samples: int) -> np.ndarray:
        with self._lock:
            if self._filled == 0 or max_samples <= 0:
                return np.zeros(0, dtype=np.float32)
            buf_end = self._abs_write
            buf_start = self._abs_write - self._filled
            if abs_start >= buf_end:
                return np.zeros(0, dtype=np.float32)
            if abs_start < buf_start:
                abs_start = buf_start
            n = min(int(max_samples), buf_end - abs_start)
            if n <= 0:
                return np.zeros(0, dtype=np.float32)
            oldest_phys = 0 if self._filled < self.capacity else self._write
            offset = abs_start - buf_start
            phys = (oldest_phys + offset) % self.capacity
            out = np.empty(n, dtype=np.float32)
            first = min(n, self.capacity - phys)
            out[:first] = self._buf[phys : phys + first]
            if first < n:
                out[first:] = self._buf[: n - first]
            return out

    def samples_from(self, t_start: float, max_samples: int | None = None) -> np.ndarray:
        abs_start = int(round(float(t_start) * self.sample_rate))
        n = max_samples if max_samples is not None else self.capacity
        return self.samples_from_abs(abs_start, n)


class SessionPlayer:
    """
    Smooth continuous playback.

    - Serves audio from a local prefetch buffer so the PortAudio callback
      almost never waits on the recorder lock (avoids underruns / choppiness).
    - 1:1 samples at capture sample rate (CoreAudio converts to device rate).
    - No per-chunk sd.play; no flood of UI callbacks from the audio thread.
      UI should poll position_time() on its own timer.
    """

    # Prefetch ~0.75s at a time — short lock bursts, long free-running audio
    _PREFETCH_SECONDS = 0.75

    def __init__(self, recorder: SessionRecorder) -> None:
        self.recorder = recorder
        self._stream: sd.OutputStream | None = None
        self._lock = threading.Lock()
        self._play_abs = 0
        self._playing = False
        self._sr = 44100
        self._volume = 1.0  # 0.0–1.0 linear gain (master output)
        # Local prefetch ring served by the audio callback without recorder lock
        self._local = np.zeros(0, dtype=np.float32)
        self._local_i = 0  # next sample index in _local
        self._local_abs0 = 0  # absolute sample index of _local[0]
        self._eof = False

    @property
    def playing(self) -> bool:
        return self._playing

    def set_volume(self, volume: float) -> None:
        """Master output gain 0.0–1.0 (thread-safe for audio callback)."""
        with self._lock:
            self._volume = float(np.clip(volume, 0.0, 1.0))

    def set_position_callback(self, cb) -> None:
        """Deprecated no-op — UI polls position_time() from its timer."""
        return

    def seek(self, t_seconds: float) -> None:
        with self._lock:
            sr = float(self.recorder.sample_rate)
            self._play_abs = max(0, int(round(float(t_seconds) * sr)))
            # Invalidate local buffer so next callback refills from new pos
            self._local = np.zeros(0, dtype=np.float32)
            self._local_i = 0
            self._local_abs0 = self._play_abs
            self._eof = False

    def position_time(self) -> float:
        with self._lock:
            return self._play_abs / float(max(1, self._sr))

    def _refill_local_unlocked(self, abs_pos: int) -> None:
        """Pull a chunk from the recorder into the local buffer (may take lock on recorder)."""
        n = max(256, int(self._PREFETCH_SECONDS * self._sr))
        chunk = self.recorder.samples_from_abs(abs_pos, n)
        if len(chunk) == 0:
            self._local = np.zeros(0, dtype=np.float32)
            self._local_i = 0
            self._local_abs0 = abs_pos
            self._eof = True
            return
        self._local = chunk
        self._local_i = 0
        self._local_abs0 = abs_pos
        self._eof = False

    def start(
        self,
        t_seconds: float | None = None,
        *,
        output_device: int | str | None = None,
    ) -> None:
        self.stop()
        self._sr = int(self.recorder.sample_rate)
        self._out_channels = 2
        self._output_device = output_device

        a0, a1 = self.recorder.time_range()
        if a1 <= a0 + 1e-3:
            raise RuntimeError(
                "No recorded audio yet. Start tracking for a moment first."
            )

        if t_seconds is None:
            t_seconds = a0
        # Always clamp into the recorded window
        t_seconds = float(min(max(float(t_seconds), a0), max(a0, a1 - 0.02)))
        self.seek(t_seconds)

        with self._lock:
            self._refill_local_unlocked(self._play_abs)
            if self._eof:
                # One more try from the start of the buffer
                self._play_abs = int(round(a0 * self._sr))
                self._refill_local_unlocked(self._play_abs)
            if self._eof:
                self._playing = False
                raise RuntimeError(
                    "Nothing to play at this position (audio buffer empty)."
                )
            self._playing = True

        def callback(outdata, frames, time_info, status):  # noqa: ARG001
            # Serve purely from local buffer; refill only when empty
            need = frames
            out_off = 0
            outdata.fill(0)
            ch = outdata.shape[1] if outdata.ndim > 1 else 1

            while need > 0:
                with self._lock:
                    if not self._playing:
                        return
                    if self._local_i >= len(self._local):
                        if self._eof:
                            self._playing = False
                            return
                        pos = self._play_abs
                        self._refill_local_unlocked(pos)
                        if self._eof or len(self._local) == 0:
                            self._playing = False
                            return

                    avail = len(self._local) - self._local_i
                    take = min(need, avail)
                    sl = self._local[self._local_i : self._local_i + take]
                    gain = float(self._volume)
                    if gain < 0.999:
                        sl = sl * gain
                    if ch >= 2:
                        outdata[out_off : out_off + take, 0] = sl
                        outdata[out_off : out_off + take, 1] = sl
                    else:
                        outdata[out_off : out_off + take, 0] = sl
                    self._local_i += take
                    self._play_abs += take
                    out_off += take
                    need -= take

        try:
            from .audio_io import open_output_stream

            self._stream, rate, ch = open_output_stream(
                callback,
                sample_rate=self._sr,
                device=output_device,
                channels_prefer=2,
            )
            self._out_channels = ch
            # CoreAudio converts if rates differ; keep playhead in recorder SR
            _ = rate
        except Exception:
            self._playing = False
            self._stream = None
            raise

    def stop(self) -> None:
        self._playing = False
        stream = self._stream
        self._stream = None
        if stream is not None:
            try:
                stream.abort()
            except Exception:
                try:
                    stream.stop()
                except Exception:
                    pass
            try:
                stream.close()
            except Exception:
                pass
        with self._lock:
            self._local = np.zeros(0, dtype=np.float32)
            self._local_i = 0
            self._eof = False
