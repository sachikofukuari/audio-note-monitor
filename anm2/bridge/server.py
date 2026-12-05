"""
Headless NDJSON IPC server exposing AudioEngine, Song Studio (yt-dlp + Demucs + CREPE),
Saved Library, Preferences, Updater, and System Health over stdin/stdout without PyQt6.

Protocol:
- Input (stdin): One UTF-8 JSON object per line, e.g. {"id": "...", "cmd": "init", ...}
- Output (stdout): One UTF-8 JSON object per line, e.g. {"event": "ready", "id": "...", ...}
- All Python logging and any stray third-party stdout writes go to sys.stderr.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import math
import os
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Any, Optional

import numpy as np

from anm2.core.audio_io import (
    SYSTEM_AUDIO_ID,
    is_bluetooth_device,
    list_output_devices,
    open_output_stream,
    resolve_device_in_list,
)
from anm2.core.crepe import (
    crepe_available,
    preload_async as crepe_preload_async,
    release_crepe_resources,
)
from anm2.core.diagnostics import classify_error, collect_system_health
from anm2.core.engine import AudioEngine
from anm2.core.library import (
    HistoryEntry,
    clear_storage,
    format_bytes,
    import_v1_history,
    load_entry_as_result,
    load_history,
    register_job_result,
    remove_history_entry,
    storage_size_bytes,
)
from anm2.core.logging_setup import setup_logging
from anm2.core.paths import ensure_dirs, ensure_runtime_path, resolve_ca_bundle
from anm2.core.pipeline import (
    JobCancelEvent,
    JobCancelled,
    OfflineJobResult,
    _write_pitch_sidecar,
    crepe_track_audio_with_raw,
    load_audio_mono,
    parse_timestamp,
    probe_audio_info,
    release_demucs_cache,
    resample_mono,
    retrack_existing_job,
    run_local_file_job,
    run_offline_job,
    validate_remote_url,
)
from anm2 import __version__
from anm2.core.app_updater import (
    AppUpdateStatus,
    check_for_app_update,
    install_app_update,
    open_release_page,
    skip_app_update_version,
)
from anm2.core.prefs import load_prefs, save_prefs
from anm2.core.recorder import SessionPlayer
from anm2.core.system_audio import system_audio_available
from anm2.core.updater import check_and_maybe_update, upgrade_ytdlp_packages
from anm2.core.vocal import demucs_available

logger = logging.getLogger("anm2.bridge")


def _clean_float(v: Any, digits: int | None = None) -> float | None:
    if v is None:
        return None
    try:
        f = float(v)
    except Exception:
        return None
    if not math.isfinite(f):
        return None
    return round(f, digits) if digits is not None else f


def _gate_midi_by_audio_energy(
    t: np.ndarray,
    midi: np.ndarray,
    audio: np.ndarray | None,
    sr: int,
    *,
    rel_floor: float = 0.07,
) -> np.ndarray:
    """Vectorized O(N) energy gate using cumulative sum of squares."""
    m = np.asarray(midi, dtype=np.float64).copy()
    if audio is None or len(audio) < 64 or len(t) == 0:
        return m
    arr = np.asarray(audio, dtype=np.float32).reshape(-1)
    peak = float(np.max(np.abs(arr))) if len(arr) else 0.0
    if peak < 1e-8:
        return np.full_like(m, np.nan)
    thr = peak * float(rel_floor)
    half = max(32, int(0.02 * sr))

    cs2 = np.empty(len(arr) + 1, dtype=np.float64)
    cs2[0] = 0.0
    np.cumsum(np.square(arr, dtype=np.float64), out=cs2[1:])

    centers = np.clip(
        np.rint(np.asarray(t, dtype=np.float64) * float(sr)).astype(np.int64),
        0,
        len(arr) - 1,
    )
    a0 = np.maximum(0, centers - half)
    a1 = np.minimum(len(arr), centers + half)
    valid = a1 > a0
    rms = np.zeros(len(t), dtype=np.float64)
    rms[valid] = np.sqrt(
        np.maximum(0.0, (cs2[a1[valid]] - cs2[a0[valid]]) / (a1[valid] - a0[valid]))
    )
    m[rms < thr] = np.nan
    return m


def _display_energy_floor(sensitivity_pct: float, *, acapella: bool) -> float:
    s = max(0.0, min(1.0, float(sensitivity_pct) / 100.0))
    return float(0.12 - 0.09 * s) if acapella else float(0.07 - 0.05 * s)


def _serialize_curve(
    t: np.ndarray | None,
    midi: np.ndarray | None,
) -> tuple[list[float], list[float | None]]:
    if t is None or midi is None or len(t) == 0 or len(midi) == 0:
        return [], []
    n = min(len(t), len(midi))
    t_arr = np.asarray(t[:n], dtype=np.float64)
    m_arr = np.asarray(midi[:n], dtype=np.float64)
    if n > 1 and np.any(np.diff(t_arr) < 0):
        order = np.argsort(t_arr)
        t_arr = t_arr[order]
        m_arr = m_arr[order]

    ts = [round(float(x), 3) if math.isfinite(float(x)) else 0.0 for x in t_arr]
    ms = [round(float(y), 3) if math.isfinite(float(y)) else None for y in m_arr]
    return ts, ms


def _serialize_history(entries: list[HistoryEntry]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for e in entries:
        out.append(
            {
                "entry_id": e.entry_id,
                "video_id": e.video_id,
                "url": e.url,
                "title": e.title,
                "display_label": e.display_label(),
                "clip_start": _clean_float(e.clip_start, 2),
                "clip_end": _clean_float(e.clip_end, 2),
                "duration": round(float(e.duration or 0.0), 2),
                "sample_rate": int(e.sample_rate or 44100),
                "has_acapella": bool(e.acapella),
                "created_at": float(e.created_at or 0.0),
                "updated_at": float(e.updated_at or 0.0),
            }
        )
    return out


class OfflineAudioPlayer:
    """Thread-safe mono output playback for Song Studio sessions."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stream = None
        self._audio = np.zeros(0, dtype=np.float32)
        self._pos = 0
        self._sr = 44100
        self._playing = False
        self._volume = 0.8

    @property
    def playing(self) -> bool:
        with self._lock:
            return self._playing

    def set_volume(self, volume: float) -> None:
        with self._lock:
            self._volume = float(np.clip(volume, 0.0, 1.0))

    def position_time(self) -> float:
        with self._lock:
            return self._pos / float(max(1, self._sr))

    def seek(self, t_seconds: float) -> None:
        with self._lock:
            idx = max(0, int(round(float(t_seconds) * float(max(1, self._sr)))))
            if len(self._audio) > 0:
                idx = min(len(self._audio), idx)
            self._pos = idx

    def start(
        self,
        audio: np.ndarray,
        native_sr: int,
        t_seconds: float,
        *,
        output_device: int | str | None = None,
    ) -> None:
        self.stop()
        arr = np.ascontiguousarray(audio, dtype=np.float32).reshape(-1)
        if len(arr) == 0:
            return
        native_sr = max(8000, int(native_sr))
        with self._lock:
            self._sr = native_sr
            self._audio = arr
            self._pos = min(len(arr), max(0, int(round(max(0.0, t_seconds) * native_sr))))
            self._playing = True

        def callback(outdata, frames, time_info, status):  # noqa: ARG001
            with self._lock:
                if not self._playing:
                    outdata.fill(0)
                    return
                pos = self._pos
                buf = self._audio
                end = min(len(buf), pos + frames)
                n = end - pos
                if n <= 0:
                    outdata.fill(0)
                    self._playing = False
                    return
                chunk = buf[pos:end]
                gain = float(self._volume)
                if gain < 0.999:
                    chunk = chunk * gain
                ch = outdata.shape[1] if outdata.ndim > 1 else 1
                if ch >= 2:
                    outdata[:n, 0] = chunk
                    outdata[:n, 1] = chunk
                    if n < frames:
                        outdata[n:, :] = 0
                else:
                    outdata[:n, 0] = chunk
                    if n < frames:
                        outdata[n:, 0] = 0
                self._pos = end
                if end >= len(buf):
                    self._playing = False

        try:
            stream, stream_sr, _ch = open_output_stream(
                callback,
                sample_rate=native_sr,
                device=output_device,
                channels_prefer=2,
            )
            if int(stream_sr) != native_sr and len(arr) > 1:
                resampled = resample_mono(arr, native_sr, int(stream_sr))
                with self._lock:
                    t_now = self._pos / float(max(1, native_sr))
                    self._audio = resampled
                    self._sr = int(stream_sr)
                    self._pos = min(len(resampled), max(0, int(round(t_now * stream_sr))))
            with self._lock:
                self._stream = stream
        except Exception:
            self.stop()
            raise

    def stop(self) -> None:
        with self._lock:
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
            self._audio = np.zeros(0, dtype=np.float32)


class BridgeServer:
    """Dispatches NDJSON commands and streams telemetry/events to the native UI."""

    def __init__(self, out_stream) -> None:
        self._out = out_stream
        self._write_lock = threading.Lock()
        self._stop_event = threading.Event()

        self.engine = AudioEngine()
        self.live_player = SessionPlayer(self.engine.recorder)
        self.offline_player = OfflineAudioPlayer()
        self._output_volume = 0.8
        self._output_device: int | str | None = None

        self._job_lock = threading.Lock()
        self._job_thread: threading.Thread | None = None
        self._active_job_id: int = 0
        self._active_job_cancel: JobCancelEvent | None = None
        self._active_client_job_id: str | None = None
        self._job: OfflineJobResult | None = None
        self._audio_full: np.ndarray | None = None
        self._audio_aca: np.ndarray | None = None
        self._sr_full: int = 44100
        self._sr_aca: int = 44100
        self._use_acapella: bool = True
        self._crepe_sens: float = 55.0

        self._app_update_lock = threading.Lock()
        self._app_update_thread: threading.Thread | None = None
        self._app_update_cancel = threading.Event()
        self._latest_app_update: AppUpdateStatus | None = None

        self._pump_thread = threading.Thread(
            target=self._telemetry_loop,
            name="bridge-telemetry",
            daemon=True,
        )
        self._pump_thread.start()

    def emit(self, payload: dict[str, Any]) -> None:
        line = json.dumps(payload, allow_nan=False, separators=(",", ":"))
        with self._write_lock:
            if self._stop_event.is_set() and payload.get("event") != "bye":
                return
            self._out.write(line + "\n")
            self._out.flush()

    def _emit_reply(self, req_id: str | None, event: str, **data: Any) -> None:
        msg: dict[str, Any] = {"event": event}
        if req_id is not None:
            msg["id"] = req_id
        msg.update(data)
        self.emit(msg)

    def _emit_error(self, req_id: str | None, context: str, exc: Exception | str) -> None:
        advice = classify_error(exc)
        self._emit_reply(
            req_id,
            "error_advice",
            context=context,
            advice=dataclasses.asdict(advice),
            raw=str(exc),
        )

    def _telemetry_loop(self) -> None:
        tick_i = 0
        was_live_playing = False
        was_offline_playing = False
        while not self._stop_event.wait(0.016):
            try:
                if self.engine.running:
                    st = self.engine.get_state()
                    note = st.get("note") or {}
                    tick_i += 1
                    msg: dict[str, Any] = {
                        "event": "live_tick",
                        "t": round(float(st.get("session_time") or 0.0), 3),
                        "level": round(float(st.get("level") or 0.0), 5),
                        "freq_hz": _clean_float(st.get("frequency"), 2),
                        "note": note.get("note") or "—",
                        "octave": note.get("octave"),
                        "cents": round(float(note.get("cents") or 0.0), 1),
                        "midi_f": _clean_float(note.get("midi_f"), 3),
                        "running": bool(st.get("running")),
                        "demucs_status": st.get("demucs_status") or "off",
                        "acapella_mode": bool(st.get("acapella_mode")),
                        "backend": st.get("backend") or "",
                        "bt_warning": self.engine.is_using_bluetooth_input(),
                        "error": st.get("error"),
                        "frames_received": int(st.get("frames_received") or 0),
                        "signal_detected": bool(st.get("signal_detected")),
                        "audio_range": [
                            round(float(x), 3) for x in self.engine.audio_time_range()
                        ],
                    }
                    if tick_i % 3 == 0:
                        freqs = st.get("freqs")
                        mags = st.get("mags_db")
                        if freqs is not None and mags is not None and len(freqs) > 4:
                            # Downsample spectrum logarithmically into 96 clean bins (25 Hz - 8 kHz)
                            f_arr = np.asarray(freqs, dtype=np.float64)
                            m_arr = np.asarray(mags, dtype=np.float64)
                            mask = (f_arr >= 25.0) & (f_arr <= 8000.0) & np.isfinite(m_arr)
                            if np.any(mask):
                                f_sel = f_arr[mask]
                                m_sel = m_arr[mask]
                                grid = np.geomspace(25.0, min(8000.0, float(f_sel[-1])), 96)
                                interp_m = np.interp(grid, f_sel, m_sel)
                                msg["spectrum"] = {
                                    "freqs": [round(float(v), 1) for v in grid],
                                    "mags": [round(float(v), 1) for v in interp_m],
                                }
                    self.emit(msg)

                lp = bool(self.live_player.playing)
                if lp or was_live_playing:
                    was_live_playing = lp
                    self.emit(
                        {
                            "event": "live_playhead",
                            "t": round(float(self.live_player.position_time()), 3),
                            "playing": lp,
                        }
                    )

                op = bool(self.offline_player.playing)
                if op or was_offline_playing:
                    was_offline_playing = op
                    self.emit(
                        {
                            "event": "offline_playhead",
                            "t": round(float(self.offline_player.position_time()), 3),
                            "playing": op,
                        }
                    )
            except Exception as e:
                logger.debug("Telemetry pump warning: %s", e)

    def _device_lists(self, *, refresh: bool = False) -> dict[str, Any]:
        sys_avail = system_audio_available()
        inputs_raw = self.engine.list_input_devices(refresh=refresh)
        outputs_raw = list_output_devices(refresh=refresh)

        inputs = []
        for dev_id, name in inputs_raw:
            inputs.append(
                {
                    "id": SYSTEM_AUDIO_ID if dev_id == SYSTEM_AUDIO_ID else dev_id,
                    "key": "__system__" if dev_id == SYSTEM_AUDIO_ID else str(dev_id),
                    "name": str(name),
                    "is_system_audio": dev_id == SYSTEM_AUDIO_ID,
                    "is_bluetooth": is_bluetooth_device(name),
                }
            )
        outputs = []
        for dev_id, name in outputs_raw:
            outputs.append(
                {
                    "id": dev_id,
                    "key": "default" if dev_id is None else str(dev_id),
                    "name": str(name),
                }
            )
        return {
            "inputs": inputs,
            "outputs": outputs,
            "system_audio_available": sys_avail,
        }

    def _resolve_output_device(self, key: Any, name: str = "") -> int | str | None:
        if key in (None, "", "default"):
            if not name:
                return None
        outputs = list_output_devices(refresh=False)
        want_id = None if key in (None, "", "default") else key
        if isinstance(want_id, str) and want_id.lstrip("-").isdigit():
            want_id = int(want_id)
        return resolve_device_in_list(outputs, want_id, name or "")

    def _resolve_input_device(self, key: Any, name: str = "") -> Any:
        if key == SYSTEM_AUDIO_ID or key == "__system__":
            return SYSTEM_AUDIO_ID
        inputs = self.engine.list_input_devices(refresh=False)
        want_id = key
        if isinstance(want_id, str) and want_id.lstrip("-").isdigit():
            want_id = int(want_id)
        resolved = resolve_device_in_list(inputs, want_id, name or "")
        return resolved

    def _build_offline_payload(
        self,
        job: OfflineJobResult,
        *,
        from_history: bool,
        crepe_sens: float,
    ) -> dict[str, Any]:
        sr_hint = int(job.sample_rate or 44100)
        if self._audio_full is None and Path(job.full_mix_path).is_file():
            try:
                self._audio_full, self._sr_full = load_audio_mono(job.full_mix_path)
            except Exception as e:
                logger.warning("Failed loading full mix audio: %s", e)
                self._audio_full, self._sr_full = None, sr_hint
        if self._audio_aca is None and job.acapella_path and Path(job.acapella_path).is_file():
            try:
                self._audio_aca, self._sr_aca = load_audio_mono(job.acapella_path)
            except Exception as e:
                logger.warning("Failed loading acapella audio: %s", e)
                self._audio_aca, self._sr_aca = None, sr_hint

        has_aca = (
            self._audio_aca is not None
            and job.acapella_t is not None
            and job.acapella_midi is not None
            and len(job.acapella_t) > 0
        )
        if not has_aca:
            self._use_acapella = False
        elif not from_history:
            self._use_acapella = True

        ts, ms, duration = self._compute_active_curve(job, crepe_sens=crepe_sens)
        voiced_pts = sum(1 for v in ms if v is not None)
        return {
            "title": job.title,
            "source_url": job.source_url,
            "full_mix_path": str(job.full_mix_path),
            "acapella_path": str(job.acapella_path) if job.acapella_path else None,
            "has_acapella": has_aca,
            "has_full_mix": self._audio_full is not None,
            "use_acapella": bool(self._use_acapella and has_aca),
            "duration": round(float(duration), 3),
            "sample_rate": int(self._sr_aca if (self._use_acapella and has_aca) else self._sr_full),
            "t": ts,
            "midi": ms,
            "voiced_count": voiced_pts,
            "from_history": from_history,
            "crepe_sensitivity": float((job.meta or {}).get("crepe_sensitivity") or (crepe_sens / 100.0)),
            "can_retrack": Path(job.full_mix_path).is_file(),
        }

    def _compute_active_curve(
        self,
        job: OfflineJobResult,
        *,
        crepe_sens: float,
    ) -> tuple[list[float], list[float | None], float]:
        use_aca = (
            self._use_acapella
            and job.acapella_t is not None
            and job.acapella_midi is not None
            and len(job.acapella_t) > 0
        )
        if use_aca:
            t_raw = np.asarray(job.acapella_t, dtype=np.float64).reshape(-1)
            m_raw = np.asarray(job.acapella_midi, dtype=np.float64).reshape(-1)
            audio = self._audio_aca
            sr = int(self._sr_aca or job.sample_rate or 44100)
        else:
            t_raw = np.asarray(job.full_t, dtype=np.float64).reshape(-1)
            m_raw = np.asarray(job.full_midi, dtype=np.float64).reshape(-1)
            audio = self._audio_full
            sr = int(self._sr_full or job.sample_rate or 44100)

        n = min(len(t_raw), len(m_raw))
        t_raw = t_raw[:n].copy()
        m_raw = m_raw[:n].copy()
        if (job.meta or {}).get("crepe_sensitivity") is None:
            m_raw = _gate_midi_by_audio_energy(
                t_raw,
                m_raw,
                audio,
                sr,
                rel_floor=_display_energy_floor(crepe_sens, acapella=use_aca),
            )

        ts, ms = _serialize_curve(t_raw, m_raw)
        dur = 0.0
        if audio is not None and len(audio) > 0:
            dur = len(audio) / float(max(1, sr))
        elif len(ts) > 1:
            dur = max(0.0, ts[-1])
        else:
            dur = float((job.meta or {}).get("duration") or 1.0)
        return ts, ms, max(0.1, dur)

    def _history_snapshot(self) -> dict[str, Any]:
        entries = load_history()
        b = storage_size_bytes()
        return {
            "history": _serialize_history(entries),
            "storage_bytes": int(b),
            "storage_label": format_bytes(b),
        }

    def _make_job_progress_cb(
        self,
        job_id: int,
        client_job_id: str | None,
        cancel_ev: JobCancelEvent,
    ):
        last_ts = [0.0]
        last_pct = [-1.0]
        last_stage = [""]

        def progress(payload_or_stage, pct_arg: float | None = None, text_arg: str | None = None) -> None:
            if cancel_ev.is_set() or self._active_job_id != job_id:
                return
            if isinstance(payload_or_stage, dict):
                stage = str(payload_or_stage.get("stage") or "working")
                pct = float(payload_or_stage.get("percent", 0.0))
                text = str(payload_or_stage.get("message") or "")
                eta_s = payload_or_stage.get("eta_s")
            else:
                stage = str(payload_or_stage or "working")
                pct = float(pct_arg if pct_arg is not None else 0.0)
                text = str(text_arg or "")
                eta_s = None

            pct = max(0.0, min(100.0, pct))
            now = time.monotonic()
            if (
                stage == last_stage[0]
                and pct < 100.0
                and abs(pct - last_pct[0]) < 0.5
                and (now - last_ts[0]) < 0.08
            ):
                return
            last_ts[0] = now
            last_pct[0] = pct
            last_stage[0] = stage

            if eta_s is not None:
                try:
                    eta_val = float(eta_s)
                    if np.isfinite(eta_val) and eta_val >= 1.0 and "ETA" not in text:
                        mins, secs = divmod(int(round(eta_val)), 60)
                        eta_txt = f"{mins}m {secs:02d}s" if mins > 0 else f"{secs}s"
                        text = f"{text} · ETA {eta_txt}" if text else f"ETA {eta_txt}"
                except Exception:
                    pass

            ev: dict[str, Any] = {
                "event": "job_progress",
                "job_id": job_id,
                "stage": stage,
                "percent": round(pct, 1),
                "message": text,
            }
            if client_job_id:
                ev["client_job_id"] = client_job_id
            self.emit(ev)

        return progress

    def _run_offline_worker(
        self,
        req_id: str | None,
        fn_factory,
        *,
        client_job_id: str | None = None,
    ) -> None:
        with self._job_lock:
            if (
                self._active_job_cancel is not None
                and not self._active_job_cancel.is_set()
                and self._job_thread is not None
                and self._job_thread.is_alive()
            ):
                self._emit_reply(
                    req_id,
                    "job_rejected",
                    message="Another Song Studio job is already running.",
                )
                return
            prev_thread = (
                self._job_thread
                if (self._job_thread is not None and self._job_thread.is_alive())
                else None
            )
            self._active_job_id += 1
            my_job_id = self._active_job_id
            my_cancel = JobCancelEvent()
            self._active_job_cancel = my_cancel
            self._active_client_job_id = client_job_id
            progress_cb = self._make_job_progress_cb(my_job_id, client_job_id, my_cancel)

            def runner() -> None:
                try:
                    # Wait briefly if a just-cancelled worker is still winding down to avoid concurrent MPS use
                    while prev_thread is not None and prev_thread.is_alive():
                        if my_cancel.is_set() or self._active_job_id != my_job_id:
                            raise JobCancelled("Cancelled by user")
                        prev_thread.join(timeout=0.05)

                    result = fn_factory(progress_cb, my_cancel)
                    if result is None:
                        with self._job_lock:
                            if self._active_job_id == my_job_id:
                                self._active_job_cancel = None
                                self._active_client_job_id = None
                        return

                    with self._job_lock:
                        if my_cancel.is_set() or self._active_job_id != my_job_id:
                            return
                        self._job = result
                        self._audio_full = (
                            np.asarray(result.audio_full, dtype=np.float32).reshape(-1)
                            if result.audio_full is not None
                            else None
                        )
                        self._audio_aca = (
                            np.asarray(result.audio_acapella, dtype=np.float32).reshape(-1)
                            if result.audio_acapella is not None
                            else None
                        )
                        self._sr_full = int(result.sample_rate or 44100)
                        self._sr_aca = int(result.sample_rate or 44100)
                        self._active_job_cancel = None
                        self._active_client_job_id = None

                    payload = self._build_offline_payload(
                        result,
                        from_history=False,
                        crepe_sens=self._crepe_sens,
                    )
                    reply_extra: dict[str, Any] = {"session": payload}
                    if client_job_id:
                        reply_extra["client_job_id"] = client_job_id
                    self._emit_reply(req_id, "offline_loaded", **reply_extra)
                    self.emit({"event": "history_updated", **self._history_snapshot()})
                except JobCancelled:
                    with self._job_lock:
                        still_owner = self._active_job_id == my_job_id
                        if still_owner:
                            self._active_job_cancel = None
                            self._active_client_job_id = None
                            self._active_job_id += 1
                    if still_owner:
                        reply_extra = {"job_id": my_job_id}
                        if client_job_id:
                            reply_extra["client_job_id"] = client_job_id
                        self._emit_reply(req_id, "job_cancelled", **reply_extra)
                except Exception as e:
                    with self._job_lock:
                        cancelled = my_cancel.is_set() or self._active_job_id != my_job_id
                        if not cancelled:
                            self._active_job_cancel = None
                            self._active_client_job_id = None
                    if not cancelled:
                        logger.exception("Offline job failed")
                        self._emit_error(req_id, "Song Studio", e)

            th = threading.Thread(target=runner, name="bridge-offline-job", daemon=True)
            self._job_thread = th
            th.start()

    def handle_command(self, msg: dict[str, Any]) -> None:
        cmd = str(msg.get("cmd") or "").strip()
        req_id = msg.get("id")

        if cmd == "init":
            ensure_dirs()
            ensure_runtime_path()
            resolve_ca_bundle()
            prefs = load_prefs()
            self._output_volume = max(0.0, min(1.0, float(prefs.get("output_volume", 80)) / 100.0))
            self._crepe_sens = float(prefs.get("crepe_sensitivity", 55))
            self._output_device = self._resolve_output_device(
                prefs.get("output_device_id"),
                str(prefs.get("output_device_name") or ""),
            )
            self.live_player.set_volume(self._output_volume)
            self.offline_player.set_volume(self._output_volume)

            def on_crepe(ok: bool, info: str) -> None:
                self.emit({"event": "crepe_ready", "ok": bool(ok), "detail": str(info)})

            crepe_preload_async(on_ready=on_crepe, warm_model=True)

            devs = self._device_lists(refresh=False)
            hist = self._history_snapshot()
            self._emit_reply(
                req_id,
                "ready",
                app_version=__version__,
                prefs=prefs,
                **devs,
                **hist,
                crepe_available=crepe_available(),
                demucs_available=demucs_available(),
                backend=self.engine.backend_summary(),
            )
            return

        if cmd == "list_devices":
            devs = self._device_lists(refresh=bool(msg.get("refresh", True)))
            self._emit_reply(req_id, "devices", **devs)
            return

        if cmd == "save_prefs":
            patch = msg.get("patch") or {}
            prefs = load_prefs()
            if isinstance(patch, dict):
                prefs.update(patch)
                save_prefs(prefs)
            self._emit_reply(req_id, "prefs_saved", prefs=prefs)
            return

        if cmd == "set_volume":
            vol = max(0.0, min(1.0, float(msg.get("volume", 0.8))))
            self._output_volume = vol
            self.live_player.set_volume(vol)
            self.offline_player.set_volume(vol)
            prefs = load_prefs()
            prefs["output_volume"] = int(round(vol * 100))
            save_prefs(prefs)
            return

        if cmd == "set_output_device":
            out_key = msg.get("device_id")
            out_name = str(msg.get("device_name") or "")
            self._output_device = self._resolve_output_device(out_key, out_name)
            prefs = load_prefs()
            prefs["output_device_id"] = None if out_key in (None, "", "default") else out_key
            prefs["output_device_name"] = out_name
            save_prefs(prefs)
            self._emit_reply(req_id, "output_device_set", device_name=out_name)
            return

        if cmd == "live_start":
            self.offline_player.stop()
            self.live_player.stop()
            dev_id = self._resolve_input_device(msg.get("device_id"), str(msg.get("device_name") or ""))
            dev_name = str(msg.get("device_name") or "")
            self.engine.set_acapella_mode(bool(msg.get("acapella_mode", True)))
            sens_pct = float(msg.get("sensitivity", 20))
            self.engine.sensitivity = max(0.002, min(0.25, sens_pct / 1000.0))
            self.engine.highpass_hz = max(0.0, min(300.0, float(msg.get("highpass_hz", 90))))
            pcm_socket = str(msg.get("pcm_socket") or "").strip()
            try:
                if pcm_socket:
                    self.engine.start_external_pcm(
                        socket_path=pcm_socket,
                        sample_rate=int(msg.get("pcm_sample_rate") or 48000),
                        channels=int(msg.get("pcm_channels") or 1),
                        device=dev_id,
                        device_name=dev_name,
                    )
                else:
                    self.engine.start(device=dev_id, device_name=dev_name)
                prefs = load_prefs()
                prefs["device_id"] = "__system__" if dev_id == SYSTEM_AUDIO_ID else dev_id
                prefs["device_name"] = self.engine.device_name or dev_name
                save_prefs(prefs)
                self._emit_reply(
                    req_id,
                    "live_state",
                    running=True,
                    device_name=self.engine.device_name,
                    bt_warning=self.engine.is_using_bluetooth_input(),
                    backend=self.engine.backend_summary(),
                    demucs_status=self.engine.demucs_status,
                )
            except Exception as e:
                self._emit_reply(req_id, "live_state", running=False)
                self._emit_error(req_id, "Live Monitor", e)
            return

        if cmd == "live_stop":
            self.engine.stop(release_models=False)
            self._emit_reply(
                req_id,
                "live_state",
                running=False,
                audio_range=[round(float(x), 3) for x in self.engine.audio_time_range()],
            )
            return

        if cmd == "live_config":
            if "acapella_mode" in msg:
                self.engine.set_acapella_mode(bool(msg["acapella_mode"]))
            if "sensitivity" in msg:
                self.engine.sensitivity = max(0.002, min(0.25, float(msg["sensitivity"]) / 1000.0))
            if "highpass_hz" in msg:
                self.engine.highpass_hz = max(0.0, min(300.0, float(msg["highpass_hz"])))
            return

        if cmd == "live_clear":
            self.live_player.stop()
            self.engine.recorder.reset()
            self._emit_reply(req_id, "live_cleared")
            return

        if cmd == "live_play":
            if self.engine.running:
                self.engine.stop(release_models=False)
                self._emit_reply(req_id, "live_state", running=False)
            self.offline_player.stop()
            t_s = float(msg.get("t", 0.0))
            if "volume" in msg:
                self._output_volume = max(0.0, min(1.0, float(msg["volume"])))
                self.live_player.set_volume(self._output_volume)
            if "output_device_id" in msg or "output_device_name" in msg:
                self._output_device = self._resolve_output_device(
                    msg.get("output_device_id"),
                    str(msg.get("output_device_name") or ""),
                )
            try:
                self.live_player.start(t_seconds=t_s, output_device=self._output_device)
                self._emit_reply(
                    req_id,
                    "live_playhead",
                    t=round(float(self.live_player.position_time()), 3),
                    playing=bool(self.live_player.playing),
                )
            except Exception as e:
                self._emit_error(req_id, "Live Playback", e)
            return

        if cmd == "live_pause":
            self.live_player.stop()
            self._emit_reply(
                req_id,
                "live_playhead",
                t=round(float(self.live_player.position_time()), 3),
                playing=False,
            )
            return

        if cmd == "live_seek":
            t_s = float(msg.get("t", 0.0))
            self.live_player.seek(t_s)
            self._emit_reply(
                req_id,
                "live_playhead",
                t=round(t_s, 3),
                playing=bool(self.live_player.playing),
            )
            return

        if cmd == "offline_run_url":
            raw_url = str(msg.get("url") or "").strip()
            try:
                url = validate_remote_url(raw_url)
            except ValueError as e:
                self._emit_error(req_id, "Song Studio", e)
                return
            try:
                start_s = parse_timestamp(str(msg.get("start_text") or ""))
                end_s = parse_timestamp(str(msg.get("end_text") or ""))
            except ValueError as e:
                self._emit_error(req_id, "Invalid Clip Range", e)
                return
            sens_pct = float(msg.get("sensitivity", self._crepe_sens))
            self._crepe_sens = sens_pct
            skip_sep = bool(msg.get("skip_separate", False))
            force_dl = bool(msg.get("force_redownload", False))
            client_job_id = str(msg.get("client_job_id") or "") or None
            self.offline_player.stop()
            self.live_player.stop()

            def task(progress_cb, cancel_ev: JobCancelEvent) -> OfflineJobResult:
                return run_offline_job(
                    url,
                    progress=progress_cb,
                    skip_separate=skip_sep,
                    start_s=start_s,
                    end_s=end_s,
                    cancel=cancel_ev,
                    force_redownload=force_dl,
                    sensitivity=max(0.0, min(1.0, sens_pct / 100.0)),
                )

            self._run_offline_worker(req_id, task, client_job_id=client_job_id)
            return

        if cmd == "offline_run_file":
            file_path = str(msg.get("path") or "").strip()
            if not file_path or not Path(file_path).is_file():
                self._emit_error(req_id, "Open Audio File", FileNotFoundError(f"Audio file not found: {file_path}"))
                return
            try:
                start_s = parse_timestamp(str(msg.get("start_text") or ""))
                end_s = parse_timestamp(str(msg.get("end_text") or ""))
            except ValueError as e:
                self._emit_error(req_id, "Invalid Clip Range", e)
                return
            sens_pct = float(msg.get("sensitivity", self._crepe_sens))
            self._crepe_sens = sens_pct
            skip_sep = bool(msg.get("skip_separate", False))
            client_job_id = str(msg.get("client_job_id") or "") or None
            self.offline_player.stop()
            self.live_player.stop()

            def task(progress_cb, cancel_ev: JobCancelEvent) -> OfflineJobResult:
                return run_local_file_job(
                    file_path,
                    progress=progress_cb,
                    skip_separate=skip_sep,
                    start_s=start_s,
                    end_s=end_s,
                    cancel=cancel_ev,
                    sensitivity=max(0.0, min(1.0, sens_pct / 100.0)),
                )

            self._run_offline_worker(req_id, task, client_job_id=client_job_id)
            return

        if cmd == "offline_retrack":
            job = self._job
            if job is None:
                return
            sens_pct = float(msg.get("sensitivity", self._crepe_sens))
            self._crepe_sens = sens_pct
            client_job_id = str(msg.get("client_job_id") or "") or None
            self.offline_player.stop()

            def task(progress_cb, cancel_ev: JobCancelEvent) -> OfflineJobResult:
                return retrack_existing_job(
                    job,
                    progress=progress_cb,
                    cancel=cancel_ev,
                    sensitivity=max(0.0, min(1.0, sens_pct / 100.0)),
                )

            self._run_offline_worker(req_id, task, client_job_id=client_job_id)
            return

        if cmd == "offline_cancel":
            with self._job_lock:
                old_id = self._active_job_id
                old_cid = self._active_client_job_id
                old_cancel = self._active_job_cancel
                self._active_job_id += 1
                self._active_job_cancel = None
                self._active_client_job_id = None
            if old_cancel is not None:
                old_cancel.set()
            cancel_extra: dict[str, Any] = {"job_id": old_id}
            if old_cid:
                cancel_extra["client_job_id"] = old_cid
            self._emit_reply(req_id, "job_cancelled", **cancel_extra)
            return

        if cmd == "offline_set_source":
            job = self._job
            if job is None:
                return
            self.offline_player.stop()
            want_aca = bool(msg.get("use_acapella", True))
            self._use_acapella = want_aca

            # Lazy on-demand full-mix pitch tracking when toggled to Full Mix on acapella-only sessions
            if (
                not want_aca
                and (job.full_midi is None or len(job.full_midi) == 0)
                and self._audio_full is not None
                and len(self._audio_full) >= 512
            ):
                sens_pct = self._crepe_sens
                audio_full = self._audio_full
                sr_full = self._sr_full
                client_job_id = str(msg.get("client_job_id") or "") or None

                def task(progress_cb, cancel_ev: JobCancelEvent) -> OfflineJobResult:
                    ft, fm, fraw = crepe_track_audio_with_raw(
                        audio_full,
                        sr_full,
                        progress=progress_cb,
                        stage="track_full",
                        percent_start=5.0,
                        percent_end=95.0,
                        hop_s=0.02,
                        label="full mix",
                        cancel=cancel_ev,
                        sensitive=True,
                        sensitivity=max(0.0, min(1.0, sens_pct / 100.0)),
                    )
                    job.full_t = ft
                    job.full_midi = fm
                    job.full_raw = fraw
                    job.audio_full = audio_full
                    job.audio_acapella = self._audio_aca
                    _write_pitch_sidecar(
                        full_path=Path(job.full_mix_path),
                        acapella_path=Path(job.acapella_path) if job.acapella_path else None,
                        title=job.title,
                        url=job.source_url,
                        meta=job.meta or {},
                        sr=int(job.sample_rate or sr_full),
                        duration=float((job.meta or {}).get("duration") or (len(audio_full) / float(max(1, sr_full)))),
                        sensitivity=max(0.0, min(1.0, sens_pct / 100.0)),
                        full_t=ft,
                        full_midi=fm,
                        aca_t=job.acapella_t,
                        aca_midi=job.acapella_midi,
                        full_raw=fraw,
                        aca_raw=job.acapella_raw,
                    )
                    return job

                self._run_offline_worker(req_id, task, client_job_id=client_job_id)
                return

            ts, ms, duration = self._compute_active_curve(job, crepe_sens=self._crepe_sens)
            voiced_pts = sum(1 for v in ms if v is not None)
            has_aca = (
                self._audio_aca is not None
                and job.acapella_t is not None
                and job.acapella_midi is not None
                and len(job.acapella_t) > 0
            )
            self._emit_reply(
                req_id,
                "offline_curve",
                use_acapella=bool(self._use_acapella and has_aca),
                duration=round(float(duration), 3),
                t=ts,
                midi=ms,
                voiced_count=voiced_pts,
            )
            return

        if cmd == "offline_play":
            job = self._job
            if job is None:
                return
            if self.engine.running:
                self.engine.stop(release_models=False)
                self._emit_reply(req_id, "live_state", running=False)
            self.live_player.stop()

            use_aca = (
                self._use_acapella
                and self._audio_aca is not None
                and len(self._audio_aca) > 0
            )
            audio = self._audio_aca if use_aca else self._audio_full
            sr = self._sr_aca if use_aca else self._sr_full
            if audio is None or len(audio) == 0:
                return
            t_s = max(0.0, float(msg.get("t", 0.0)))
            if "volume" in msg:
                self._output_volume = max(0.0, min(1.0, float(msg["volume"])))
                self.offline_player.set_volume(self._output_volume)
            if "output_device_id" in msg or "output_device_name" in msg:
                self._output_device = self._resolve_output_device(
                    msg.get("output_device_id"),
                    str(msg.get("output_device_name") or ""),
                )
            try:
                self.offline_player.start(
                    audio,
                    sr,
                    t_s,
                    output_device=self._output_device,
                )
                self._emit_reply(
                    req_id,
                    "offline_playhead",
                    t=round(float(self.offline_player.position_time()), 3),
                    playing=bool(self.offline_player.playing),
                )
            except Exception as e:
                self._emit_error(req_id, "Playback Error", e)
            return

        if cmd == "offline_pause":
            self.offline_player.stop()
            self._emit_reply(
                req_id,
                "offline_playhead",
                t=round(float(self.offline_player.position_time()), 3),
                playing=False,
            )
            return

        if cmd == "offline_seek":
            t_s = float(msg.get("t", 0.0))
            self.offline_player.seek(t_s)
            self._emit_reply(
                req_id,
                "offline_playhead",
                t=round(t_s, 3),
                playing=bool(self.offline_player.playing),
            )
            return

        if cmd == "offline_new_session":
            self.offline_player.stop()
            self._job = None
            self._audio_full = None
            self._audio_aca = None
            self._emit_reply(req_id, "offline_cleared")
            return

        if cmd == "history_list":
            self._emit_reply(req_id, "history_updated", **self._history_snapshot())
            return

        if cmd == "history_open":
            entry_id = str(msg.get("entry_id") or "")
            entries = load_history()
            match = next((e for e in entries if e.entry_id == entry_id), None)
            if match is None:
                self._emit_error(req_id, "Saved Library", KeyError(f"Library item not found: {entry_id}"))
                return
            self.offline_player.stop()
            try:
                res = load_entry_as_result(match)
                self._job = res
                self._audio_full = None
                self._audio_aca = None
                payload = self._build_offline_payload(
                    res,
                    from_history=True,
                    crepe_sens=self._crepe_sens,
                )
                self._emit_reply(req_id, "offline_loaded", session=payload)
            except Exception as e:
                self._emit_error(req_id, "Saved Library", e)
            return

        if cmd == "history_remove":
            entry_id = str(msg.get("entry_id") or "")
            delete_files = bool(msg.get("delete_files", True))
            remove_history_entry(entry_id, delete_files=delete_files)
            self._emit_reply(req_id, "history_updated", **self._history_snapshot())
            return

        if cmd == "history_import_v1":
            stats = import_v1_history()
            self._emit_reply(req_id, "v1_imported", stats=stats, **self._history_snapshot())
            return

        if cmd == "history_clear":
            self.offline_player.stop()
            self._job = None
            self._audio_full = None
            self._audio_aca = None
            removed = clear_storage(keep_history_file=False)
            self._emit_reply(
                req_id,
                "history_updated",
                cleared_bytes=int(removed),
                **self._history_snapshot(),
            )
            self.emit({"event": "offline_cleared"})
            return

        if cmd == "health_check":
            probe_heavy = bool(msg.get("probe_heavy", False))

            def run_health() -> None:
                try:
                    items = [dataclasses.asdict(x) for x in collect_system_health(probe_heavy=probe_heavy)]
                    self._emit_reply(req_id, "health_result", items=items)
                except Exception as e:
                    self._emit_error(req_id, "System Health", e)

            threading.Thread(target=run_health, name="bridge-health", daemon=True).start()
            return

        if cmd == "update_check":
            auto_install = bool(msg.get("auto_install", False))
            force = bool(msg.get("force", True))

            def run_upd() -> None:
                try:
                    st = check_and_maybe_update(auto_install=auto_install, force=force)
                    self._emit_reply(req_id, "update_result", status=dataclasses.asdict(st))
                except Exception as e:
                    self._emit_error(req_id, "Updater", e)

            threading.Thread(target=run_upd, name="bridge-updater", daemon=True).start()
            return

        if cmd == "update_upgrade":
            def run_upg() -> None:
                try:
                    ok, detail = upgrade_ytdlp_packages()
                    st = check_and_maybe_update(auto_install=False, force=True)
                    self._emit_reply(
                        req_id,
                        "update_upgraded",
                        ok=bool(ok),
                        detail=detail,
                        status=dataclasses.asdict(st),
                    )
                except Exception as e:
                    self._emit_error(req_id, "Updater", e)

            threading.Thread(target=run_upg, name="bridge-upgrade", daemon=True).start()
            return

        if cmd == "app_update_check":
            force = bool(msg.get("force", True))
            allow_prompt = bool(msg.get("allow_prompt", True))

            def run_app_upd() -> None:
                try:
                    st = check_for_app_update(force=force, allow_prompt=allow_prompt)
                    with self._app_update_lock:
                        self._latest_app_update = st
                    self._emit_reply(req_id, "app_update_status", status=dataclasses.asdict(st))
                except Exception as e:
                    self._emit_error(req_id, "App Updater", e)

            threading.Thread(target=run_app_upd, name="bridge-app-upd-check", daemon=True).start()
            return

        if cmd == "app_update_install":
            def run_app_install() -> None:
                try:
                    with self._app_update_lock:
                        cur = self._latest_app_update
                    if cur is None or cur.state != "update_available":
                        cur = check_for_app_update(force=True, allow_prompt=False)
                        with self._app_update_lock:
                            self._latest_app_update = cur
                    if cur.state != "update_available":
                        self._emit_reply(req_id, "app_update_status", status=dataclasses.asdict(cur))
                        return
                    if not cur.can_auto_install:
                        cur_copy = AppUpdateStatus(**dataclasses.asdict(cur))
                        cur_copy.state = "error"
                        cur_copy.error = cur_copy.details or "Automatic update is not supported for this run mode."
                        self._emit_reply(req_id, "app_update_status", status=dataclasses.asdict(cur_copy))
                        return

                    self._app_update_cancel.clear()

                    def on_prog(prog_st: AppUpdateStatus) -> None:
                        with self._app_update_lock:
                            self._latest_app_update = prog_st
                        self.emit({"event": "app_update_status", "status": dataclasses.asdict(prog_st)})

                    final_st = install_app_update(
                        cur,
                        progress_cb=on_prog,
                        cancel_event=self._app_update_cancel,
                    )
                    with self._app_update_lock:
                        self._latest_app_update = final_st
                    if final_st.state == "restarting":
                        self.emit(
                            {
                                "event": "app_update_ready_to_restart",
                                "version": final_st.latest_version,
                                "status": dataclasses.asdict(final_st),
                            }
                        )
                except Exception as e:
                    self._emit_error(req_id, "App Updater", e)
                finally:
                    with self._app_update_lock:
                        if self._app_update_thread is threading.current_thread():
                            self._app_update_thread = None

            th = threading.Thread(target=run_app_install, name="bridge-app-upd-install", daemon=True)
            with self._app_update_lock:
                if self._app_update_thread is None or not self._app_update_thread.is_alive():
                    self._app_update_thread = th
                    th.start()
            return

        if cmd == "app_update_cancel":
            self._app_update_cancel.set()
            return

        if cmd == "app_update_skip":
            ver = str(msg.get("version") or "").strip()
            if ver:
                skip_app_update_version(ver)
            with self._app_update_lock:
                cur = self._latest_app_update
                if cur is not None:
                    cur.should_prompt = False
                    st_dict = dataclasses.asdict(cur)
                else:
                    st_dict = None
            if st_dict is not None:
                self._emit_reply(req_id, "app_update_status", status=st_dict)
            return

        if cmd == "app_update_open_release":
            try:
                ok = open_release_page(str(msg.get("url") or "").strip() or None)
                self._emit_reply(req_id, "app_update_release_opened", ok=bool(ok))
            except Exception as e:
                self._emit_error(req_id, "App Updater", e)
            return

        if cmd == "shutdown":
            self.shutdown()
            self._emit_reply(req_id, "bye")
            return

        self._emit_reply(req_id, "unknown_command", cmd=cmd)

    def shutdown(self) -> None:
        with self._job_lock:
            self._active_job_id += 1
            active_cancel = self._active_job_cancel
            self._active_job_cancel = None
            self._active_client_job_id = None
        if active_cancel is not None:
            active_cancel.set()
        self._app_update_cancel.set()
        self._stop_event.set()
        try:
            self.offline_player.stop()
        except Exception:
            pass
        try:
            self.live_player.stop()
        except Exception:
            pass
        try:
            self.engine.stop(release_models=True)
        except Exception:
            pass
        try:
            release_crepe_resources()
            release_demucs_cache()
        except Exception:
            pass


def main() -> int:
    # Preserve raw stdout for strict NDJSON framing; route Python's sys.stdout -> stderr
    # so any accidental print() inside third-party libs (torch/yt-dlp/demucs) never corrupts frames.
    proto_fd = os.dup(1)
    os.dup2(2, 1)
    proto_out = os.fdopen(proto_fd, "w", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr

    setup_logging()
    server = BridgeServer(proto_out)

    try:
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except Exception as e:
                server.emit({"event": "protocol_error", "error": str(e)})
                continue
            if not isinstance(msg, dict):
                continue
            cmd = str(msg.get("cmd") or "").strip()
            try:
                server.handle_command(msg)
            except Exception as e:
                logger.exception("Command %s raised unhandled error", cmd)
                server._emit_error(msg.get("id"), cmd or "Bridge", e)
            if cmd == "shutdown":
                break
    except KeyboardInterrupt:
        server.shutdown()
    finally:
        server.shutdown()
        try:
            proto_out.close()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
