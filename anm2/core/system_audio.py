"""
Cross-platform System Audio loopback capture:
- macOS 14.2+: native Core Audio process-tap helper (`system-audio-capture`, zero virtual driver).
- Windows 10/11: native WASAPI Loopback (`pyaudiowpatch` -> `soundcard` -> PortAudio Stereo Mix / Loopback fallback, zero virtual cable).

Callback receives float32 PCM: shape (frames,) mono or (frames, 2) stereo.
"""

from __future__ import annotations

import importlib.util
import logging
import os
import re
import subprocess
import sys
import threading
from pathlib import Path

import numpy as np

from .paths import PROJECT_ROOT, subprocess_window_kwargs

logger = logging.getLogger(__name__)

READY_RE = re.compile(
    r"READY\s+sample_rate=(\d+)\s+channels=(\d+)\s+format=(\S+)",
    re.IGNORECASE,
)

_WIN_LOOPBACK_KEYWORDS = (
    "stereo mix",
    "what u hear",
    "wave out",
    "loopback",
    "vb-audio",
    "cable output",
    "voicemeeter",
)


def system_audio_label(platform_name: str | None = None) -> str:
    """Human-friendly System Audio input label for the active OS."""
    plat = platform_name or sys.platform
    if plat == "win32":
        return "System Audio (what your PC is playing)"
    if plat == "darwin":
        return "System Audio (what your Mac is playing)"
    return "System Audio (desktop loopback)"


def find_helper() -> Path | None:
    """Locate macOS system-audio-capture binary next to the app bundle or dev workspace."""
    if sys.platform != "darwin":
        return None

    candidates: list[Path] = []
    env = os.environ.get("AUDIO_NOTE_MONITOR_HELPER")
    if env:
        candidates.append(Path(env))

    candidates.extend(
        [
            # .app/Contents/Resources/app/../native/system-audio-capture
            PROJECT_ROOT.parent / "native" / "system-audio-capture",
            # Dev workspace root: audio-note-monitor-v2/native/system-audio-capture
            PROJECT_ROOT / "native" / "system-audio-capture",
            # Frozen / bundle executable sibling Resources/native
            Path(sys.executable).resolve().parent.parent
            / "Resources"
            / "native"
            / "system-audio-capture",
        ]
    )

    seen: set[str] = set()
    for p in candidates:
        key = str(p)
        if key in seen:
            continue
        seen.add(key)
        try:
            if p.is_file() and os.access(p, os.X_OK):
                return p
        except Exception:
            continue
    return None


def _windows_loopback_backend_available() -> bool:
    """Fast non-blocking check whether Windows WASAPI loopback capture is available."""
    try:
        if importlib.util.find_spec("pyaudiowpatch") is not None:
            return True
        if importlib.util.find_spec("soundcard") is not None:
            return True
    except Exception:
        pass
    try:
        import sounddevice as sd

        for d in sd.query_devices():
            if int(d.get("max_input_channels") or 0) < 1:
                continue
            nm = str(d.get("name") or "").lower()
            if any(k in nm for k in _WIN_LOOPBACK_KEYWORDS):
                return True
    except Exception:
        pass
    return False


def system_audio_available() -> bool:
    """Return True if native System Audio capture is supported on the current host."""
    if sys.platform == "darwin":
        return find_helper() is not None
    if sys.platform == "win32":
        return _windows_loopback_backend_available()
    return False


class SystemAudioCapture:
    """
    Spawns the macOS native Core Audio helper and feeds float32 samples into write_callback.

    write_callback(audio: np.ndarray):
      - mono: shape (n,)
      - stereo: shape (n, 2)
    """

    def __init__(self, ring: np.ndarray | None, write_callback) -> None:
        self._ring_unused = ring
        self._write_callback = write_callback
        self._proc: subprocess.Popen | None = None
        self._reader: threading.Thread | None = None
        self._stderr_thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.sample_rate = 48000
        self.channels = 1
        self.error: str | None = None
        self.ready = threading.Event()

    def start(self) -> None:
        helper = find_helper()
        if helper is None:
            raise RuntimeError(
                "System audio helper not found. Rebuild with:\n"
                "  cd native && bash build.sh\n"
                "then reinstall the app (bash install_app.sh)."
            )

        self._stop.clear()
        self.error = None
        self.ready.clear()

        self._proc = subprocess.Popen(
            [str(helper)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
            **subprocess_window_kwargs(),
        )

        self._stderr_thread = threading.Thread(
            target=self._read_stderr, daemon=True, name="sys-audio-stderr"
        )
        self._stderr_thread.start()

        if not self.ready.wait(timeout=5.0):
            err = self.error or "Timed out waiting for system audio capture to start."
            self.stop()
            raise RuntimeError(
                err
                + "\n\nOn first use, macOS may ask for System Audio Recording permission. "
                "Enable it in System Settings → Privacy & Security → "
                "Screen & System Audio Recording (or Microphone), then try again."
            )
        if self.error:
            msg = self.error
            self.stop()
            raise RuntimeError(msg)

        self._reader = threading.Thread(
            target=self._read_stdout, daemon=True, name="sys-audio-stdout"
        )
        self._reader.start()

    def _read_stderr(self) -> None:
        proc = self._proc
        if proc is None or proc.stderr is None:
            return
        try:
            for raw in iter(proc.stderr.readline, b""):
                if self._stop.is_set():
                    break
                line = raw.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                m = READY_RE.search(line)
                if m:
                    self.sample_rate = int(m.group(1))
                    self.channels = max(1, int(m.group(2)))
                    self.ready.set()
                    continue
                if line.startswith("ERROR"):
                    self.error = line
                    self.ready.set()
                    continue
        except Exception as e:
            self.error = str(e)
            self.ready.set()

    def _read_stdout(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        ch = max(1, int(self.channels))
        bytes_per_frame = 4 * ch
        chunk_bytes = 2048 * bytes_per_frame
        rem = b""
        try:
            while not self._stop.is_set():
                data = proc.stdout.read(chunk_bytes)
                if not data:
                    break
                buf = rem + data if rem else data
                n = (len(buf) // bytes_per_frame) * bytes_per_frame
                if n <= 0:
                    rem = buf
                    continue
                rem = buf[n:]
                samples = np.frombuffer(buf[:n], dtype=np.float32).copy()
                if ch == 1:
                    self._write_callback(samples)
                else:
                    frames = len(samples) // ch
                    stereo = samples[: frames * ch].reshape(frames, ch)
                    self._write_callback(stereo[:, :2])
        except Exception as e:
            if not self._stop.is_set():
                logger.debug("System audio stdout reader stopped: %s", e)

    def stop(self) -> None:
        self._stop.set()
        proc = self._proc
        self._proc = None
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            for pipe in (proc.stdout, proc.stderr):
                if pipe is not None:
                    try:
                        pipe.close()
                    except Exception:
                        pass


class WindowsSystemAudioCapture:
    """
    Captures Windows 10/11 desktop output directly via WASAPI Loopback (zero virtual cable).

    Tier 1: PyAudioWPatch (`pyaudiowpatch` WASAPI default speaker loopback)
    Tier 2: `soundcard` (`include_loopback=True` on default speaker)
    Tier 3: `sounddevice` Stereo Mix / What U Hear / Loopback input device fallback
    """

    def __init__(self, ring: np.ndarray | None, write_callback) -> None:
        self._ring_unused = ring
        self._write_callback = write_callback
        self._stop = threading.Event()
        self.sample_rate = 48000
        self.channels = 2
        self.error: str | None = None
        self.ready = threading.Event()

        self._pa_instance = None
        self._pa_stream = None
        self._sd_stream = None
        self._sc_thread: threading.Thread | None = None

    def start(self) -> None:
        self._stop.clear()
        self.error = None
        self.ready.clear()

        errors: list[str] = []

        # Tier 1: PyAudioWPatch WASAPI Loopback
        try:
            import pyaudiowpatch as pyaudio  # type: ignore

            pa = pyaudio.PyAudio()
            try:
                loopback = pa.get_default_wasapi_loopback()
                sr = int(round(float(loopback.get("defaultSampleRate") or 48000)))
                ch = max(1, int(loopback.get("maxInputChannels") or 2))
                self.sample_rate = sr
                self.channels = min(2, ch)

                def _pa_cb(in_data, frame_count, time_info, status):  # noqa: ARG001
                    if not self._stop.is_set() and in_data:
                        arr = np.frombuffer(in_data, dtype=np.float32).copy()
                        if ch == 1:
                            self._write_callback(arr)
                        else:
                            frames = len(arr) // ch
                            shaped = arr[: frames * ch].reshape(frames, ch)
                            self._write_callback(shaped[:, :2])
                    return (None, pyaudio.paContinue)

                stream = pa.open(
                    format=pyaudio.paFloat32,
                    channels=ch,
                    rate=sr,
                    frames_per_buffer=1024,
                    input=True,
                    input_device_index=int(loopback["index"]),
                    stream_callback=_pa_cb,
                )
                stream.start_stream()
                self._pa_instance = pa
                self._pa_stream = stream
                self.ready.set()
                logger.info(
                    "Started Windows WASAPI loopback via PyAudioWPatch (%s @ %d Hz, %d ch)",
                    loopback.get("name"),
                    sr,
                    ch,
                )
                return
            except Exception:
                try:
                    pa.terminate()
                except Exception:
                    pass
                raise
        except Exception as e:
            errors.append(f"PyAudioWPatch WASAPI: {e}")

        # Tier 2: soundcard WASAPI Loopback
        try:
            import soundcard as sc  # type: ignore

            speaker = sc.default_speaker()
            if speaker is None:
                raise RuntimeError("No default Windows output speaker active.")
            mic = sc.get_microphone(id=str(speaker.name), include_loopback=True)
            self.sample_rate = 48000
            self.channels = 2

            def _sc_worker() -> None:
                try:
                    with mic.recorder(samplerate=self.sample_rate, channels=2, blocksize=1024) as rec:
                        self.ready.set()
                        while not self._stop.is_set():
                            data = rec.record(numframes=1024)
                            if data is not None and len(data) > 0:
                                arr = np.asarray(data, dtype=np.float32)
                                self._write_callback(arr[:, :2] if arr.ndim == 2 else arr)
                except Exception as exc:
                    self.error = str(exc)
                    self.ready.set()

            self._sc_thread = threading.Thread(
                target=_sc_worker, daemon=True, name="win-wasapi-loopback"
            )
            self._sc_thread.start()
            if self.ready.wait(timeout=3.5) and not self.error:
                logger.info("Started Windows WASAPI loopback via soundcard (%s)", speaker.name)
                return
            errors.append(f"soundcard loopback: {self.error or 'timeout'}")
            self.stop()
            self._stop.clear()
        except Exception as e:
            errors.append(f"soundcard loopback: {e}")

        # Tier 3: sounddevice Stereo Mix / Loopback endpoint
        try:
            import sounddevice as sd

            devs = sd.query_devices()
            loop_idx = None
            loop_info = None
            for idx, d in enumerate(devs):
                if int(d.get("max_input_channels") or 0) < 1:
                    continue
                nm = str(d.get("name") or "").lower()
                if any(k in nm for k in _WIN_LOOPBACK_KEYWORDS):
                    loop_idx = idx
                    loop_info = d
                    break

            if loop_idx is None or loop_info is None:
                raise RuntimeError("No Stereo Mix / Loopback input device enabled.")

            sr = int(round(float(loop_info.get("default_samplerate") or 48000)))
            ch = max(1, min(2, int(loop_info.get("max_input_channels") or 2)))

            def _sd_cb(indata, frames, time_info, status):  # noqa: ARG001
                if not self._stop.is_set():
                    if indata.ndim == 2 and indata.shape[1] >= 2:
                        self._write_callback(indata[:, :2].copy())
                    else:
                        mono = indata[:, 0] if indata.ndim > 1 else indata
                        self._write_callback(mono.copy())

            stream = sd.InputStream(
                device=loop_idx,
                channels=ch,
                samplerate=sr,
                blocksize=1024,
                dtype="float32",
                callback=_sd_cb,
            )
            stream.start()
            self._sd_stream = stream
            self.sample_rate = sr
            self.channels = ch
            self.ready.set()
            logger.info("Started Windows loopback via sounddevice index=%d (%s)", loop_idx, loop_info.get("name"))
            return
        except Exception as e:
            errors.append(f"PortAudio loopback: {e}")

        detail = "\n  • ".join(errors)
        raise RuntimeError(
            "Windows System Audio loopback could not be opened.\n"
            "Install PyAudioWPatch (`pip install pyaudiowpatch`) or enable 'Stereo Mix' in "
            "Windows Sound Settings → More sound settings → Recording.\n\n"
            f"Details:\n  • {detail}"
        )

    def stop(self) -> None:
        self._stop.set()
        if self._pa_stream is not None:
            try:
                self._pa_stream.stop_stream()
                self._pa_stream.close()
            except Exception:
                pass
            self._pa_stream = None
        if self._pa_instance is not None:
            try:
                self._pa_instance.terminate()
            except Exception:
                pass
            self._pa_instance = None
        if self._sd_stream is not None:
            try:
                self._sd_stream.abort()
            except Exception:
                pass
            try:
                self._sd_stream.close()
            except Exception:
                pass
            self._sd_stream = None
        if self._sc_thread is not None and self._sc_thread.is_alive():
            self._sc_thread.join(timeout=1.0)
        self._sc_thread = None


def create_system_audio_capture(ring: np.ndarray | None, write_callback):
    """Instantiate the platform-appropriate native System Audio loopback capturer."""
    if sys.platform == "win32":
        return WindowsSystemAudioCapture(ring, write_callback)
    return SystemAudioCapture(ring, write_callback)
