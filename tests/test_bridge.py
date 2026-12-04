"""Unit and stdio IPC integration tests for anm2.bridge.server."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

import numpy as np

from anm2.bridge.server import (
    _clean_float,
    _gate_midi_by_audio_energy,
    _serialize_curve,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class BridgeHelpersTests(unittest.TestCase):
    def test_clean_float_sanitizes_non_finite(self) -> None:
        self.assertIsNone(_clean_float(float("nan")))
        self.assertIsNone(_clean_float(float("inf")))
        self.assertIsNone(_clean_float(None))
        self.assertEqual(_clean_float(269.436, 2), 269.44)

    def test_serialize_curve_converts_nan_and_sorts(self) -> None:
        t = np.array([0.4, 0.1, 0.2], dtype=np.float64)
        midi = np.array([69.0, float("nan"), 60.5], dtype=np.float64)
        ts, ms = _serialize_curve(t, midi)
        self.assertEqual(ts, [0.1, 0.2, 0.4])
        self.assertEqual(ms, [None, 60.5, 69.0])

    def test_gate_midi_by_audio_energy_zeros_quiet_regions(self) -> None:
        sr = 8000
        # 0.5s loud tone, 0.5s silence
        loud = 0.5 * np.sin(2 * np.pi * 440.0 * np.arange(sr // 2) / sr)
        quiet = np.zeros(sr // 2, dtype=np.float32)
        audio = np.concatenate([loud.astype(np.float32), quiet])
        t = np.array([0.25, 0.75], dtype=np.float64)
        midi = np.array([69.0, 69.0], dtype=np.float64)
        gated = _gate_midi_by_audio_energy(t, midi, audio, sr, rel_floor=0.1)
        self.assertTrue(np.isfinite(gated[0]))
        self.assertFalse(np.isfinite(gated[1]))


class BridgeSubprocessTests(unittest.TestCase):
    def _spawn(self) -> subprocess.Popen[str]:
        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONUNBUFFERED"] = "1"
        return subprocess.Popen(
            [sys.executable, "-u", "-m", "anm2.bridge.server"],
            cwd=str(PROJECT_ROOT),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )

    def _read_until_id(
        self,
        proc: subprocess.Popen[str],
        req_id: str,
        *,
        expected_event: str | None = None,
    ) -> dict:
        assert proc.stdout is not None
        for _ in range(80):
            line = proc.stdout.readline()
            if not line:
                stderr = proc.stderr.read() if proc.stderr else ""
                self.fail(f"Bridge exited early waiting for {req_id}: {stderr}")
            msg = json.loads(line)
            if msg.get("id") == req_id:
                if expected_event is not None:
                    self.assertEqual(msg.get("event"), expected_event)
                return msg
        self.fail(f"Timed out waiting for reply id={req_id}")

    def test_no_pyqt_import_and_ndjson_roundtrip(self) -> None:
        proc = self._spawn()
        try:
            assert proc.stdin is not None
            for c in [
                {"id": "1", "cmd": "init"},
                {"id": "2", "cmd": "list_devices", "refresh": False},
                {"id": "3", "cmd": "history_list"},
                {"id": "4", "cmd": "health_check", "probe_heavy": False},
            ]:
                proc.stdin.write(json.dumps(c) + "\n")
            proc.stdin.flush()

            ready = self._read_until_id(proc, "1", expected_event="ready")
            self.assertIn("inputs", ready)
            self.assertIn("outputs", ready)
            self.assertIn("prefs", ready)

            devs = self._read_until_id(proc, "2", expected_event="devices")
            self.assertIsInstance(devs["outputs"], list)

            hist = self._read_until_id(proc, "3", expected_event="history_updated")
            self.assertIsInstance(hist["history"], list)

            health = self._read_until_id(proc, "4", expected_event="health_result")
            self.assertGreaterEqual(len(health["items"]), 1)

            proc.stdin.write(json.dumps({"id": "5", "cmd": "shutdown"}) + "\n")
            proc.stdin.flush()

            bye = self._read_until_id(proc, "5", expected_event="bye")
            self.assertEqual(bye["event"], "bye")

            rc = proc.wait(timeout=10)
            self.assertEqual(rc, 0)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
            for s in (proc.stdin, proc.stdout, proc.stderr):
                if s is not None:
                    try:
                        s.close()
                    except Exception:
                        pass


if __name__ == "__main__":
    unittest.main()
