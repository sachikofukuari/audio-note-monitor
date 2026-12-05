"""Single authoritative real-time AudioEngine (mic, loopback, or system audio)."""

from __future__ import annotations

import logging
import socket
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


def _write_ring(ring: np.ndarray, data: np.ndarray, write_pos: int) -> tuple[int, bool]:
    """Write sequential samples/frames into circular `ring` starting at `write_pos`."""
    n = len(data)
    ring_len = len(ring)
    if n >= ring_len:
        ring[:] = data[-ring_len:]
        return 0, True
    end = write_pos + n
    if end <= ring_len:
        ring[write_pos:end] = data
    else:
        first = ring_len - write_pos
        ring[write_pos:] = data[:first]
        ring[: n - first] = data[first:]
    return end % ring_len, (end >= ring_len)


class ExternalPCMCapture:
    """Reads float32le PCM streamed from the native host over a local Unix socket."""

    def __init__(
        self,
        socket_path: str,
        *,
        sample_rate: int = 48000,
        channels: int = 1,
        write_callback,
    ) -> None:
        self.socket_path = str(socket_path)
        self.sample_rate = max(8000, int(sample_rate))
        self.channels = max(1, min(2, int(channels)))
        self._write_callback = write_callback
        self._stop = threading.Event()
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self.error: str | None = None

    def start(self) -> None:
        self._stop.clear()
        self.error = None
        deadline = time.monotonic() + 1.5
        last_err: Exception | None = None
        sock: socket.socket | None = None
        while not self._stop.is_set():
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(2.0)
            try:
                s.connect(self.socket_path)
                s.settimeout(0.25)
                sock = s
                break
            except (FileNotFoundError, ConnectionRefusedError, OSError) as exc:
                last_err = exc
                try:
                    s.close()
                except Exception:
                    pass
                if time.monotonic() >= deadline:
                    raise RuntimeError(
                        f"Could not connect to native audio stream ({self.socket_path}): {exc}"
                    ) from exc
                self._stop.wait(0.02)
        if sock is None:
            raise RuntimeError(f"Could not connect to native audio stream: {last_err}")
        self._sock = sock
        self._thread = threading.Thread(
            target=self._read_loop, daemon=True, name="ext-pcm-reader"
        )
        self._thread.start()

    def _read_loop(self) -> None:
        sock = self._sock
        if sock is None:
            return
        ch = self.channels
        bytes_per_frame = 4 * ch
        chunk_bytes = 2048 * bytes_per_frame
        rem = b""
        try:
            while not self._stop.is_set():
                try:
                    data = sock.recv(chunk_bytes)
                except socket.timeout:
                    continue
                if not data:
                    break
                buf = rem + data if rem else data
                n = (len(buf) // bytes_per_frame) * bytes_per_frame
                if n <= 0:
                    rem = buf
                    continue
                rem = buf[n:]
                samples = np.frombuffer(buf[:n], dtype="<f4").astype(np.float32, copy=True)
                if ch == 1:
                    self._write_callback(samples)
                else:
                    frames = len(samples) // ch
                    self._write_callback(samples[: frames * ch].reshape(frames, ch))
        except Exception as exc:
            if not self._stop.is_set():
                self.error = str(exc)
                logger.debug("External PCM reader stopped: %s", exc)

    def stop(self) -> None:
        self._stop.set()
        sock = self._sock
        self._sock = None
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass
            try:
                sock.close()
            except Exception:
                pass
        thread = self._thread
        self._thread = None
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.0)


class AudioEngine:
    """Captures mic / device audio OR system audio, estimates live pitch."""

    def __init__(self) -> None:
        self.sample_rate = SAMPLE_RATE
        self.device: DeviceId = None
        self.device_name: str = ""
        self._stream: sd.InputStream | None = None
        self._system: SystemAudioCapture | WindowsSystemAudioCapture | None = None
        self._external: ExternalPCMCapture | None = None
        self._lock = threading.Lock()
        self._ring = np.zeros(int(SAMPLE_RATE * BUFFER_SECONDS), dtype=np.float32)
        self._stereo_ring: np.ndarray | None = None
        self._write_pos = 0
        self._filled = False
        self._frames_received = 0
        self._nonzero_frames = 0
        self._peak_seen = 0.0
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
        self.demucs_status = "off"
        self.engine_error: str | None = None
        self._last_crepe_err_ts = 0.0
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
            stereo = np.ascontiguousarray(arr[:, :2], dtype=np.float32)
            mono = (0.5 * (stereo[:, 0] + stereo[:, 1])).astype(np.float32)
        else:
            stereo = None
            mono = arr.reshape(-1)

        if len(mono) == 0:
            return

        self.recorder.write(mono)

        with self._lock:
            prev_pos = self._write_pos
            ring_len = len(self._ring)
            next_pos, wrapped = _write_ring(self._ring, mono, prev_pos)
            if stereo is not None:
                if self._stereo_ring is None or len(self._stereo_ring) != ring_len:
                    self._stereo_ring = np.zeros((ring_len, 2), dtype=np.float32)
                _write_ring(self._stereo_ring, stereo, prev_pos)
            self._write_pos = next_pos
            if wrapped:
                self._filled = True
            self._frames_received += len(mono)
            self._nonzero_frames += int(np.count_nonzero(mono))
            peak = float(np.max(np.abs(mono)))
            if peak > self._peak_seen:
                self._peak_seen = peak
            self.level = float(np.sqrt(np.mean(mono.astype(np.float64) ** 2)))

    def _reset_ring(self, sample_rate: int) -> None:
        sr = max(8000, int(sample_rate))
        with self._lock:
            self.sample_rate = sr
            self._ring = np.zeros(int(sr * BUFFER_SECONDS), dtype=np.float32)
            self._stereo_ring = None
            self._write_pos = 0
            self._filled = False
            self._frames_received = 0
            self._nonzero_frames = 0
            self._peak_seen = 0.0
        self.recorder.reset(sample_rate=sr)

    def _prepare_for_start(self, device: DeviceId, device_name: str) -> None:
        self.stop(release_models=False)
        self.device = device
        self.device_name = device_name or ""
        self.engine_error = None
        self._last_crepe_err_ts = 0.0
        self._octave.reset()
        self._voiced_active = False
        self._unvoiced_streak = 0

        # Pre-warm scipy/highpass before any realtime audio callback executes
        try:
            highpass_filter(np.zeros(64, dtype=np.float32), 48000, 90.0)
        except Exception:
            pass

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

    def _launch_analysis_thread(self) -> None:
        self.running = True
        self._sync_demucs_worker()
        self._analyze_stop = threading.Event()
        self._analyze_thread = threading.Thread(
            target=self._analyze_loop, daemon=True, name="analyze_loop"
        )
        self._analyze_thread.start()

    def start_external_pcm(
        self,
        *,
        socket_path: str,
        sample_rate: int = 48000,
        channels: int = 1,
        device: DeviceId = None,
        device_name: str = "",
    ) -> None:
        """Start Live Monitor using float32le PCM streamed from the native host over Unix socket."""
        self._prepare_for_start(device, device_name)
        sr = max(8000, int(sample_rate))
        ch = max(1, min(2, int(channels)))
        self._reset_ring(sr)
        cap = ExternalPCMCapture(
            socket_path,
            sample_rate=sr,
            channels=ch,
            write_callback=self._push_samples,
        )
        try:
            cap.start()
            self._external = cap
            logger.info(
                "Connected external PCM capture device=%r (%s) at %d Hz, %d ch",
                device,
                self.device_name,
                sr,
                ch,
            )
        except Exception as e:
            self.running = False
            self._external = None
            raise RuntimeError(str(e)) from e

        self._launch_analysis_thread()

    def start(self, device: DeviceId = None, device_name: str = "") -> None:
        self._prepare_for_start(device, device_name)

        if device == SYSTEM_AUDIO_ID:
            try:
                self._reset_ring(48000)
                self._system = create_system_audio_capture(self._ring, self._push_samples)
                self._system.start()
                rate = int(self._system.sample_rate) or 48000
                if rate != self.sample_rate:
                    self._reset_ring(rate)
            except Exception as e:
                self.running = False
                self._system = None
                raise RuntimeError(str(e)) from e
        else:
            self._reset_ring(self.sample_rate)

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
                if int(actual_sr) != self.sample_rate:
                    self._reset_ring(int(actual_sr))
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

        self._launch_analysis_thread()

    def _sync_demucs_worker(self) -> None:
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
        if self._external is not None:
            try:
                self._external.stop()
            except Exception:
                pass
            self._external = None
        with self._lock:
            self._stereo_ring = None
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

    def _snapshot_full_mix(self, max_n: int) -> np.ndarray:
        with self._lock:
            if not self._filled and self._write_pos == 0:
                return np.zeros(0, dtype=np.float32)
            ring = (
                self._stereo_ring
                if (self._stereo_ring is not None and len(self._stereo_ring) == len(self._ring))
                else self._ring
            )
            if not self._filled:
                ordered = ring[: self._write_pos].copy()
            else:
                ordered = np.concatenate((ring[self._write_pos :], ring[: self._write_pos]))
        if max_n > 0 and len(ordered) > max_n:
            ordered = ordered[-max_n:]
        return ordered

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
                    raw_mix = self._snapshot_full_mix(max_n)
                    if raw_mix is not None and len(raw_mix) >= 256:
                        buf = prepare_full_mix_chunk(
                            raw_mix,
                            self.sample_rate,
                            instrumental_keep=0.45,
                        )
                    else:
                        buf = raw_mix
                else:
                    self.demucs_status = "off"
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
                        except Exception as exc:
                            now = time.monotonic()
                            if now - self._last_crepe_err_ts >= 5.0:
                                self._last_crepe_err_ts = now
                                logger.warning("Live CREPE estimate failed: %s", exc)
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
                "error": self.engine_error or (self._external.error if self._external is not None else None),
                "frames_received": int(self._frames_received),
                "signal_detected": bool(self._peak_seen > 1e-6),
            }
