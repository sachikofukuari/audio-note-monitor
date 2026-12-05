"""Single authoritative real-time AudioEngine (mic, loopback, or system audio)."""

from __future__ import annotations

import logging
import threading
import time

import numpy as np
import sounddevice as sd

from .audio_io import (
    SYSTEM_AUDIO_ID,
    DeviceId,
    is_bluetooth_device,
    list_input_devices as _list_input_devices,
    open_input_stream,
)
from .crepe import (
    crepe_available,
    get_crepe_tracker,
    release_crepe_resources,
)
from .notes import (
    OctaveStabilizer,
    compute_spectrum,
    detect_pitch,
    frequency_to_note,
    highpass_filter,
)
from .recorder import SessionRecorder
from .system_audio import (
    SystemAudioCapture,
    WindowsSystemAudioCapture,
    create_system_audio_capture,
    system_audio_available,
)
from .vocal import (
    MonoRing,
    prefer_singing_octave,
    prepare_full_mix_chunk,
)

logger = logging.getLogger(__name__)

SAMPLE_RATE = 44100
BLOCK_SIZE = 2048
BUFFER_SECONDS = 0.20
AUDIO_STORE_SECONDS = 600.0
PITCH_FMIN = 32.0
PITCH_FMAX = 2500.0


class AudioEngine:
    """Captures mic / device audio OR system audio, estimates live pitch."""

    def __init__(self) -> None:
        self.sample_rate = SAMPLE_RATE
        self.device: DeviceId = None
        self.device_name: str = ""
        self._stream: sd.InputStream | None = None
        self._system: SystemAudioCapture | WindowsSystemAudioCapture | None = None
        self._lock = threading.Lock()
        self._ring = np.zeros(int(SAMPLE_RATE * BUFFER_SECONDS), dtype=np.float32)
        self._write_pos = 0
        self._filled = False
        self.level = 0.0
        self.frequency: float | None = None
        self.note_info: dict = frequency_to_note(None)
        self.freqs = np.array([])
        self.mags_db = np.array([])
        self.running = False
        self.sensitivity = 0.02
        self.highpass_hz = 90.0
        self.fmin = PITCH_FMIN
        self.fmax = PITCH_FMAX
        self._octave = OctaveStabilizer()
        self._voiced_active = False
        self._unvoiced_streak = 0
        self.recorder = SessionRecorder(
            sample_rate=SAMPLE_RATE, max_seconds=AUDIO_STORE_SECONDS
        )
        # Do NOT eagerly import torch or construct CrepePitchTracker at startup!
        self._crepe = None
        self._use_crepe = crepe_available()
        self.acapella_mode = True
        self._vocal_ring = MonoRing(SAMPLE_RATE, max_seconds=1.0)
        self.demucs_status = "off"
        self.engine_error: str | None = None
        self._analyze_stop = threading.Event()
        self._analyze_thread: threading.Thread | None = None

    def list_input_devices(self, *, refresh: bool = False) -> list[tuple[DeviceId, str]]:
        return _list_input_devices(
            include_system_audio=True,
            system_audio_available=system_audio_available(),
            refresh=refresh,
        )

    def is_using_bluetooth_input(self) -> bool:
        """True if currently selected or running input device is a Bluetooth endpoint."""
        if self.device == SYSTEM_AUDIO_ID:
            return False
        return is_bluetooth_device(self.device_name)

    def backend_summary(self) -> str:
        """Human-readable label describing the active pitch tracker and compute device."""
        if self._use_crepe and self._crepe is not None:
            m = getattr(self._crepe, "model_name", "full")
            d = str(getattr(self._crepe, "device", "cpu")).upper()
            return f"CREPE {m} · {d}"
        if self._use_crepe:
            return "CREPE (warming…)"
        return "YIN/HPS"

    def _push_samples(self, data: np.ndarray) -> None:
        arr = np.asarray(data, dtype=np.float32)
        if arr.size == 0:
            return

        if arr.ndim == 2 and arr.shape[1] >= 2:
            left = arr[:, 0]
            right = arr[:, 1]
            mono = (0.5 * (left + right)).astype(np.float32)
            if not self.acapella_mode:
                try:
                    self._vocal_ring.write(
                        prepare_full_mix_chunk(arr[:, :2], self.sample_rate, instrumental_keep=0.45)
                    )
                except Exception:
                    pass
        else:
            mono = arr.reshape(-1)
            if not self.acapella_mode:
                try:
                    self._vocal_ring.write(
                        prepare_full_mix_chunk(mono, self.sample_rate, instrumental_keep=0.45)
                    )
                except Exception:
                    pass

        self.recorder.write(mono)

        with self._lock:
            n = len(mono)
            ring_len = len(self._ring)
            if n >= ring_len:
                self._ring[:] = mono[-ring_len:]
                self._write_pos = 0
                self._filled = True
            else:
                end = self._write_pos + n
                if end <= ring_len:
                    self._ring[self._write_pos : end] = mono
                else:
                    first = ring_len - self._write_pos
                    self._ring[self._write_pos :] = mono[:first]
                    self._ring[: n - first] = mono[first:]
                    self._filled = True
                self._write_pos = end % ring_len
                if end >= ring_len:
                    self._filled = True
            self.level = float(np.sqrt(np.mean(mono.astype(np.float64) ** 2)))

    def start(self, device: DeviceId = None, device_name: str = "") -> None:
        self.stop(release_models=False)
        self.device = device
        self.device_name = device_name or ""
        self.engine_error = None
        self._ring.fill(0)
        self._write_pos = 0
        self._filled = False
        self.running = True
        self._octave.reset()
        self._voiced_active = False
        self._unvoiced_streak = 0

        if crepe_available():
            self._crepe = get_crepe_tracker()
            self._use_crepe = self._crepe is not None
        else:
            self._crepe = None
            self._use_crepe = False
        if self._crepe is not None:
            self._crepe.reset_state()

        self.fmin = max(PITCH_FMIN, self.highpass_hz * 0.85)
        self.fmax = PITCH_FMAX

        if device == SYSTEM_AUDIO_ID:
            try:
                self.sample_rate = 48000
                self._ring = np.zeros(
                    int(self.sample_rate * BUFFER_SECONDS), dtype=np.float32
                )
                self._write_pos = 0
                self._filled = False
                self.recorder.reset(sample_rate=48000)
                self._system = create_system_audio_capture(self._ring, self._push_samples)
                self._system.start()
                rate = int(self._system.sample_rate) or 48000
                if rate != self.sample_rate:
                    with self._lock:
                        self.sample_rate = rate
                        self._ring = np.zeros(
                            int(self.sample_rate * BUFFER_SECONDS), dtype=np.float32
                        )
                        self._write_pos = 0
                        self._filled = False
                    self.recorder.reset(sample_rate=rate)
            except Exception as e:
                self.running = False
                self._system = None
                raise RuntimeError(str(e)) from e
        else:
            def callback(indata, frames, time_info, status):  # noqa: ARG001
                if indata.ndim == 2 and indata.shape[1] >= 2:
                    self._push_samples(indata[:, :2])
                else:
                    mono = indata[:, 0] if indata.ndim > 1 else indata
                    self._push_samples(mono)

            try:
                stream, actual_sr, actual_ch = open_input_stream(
                    callback,
                    device=device,
                    prefer_channels=2,
                )
                self._stream = stream
                self.sample_rate = int(actual_sr)
                with self._lock:
                    self._ring = np.zeros(
                        int(self.sample_rate * BUFFER_SECONDS), dtype=np.float32
                    )
                    self._write_pos = 0
                    self._filled = False
                self.recorder.reset(sample_rate=self.sample_rate)
                logger.info(
                    "Opened input stream device=%r (%s) at %d Hz, %d ch",
                    device,
                    self.device_name,
                    self.sample_rate,
                    actual_ch,
                )
            except Exception as e:
                self.running = False
                raise RuntimeError(f"Could not open audio device: {e}") from e

        self._sync_demucs_worker()

        self._analyze_stop = threading.Event()
        self._analyze_thread = threading.Thread(
            target=self._analyze_loop, daemon=True, name="analyze_loop"
        )
        self._analyze_thread.start()

    def _sync_demucs_worker(self) -> None:
        self._vocal_ring.reset(self.sample_rate)
        self.demucs_status = "live" if (self.running and not self.acapella_mode) else "off"

    def set_acapella_mode(self, acapella: bool) -> None:
        self.acapella_mode = bool(acapella)
        if self.running:
            self._sync_demucs_worker()

    def stop(self, *, release_models: bool = True) -> None:
        self.running = False
        self._analyze_stop.set()
        thread = self._analyze_thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=0.8)
        self._analyze_thread = None
        self._vocal_ring.reset()
        self._voiced_active = False
        self._unvoiced_streak = 0
        self.demucs_status = "off"
        if self._stream is not None:
            try:
                self._stream.abort()
            except Exception:
                try:
                    self._stream.stop()
                except Exception:
                    pass
            try:
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        if self._system is not None:
            try:
                self._system.stop()
            except Exception:
                pass
            self._system = None
        with self._lock:
            self.frequency = None
            self.note_info = frequency_to_note(None)
            self.level = 0.0
            self.freqs = np.array([])
            self.mags_db = np.array([])
        if release_models:
            self._crepe = None
            self._use_crepe = crepe_available()
            release_crepe_resources()

    def _snapshot(self) -> np.ndarray:
        with self._lock:
            if not self._filled and self._write_pos == 0:
                return np.zeros(0, dtype=np.float32)
            if not self._filled:
                return self._ring[: self._write_pos].copy()
            return np.concatenate(
                (self._ring[self._write_pos :], self._ring[: self._write_pos])
            )

    def _analyze_loop(self) -> None:
        if self._use_crepe and self._crepe is not None:
            model = getattr(self._crepe, "model_name", "full")
            on_gpu = bool(getattr(self._crepe, "on_gpu", False))
            target_hz = (
                (45.0 if model == "full" else 55.0)
                if on_gpu
                else (10.0 if model == "full" else 20.0)
            )
        else:
            target_hz = 30.0
        min_interval = 1.0 / target_hz
        frame_i = 0
        prev_pitch: float | None = None

        while not self._analyze_stop.is_set():
            full_mix = not self.acapella_mode
            t_loop = time.perf_counter()
            try:
                max_n = int(0.10 * self.sample_rate)

                if full_mix:
                    self.demucs_status = "live"
                    buf = self._vocal_ring.latest(max_n)
                    if buf is None or len(buf) < 256:
                        raw_mix = self._snapshot()
                        if raw_mix is not None and len(raw_mix) >= 256:
                            buf = prepare_full_mix_chunk(
                                raw_mix[-max_n:],
                                self.sample_rate,
                                instrumental_keep=0.45,
                            )
                        else:
                            buf = raw_mix
                else:
                    buf = self._snapshot()

                if buf is None or len(buf) < 512:
                    self._analyze_stop.wait(0.008)
                    continue

                if len(buf) > max_n:
                    buf = buf[-max_n:]

                filtered = highpass_filter(
                    buf, self.sample_rate, float(self.highpass_hz)
                )
                level = float(
                    np.sqrt(np.mean(np.square(filtered, dtype=np.float64)))
                )

                frame_i += 1
                if frame_i % 6 == 0:
                    freqs, mags = compute_spectrum(filtered, self.sample_rate)
                else:
                    freqs, mags = None, None

                pitch = None
                sens = self.sensitivity
                enter_level = sens
                stay_level = sens * 0.65
                level_ok = level >= (stay_level if self._voiced_active else enter_level)

                if level_ok:
                    if self._use_crepe and self._crepe is not None:
                        self._crepe.fmin = 50.0
                        self._crepe.fmax = 2000.0
                        self._crepe.conf_threshold = 0.09 if self._voiced_active else 0.15
                        self._crepe.smooth = 0.55
                        try:
                            raw, conf = self._crepe.estimate(
                                filtered, self.sample_rate
                            )
                        except Exception:
                            raw, conf = None, 0.0
                        conf_enter = 0.22 if full_mix else 0.15
                        conf_need = (conf_enter * 0.60) if self._voiced_active else conf_enter
                        if raw is not None and conf >= conf_need:
                            cand = float(raw)
                            if full_mix:
                                cand = prefer_singing_octave(cand, prev_pitch)
                            if full_mix and cand < 95.0 and conf < 0.35:
                                cand = None
                            if cand is not None:
                                pitch = self._octave.process(
                                    cand, fmin=self.fmin, fmax=self.fmax
                                )
                    else:
                        raw = detect_pitch(
                            filtered,
                            self.sample_rate,
                            fmin=self.fmin,
                            fmax=self.fmax,
                        )
                        pitch = self._octave.process(
                            raw, fmin=self.fmin, fmax=self.fmax
                        )
                        if full_mix and pitch is not None:
                            pitch = prefer_singing_octave(
                                float(pitch), prev_pitch
                            )

                if pitch is not None:
                    self._voiced_active = True
                    self._unvoiced_streak = 0
                elif self._voiced_active and self._unvoiced_streak < 2 and level >= stay_level and prev_pitch is not None:
                    # Tolerate up to 2 micro-dropout frames (~45 ms) to avoid jagged chart gaps
                    self._unvoiced_streak += 1
                    pitch = float(prev_pitch)
                else:
                    self._voiced_active = False
                    self._unvoiced_streak = 0

                note = frequency_to_note(pitch)

                with self._lock:
                    if not self.running:
                        break
                    self.level = level
                    if pitch is not None:
                        self.frequency = pitch
                        self.note_info = note
                        prev_pitch = float(pitch)
                    else:
                        self.frequency = None
                        self.note_info = note
                        if level < sens * 0.4:
                            prev_pitch = None
                    if freqs is not None and mags is not None:
                        self.freqs = freqs
                        self.mags_db = mags
            except Exception as e:
                self.engine_error = str(e)
                self._analyze_stop.wait(0.02)

            elapsed = time.perf_counter() - t_loop
            wait_s = (
                max(0.001, min_interval - elapsed)
                if elapsed < min_interval
                else 0.001
            )
            self._analyze_stop.wait(wait_s)

    def session_time(self) -> float:
        _start, end = self.recorder.time_range()
        return float(end)

    def audio_time_range(self) -> tuple[float, float]:
        return self.recorder.time_range()

    def get_state(self) -> dict:
        session_t = self.recorder.time_range()[1]
        with self._lock:
            return {
                "level": self.level,
                "frequency": self.frequency,
                "note": dict(self.note_info),
                "freqs": self.freqs,
                "mags_db": self.mags_db,
                "running": self.running,
                "session_time": session_t,
                "demucs_status": self.demucs_status,
                "acapella_mode": self.acapella_mode,
                "backend": self.backend_summary(),
                "error": self.engine_error,
            }
