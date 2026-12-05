"""End-to-end Live Monitor engine & bridge tests (external PCM Unix socket + telemetry)."""

from __future__ import annotations

import json
import os
import socket
import threading
import time
import unittest

import numpy as np

from anm2.bridge.server import BridgeServer
from anm2.core.engine import AudioEngine


def _serve_pcm_stream(
    sock_path: str,
    *,
    sample_rate: int = 48000,
    channels: int = 2,
    freq_hz: float | None = 440.0,
    amplitude: float = 0.25,
) -> tuple[threading.Event, threading.Thread]:
    """Listen on an AF_UNIX socket and stream synthetic float32le PCM chunks until stopped."""
    try:
        os.unlink(sock_path)
    except FileNotFoundError:
        pass

    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(sock_path)
    srv.listen(1)
    srv.settimeout(0.25)
    stop_ev = threading.Event()

    def _worker() -> None:
        conn: socket.socket | None = None
        try:
            while not stop_ev.is_set():
                try:
                    conn, _ = srv.accept()
                    break
                except socket.timeout:
                    continue
            if conn is None or stop_ev.is_set():
                return
            conn.settimeout(0.5)
            phase = 0
            frames = 1024
            while not stop_ev.is_set():
                if freq_hz and amplitude > 0.0:
                    idx = np.arange(phase, phase + frames, dtype=np.float64)
                    wave = (amplitude * np.sin(2.0 * np.pi * freq_hz * idx / sample_rate)).astype(
                        np.float32
                    )
                    phase += frames
                else:
                    wave = np.zeros(frames, dtype=np.float32)

                if channels == 2:
                    payload = np.column_stack((wave, wave)).astype("<f4", copy=False).tobytes()
                else:
                    payload = wave.astype("<f4", copy=False).tobytes()
                conn.sendall(payload)
                stop_ev.wait(frames / float(sample_rate))
        except OSError:
            pass
        finally:
            if conn is not None:
                try:
                    conn.close()
                except OSError:
                    pass
            try:
                srv.close()
            except OSError:
                pass
            try:
                os.unlink(sock_path)
            except OSError:
                pass

    th = threading.Thread(target=_worker, daemon=True, name="test-pcm-producer")
    th.start()
    return stop_ev, th


@unittest.skipUnless(hasattr(socket, "AF_UNIX"), "AF_UNIX sockets required")
class LiveMonitorTests(unittest.TestCase):
    def _wait_state(
        self,
        eng: AudioEngine,
        predicate,
        *,
        timeout_s: float = 4.0,
    ) -> dict:
        deadline = time.monotonic() + timeout_s
        last = eng.get_state()
        while time.monotonic() < deadline:
            last = eng.get_state()
            if predicate(last):
                return last
            time.sleep(0.03)
        return last

    def test_external_pcm_stereo_tracks_a4_in_acapella_and_full_mix(self) -> None:
        sock_path = f"/tmp/anm2_test_tone_{os.getpid()}.sock"
        stop_ev, th = _serve_pcm_stream(
            sock_path, sample_rate=48000, channels=2, freq_hz=440.0, amplitude=0.25
        )
        eng = AudioEngine()
        eng.sensitivity = 0.01
        eng.highpass_hz = 60.0
        try:
            eng.start_external_pcm(
                socket_path=sock_path,
                sample_rate=48000,
                channels=2,
                device="system_audio",
                device_name="System Audio (test)",
            )
            st_aca = self._wait_state(
                eng,
                lambda s: s.get("signal_detected")
                and s.get("frequency") is not None
                and 425.0 <= float(s["frequency"]) <= 455.0,
                timeout_s=5.0,
            )
            self.assertGreater(st_aca["frames_received"], 0)
            self.assertTrue(st_aca["signal_detected"])
            self.assertEqual(st_aca["demucs_status"], "off")
            self.assertIsNotNone(st_aca["frequency"])
            self.assertAlmostEqual(float(st_aca["frequency"]), 440.0, delta=15.0)
            self.assertEqual(st_aca["note"]["note"], "A4")

            # Switch to Full Mix while running -> analysis thread must run prepare_full_mix_chunk cleanly
            eng.set_acapella_mode(False)
            st_mix = self._wait_state(
                eng,
                lambda s: s.get("demucs_status") == "live"
                and s.get("frequency") is not None
                and 425.0 <= float(s["frequency"]) <= 455.0,
                timeout_s=3.0,
            )
            self.assertEqual(st_mix["demucs_status"], "live")
            self.assertIsNotNone(st_mix["frequency"])
            self.assertAlmostEqual(float(st_mix["frequency"]), 440.0, delta=15.0)
        finally:
            eng.stop(release_models=False)
            stop_ev.set()
            th.join(timeout=2.0)

    def test_external_pcm_silence_reports_frames_without_signal(self) -> None:
        sock_path = f"/tmp/anm2_test_zero_{os.getpid()}.sock"
        stop_ev, th = _serve_pcm_stream(
            sock_path, sample_rate=48000, channels=1, freq_hz=None, amplitude=0.0
        )
        eng = AudioEngine()
        eng.sensitivity = 0.01
        try:
            eng.start_external_pcm(
                socket_path=sock_path,
                sample_rate=48000,
                channels=1,
                device="0",
                device_name="Mock Mic",
            )
            st = self._wait_state(
                eng,
                lambda s: int(s.get("frames_received") or 0) >= 4096,
                timeout_s=3.0,
            )
            self.assertGreaterEqual(st["frames_received"], 4096)
            self.assertFalse(st["signal_detected"])
            self.assertIsNone(st["frequency"])
        finally:
            eng.stop(release_models=False)
            stop_ev.set()
            th.join(timeout=2.0)

    def test_bridge_live_start_pcm_emits_live_ticks(self) -> None:
        sock_path = f"/tmp/anm2_test_bridge_{os.getpid()}.sock"
        stop_ev, th = _serve_pcm_stream(
            sock_path, sample_rate=48000, channels=1, freq_hz=440.0, amplitude=0.25
        )
        events: list[dict] = []
        ev_lock = threading.Lock()

        class _Sink:
            def write(self, data: str) -> None:
                for line in data.splitlines():
                    if line.strip():
                        with ev_lock:
                            events.append(json.loads(line))

            def flush(self) -> None:
                pass

        srv = BridgeServer(_Sink())
        try:
            srv.handle_command(
                {
                    "id": "10",
                    "cmd": "live_start",
                    "device_id": "__system__",
                    "device_name": "System Audio",
                    "acapella_mode": True,
                    "sensitivity": 10,
                    "highpass_hz": 60,
                    "pcm_socket": sock_path,
                    "pcm_sample_rate": 48000,
                    "pcm_channels": 1,
                }
            )
            deadline = time.monotonic() + 5.0
            a4_tick = None
            while time.monotonic() < deadline:
                with ev_lock:
                    a4_tick = next(
                        (
                            e
                            for e in events
                            if e.get("event") == "live_tick"
                            and e.get("signal_detected")
                            and e.get("note") == "A4"
                        ),
                        None,
                    )
                if a4_tick is not None:
                    break
                time.sleep(0.05)

            srv.handle_command({"id": "11", "cmd": "live_stop"})
            self.assertIsNotNone(a4_tick, f"Expected A4 live_tick, got {events[-5:]}")
            assert a4_tick is not None
            self.assertGreater(a4_tick["frames_received"], 0)
            self.assertTrue(a4_tick["signal_detected"])
        finally:
            srv.shutdown()
            stop_ev.set()
            th.join(timeout=2.0)


if __name__ == "__main__":
    unittest.main()
