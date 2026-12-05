"""Regression tests for octave consistency, gap-free contours, and Song Studio speed."""

from __future__ import annotations

import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from anm2.core.crepe import CrepePitchTracker
from anm2.core.notes import OctaveStabilizer, frequency_to_midi
from anm2.core.pipeline import crepe_track_audio_with_raw, retrack_existing_job, run_local_file_job, save_wav
from anm2.core.pitch_post import finalize_pitch_curve


def _harmonic_heavy_a4(sr: int, dur_s: float) -> np.ndarray:
    """A4 (440 Hz) where the 2nd harmonic (880 Hz) is 3x stronger than fundamental."""
    t = np.arange(int(sr * dur_s), dtype=np.float32) / float(sr)
    sig = (
        0.14 * np.sin(2.0 * np.pi * 440.0 * t)
        + 0.45 * np.sin(2.0 * np.pi * 880.0 * t)
        + 0.22 * np.sin(2.0 * np.pi * 1320.0 * t)
        + 0.14 * np.sin(2.0 * np.pi * 1760.0 * t)
        + 0.08 * np.sin(2.0 * np.pi * 2200.0 * t)
    )
    return (0.6 * sig).astype(np.float32)


def _true_a5(sr: int, dur_s: float) -> np.ndarray:
    """Genuine A5 (880 Hz) with zero odd subharmonics (440, 1320 Hz absent)."""
    t = np.arange(int(sr * dur_s), dtype=np.float32) / float(sr)
    sig = (
        0.45 * np.sin(2.0 * np.pi * 880.0 * t)
        + 0.22 * np.sin(2.0 * np.pi * 1760.0 * t)
        + 0.10 * np.sin(2.0 * np.pi * 2640.0 * t)
    )
    return (0.6 * sig).astype(np.float32)


class PitchAccuracyAndSpeedTests(unittest.TestCase):
    def test_harmonic_heavy_a4_vs_true_a5_offline(self) -> None:
        sr = 44100
        a4_wave = _harmonic_heavy_a4(sr, 2.5)
        _t4, m4, _r4 = crepe_track_audio_with_raw(
            a4_wave, sr, hop_s=0.02, label="acapella", sensitivity=0.55
        )
        v4 = m4[np.isfinite(m4)]
        self.assertGreater(len(v4), 80)
        med4 = float(np.median(v4))
        self.assertAlmostEqual(med4, 69.0, delta=0.45, msg=f"Harmonic A4 mistook octave: {med4:.2f}")
        self.assertEqual(int(np.sum(v4 >= 79.0)), 0, f"Saw A5 outlier frames in A4 signal: {v4.max():.2f}")

        a5_wave = _true_a5(sr, 2.0)
        _t5, m5, _r5 = crepe_track_audio_with_raw(
            a5_wave, sr, hop_s=0.02, label="acapella", sensitivity=0.55
        )
        v5 = m5[np.isfinite(m5)]
        self.assertGreater(len(v5), 60)
        med5 = float(np.median(v5))
        self.assertAlmostEqual(med5, 81.0, delta=0.45, msg=f"True A5 squashed down: {med5:.2f}")

    def test_same_song_alternating_a4_timbres_stay_locked_on_a4(self) -> None:
        sr = 44100
        t_seg1 = np.arange(int(sr * 2.2), dtype=np.float32) / float(sr)
        p1 = (0.45 * np.sin(2.0 * np.pi * 440.0 * t_seg1) + 0.12 * np.sin(2.0 * np.pi * 880.0 * t_seg1)).astype(np.float32)
        gap = np.zeros(int(sr * 0.7), dtype=np.float32)
        p2 = _harmonic_heavy_a4(sr, 2.5)
        song = np.concatenate([np.zeros(int(sr * 0.25), dtype=np.float32), p1, gap, p2])

        times, midis, _raw = crepe_track_audio_with_raw(
            song, sr, hop_s=0.02, label="acapella", sensitivity=0.55
        )
        m_p1 = midis[(times >= 0.45) & (times <= 2.25)]
        m_gap = midis[(times >= 2.65) & (times <= 2.95)]
        m_p2 = midis[(times >= 3.35) & (times <= 5.45)]

        med1 = float(np.nanmedian(m_p1))
        med2 = float(np.nanmedian(m_p2))
        self.assertAlmostEqual(med1, 69.0, delta=0.4)
        self.assertAlmostEqual(med2, 69.0, delta=0.4)
        self.assertLess(abs(med1 - med2), 0.45)
        self.assertLess(int(np.isfinite(m_gap).sum()), 3, "True silence should stay unvoiced")

    def test_hysteresis_and_pitch_aware_gap_bridging(self) -> None:
        n = 140
        raw_hz = np.full(n, 261.6256, dtype=np.float64)  # C4 (60)
        raw_conf = np.full(n, 0.72, dtype=np.float64)
        raw_rms = np.full(n, 0.22, dtype=np.float64)

        # Short 80 ms dip (4 frames) inside sustained C4 -> must be smoothly bridged
        raw_conf[25:29] = 0.03
        raw_rms[25:29] = 0.05
        raw_hz[26:28] = 0.0

        # Real 400 ms silence (20 frames) followed by G4 (392.0 Hz) -> must NOT bridge
        raw_hz[60:80] = 0.0
        raw_conf[60:80] = 0.01
        raw_rms[60:80] = 0.0001
        raw_hz[80:] = 392.0

        # Also test a 1-frame isolated noise spike at frame 69 -> must be despiked
        raw_hz[69] = 523.25
        raw_conf[69] = 0.8
        raw_rms[69] = 0.2

        midis = finalize_pitch_curve(raw_hz, raw_conf, raw_rms, sensitivity=0.55, is_acapella=True, hop_s=0.02)
        self.assertTrue(np.all(np.isfinite(midis[2:55])), "Short 80ms dip should be gap-free")
        self.assertTrue(np.all(np.isnan(midis[62:78])), "Real 400ms silence + despike should remain unvoiced")
        self.assertAlmostEqual(float(np.nanmedian(midis[82:])), 67.0, delta=0.1)

    def test_live_crepe_disambiguation_and_octave_stabilizer(self) -> None:
        sr = 44100
        tr = CrepePitchTracker(model="tiny", fmin=50.0, fmax=2000.0, conf_threshold=0.15, device="cpu")
        a4_wave = _harmonic_heavy_a4(sr, 0.25)
        f0_4, conf4 = tr.estimate(a4_wave, sr)
        self.assertIsNotNone(f0_4)
        self.assertGreater(conf4, 0.2)
        self.assertAlmostEqual(frequency_to_midi(float(f0_4)), 69.0, delta=0.5)

        tr.reset_state()
        a5_wave = _true_a5(sr, 0.25)
        f0_5, conf5 = tr.estimate(a5_wave, sr)
        self.assertIsNotNone(f0_5)
        self.assertGreater(conf5, 0.2)
        self.assertAlmostEqual(frequency_to_midi(float(f0_5)), 81.0, delta=0.5)

        stab = OctaveStabilizer()
        for _ in range(4):
            self.assertAlmostEqual(float(stab.process(440.0) or 0.0), 440.0, delta=1.0)
        # 2-frame +1 octave glitch must stay at 440 Hz and NEVER produce midpoint ~638 Hz
        for _ in range(2):
            val = float(stab.process(880.0) or 0.0)
            self.assertAlmostEqual(val, 440.0, delta=5.0, msg=f"Octave glitch distorted note: {val}")
        # Legitimate leap to D5 (587.33 Hz) snaps cleanly within 2 frames
        stab.process(587.33)
        snapped = float(stab.process(587.33) or 0.0)
        self.assertAlmostEqual(snapped, 587.33, delta=2.0)

    def test_instant_retrack_and_local_studio_end_to_end(self) -> None:
        sr = 44100
        dur = 4.0
        t = np.arange(int(sr * dur), dtype=np.float32) / float(sr)
        # Vocal-like vibrato A4 with dominant 2nd harmonic centered in stereo mix + wide accompaniment
        vib = 0.012 * np.sin(2.0 * np.pi * 5.2 * t)
        ph = np.cumsum(2.0 * np.pi * 440.0 * (1.0 + vib) / float(sr))
        vocal = (
            0.14 * np.sin(ph)
            + 0.45 * np.sin(2.0 * ph)
            + 0.22 * np.sin(3.0 * ph)
            + 0.14 * np.sin(4.0 * ph)
        ).astype(np.float32) * 0.5
        pad_l = (0.15 * np.sin(2.0 * np.pi * 261.63 * t)).astype(np.float32)
        pad_r = (0.15 * np.sin(2.0 * np.pi * 329.63 * t)).astype(np.float32)
        stereo = np.stack([vocal + pad_l, vocal + pad_r], axis=1)

        with tempfile.TemporaryDirectory(prefix="anm_acc_") as tmpd:
            tmp = Path(tmpd)
            offline_dir = tmp / "offline"
            cache_dir = offline_dir / "cache"
            cache_dir.mkdir(parents=True, exist_ok=True)
            wav_path = tmp / "test_track.wav"
            import soundfile as sf
            sf.write(str(wav_path), stereo, sr)

            with (
                mock.patch("anm2.core.pipeline.ensure_data_dir", return_value=offline_dir),
                mock.patch("anm2.core.library.OFFLINE_DIR", offline_dir),
                mock.patch("anm2.core.library.CACHE_DIR", cache_dir),
            ):
                t0 = time.perf_counter()
                res = run_local_file_job(wav_path, skip_separate=False, sensitivity=0.55)
                t_full = time.perf_counter() - t0
                self.assertLess(t_full, 25.0, f"Offline Demucs+CREPE took too long: {t_full:.2f}s")
                self.assertIsNotNone(res.acapella_midi)
                voiced = res.acapella_midi[np.isfinite(res.acapella_midi)]
                self.assertGreater(len(voiced), 80)
                self.assertAlmostEqual(float(np.median(voiced)), 69.0, delta=0.5)
                self.assertIsNotNone(res.acapella_raw)
                self.assertEqual(len(res.full_midi), 0, "Single-pass acapella mode should defer full_mix CREPE")

                # Instant Re-Track MUST NOT re-run torchcrepe!
                t1 = time.perf_counter()
                with mock.patch("anm2.core.pipeline.crepe_track_audio_with_raw", side_effect=AssertionError("Re-Track called CREPE!")):
                    res2 = retrack_existing_job(res, sensitivity=0.80)
                t_rt = time.perf_counter() - t1
                self.assertLess(t_rt, 0.5, f"Instant Re-Track too slow: {t_rt:.3f}s")
                self.assertIsNotNone(res2.acapella_midi)
                self.assertGreaterEqual(int(np.isfinite(res2.acapella_midi).sum()), 80)

    def test_quiet_reverb_octave_and_multiframe_needle_spikes_removed(self) -> None:
        # 20 ms hop over 220 frames (4.4s)
        n = 220
        raw_hz = np.full(n, 440.0, dtype=np.float64)  # A4 (69)
        raw_conf = np.full(n, 0.85, dtype=np.float64)
        raw_rms = np.full(n, 0.20, dtype=np.float64)  # p90 ~= 0.20

        # (a) Quiet reverb-tail +12 st octave tower (13 frames at 8% p90 between A4 frames)
        raw_hz[20] = 880.0
        raw_rms[20] = 0.06  # brief attack
        raw_hz[21:33] = 880.0
        raw_rms[21:33] = 0.016  # 8% of p90

        # (b) 3-frame (60 ms) +19 st 3rd-harmonic needle spike (E6 = 1318.5 Hz) inside A4
        raw_hz[55:58] = 1318.5
        raw_rms[55:58] = 0.02

        # (c) 3-frame quiet phrase-end +24 st whip before real silence
        raw_hz[90:93] = 1760.0
        raw_rms[90:93] = 0.02
        raw_hz[93:120] = 0.0
        raw_conf[93:120] = 0.0
        raw_rms[93:120] = 0.0001

        # (d) Genuine loud sustained A5 plateau (880 Hz at 80% p90 for 1.4s = 70 frames)
        raw_hz[130:200] = 880.0
        raw_conf[130:200] = 0.90
        raw_rms[130:200] = 0.16

        # (e) Short 80 ms same-note dip inside genuine A5 must still bridge smoothly
        raw_conf[160:164] = 0.02
        raw_rms[160:164] = 0.04
        raw_hz[161:163] = 0.0

        midis = finalize_pitch_curve(raw_hz, raw_conf, raw_rms, sensitivity=0.55, is_acapella=True, hop_s=0.02)

        # (a) No +1 octave tower in 20..33
        self.assertFalse(np.any(np.nan_to_num(midis[20:33], nan=0.0) > 76.0), "Quiet reverb octave tower survived")
        # (b) 3-frame E6 needle removed cleanly without >75 outlier
        self.assertFalse(np.any(np.nan_to_num(midis[52:62], nan=0.0) > 75.0), "3-frame E6 needle survived")
        self.assertAlmostEqual(float(np.nanmedian(midis[52:62])), 69.0, delta=0.5)
        # (c) Quiet +24 st phrase-end whip removed cleanly
        self.assertTrue(np.all(np.isnan(midis[90:120])), "Phrase-end whip or silence should be unvoiced")
        # (d) & (e) Genuine loud A5 plateau preserved & bridged across 80ms dip
        a5_seg = midis[135:195]
        self.assertTrue(np.all(np.isfinite(a5_seg)), "Genuine loud A5 had unexpected gaps")
        self.assertAlmostEqual(float(np.median(a5_seg)), 81.0, delta=0.3)

    def test_belted_a4_vibrato_weak_fundamental_never_flips_to_a5(self) -> None:
        sr = 44100
        dur = 2.5
        t = np.arange(int(sr * dur), dtype=np.float32) / float(sr)
        vib = 0.010 * np.sin(2.0 * np.pi * 5.3 * t)
        ph = np.cumsum(2.0 * np.pi * 440.0 * (1.0 + vib) / float(sr))
        # Belted open-vowel spectrum matching Yên Concert 257.9s: 2nd harmonic (880 Hz) ~6x fundamental (440 Hz)
        belted = (
            0.09 * np.sin(ph)
            + 0.58 * np.sin(2.0 * ph)
            + 0.11 * np.sin(3.0 * ph)
            + 0.22 * np.sin(4.0 * ph)
        ).astype(np.float32) * 0.5
        _tb, mb, _rb = crepe_track_audio_with_raw(
            belted, sr, hop_s=0.02, label="acapella", sensitivity=0.55
        )
        vb = mb[np.isfinite(mb)]
        self.assertGreater(len(vb), 90)
        self.assertAlmostEqual(float(np.median(vb)), 69.0, delta=0.45, msg=f"Belted A4 median={vb.mean():.2f}")
        self.assertEqual(int(np.sum(vb >= 76.0)), 0, f"Belted A4 flipped to A5: max={vb.max():.2f}")

        # Genuine breathy + vibrato A5 must still track cleanly at A5 (81.0)
        rng = np.random.default_rng(7)
        ph5 = np.cumsum(2.0 * np.pi * 880.0 * (1.0 + 0.012 * np.sin(2.0 * np.pi * 5.5 * t)) / float(sr))
        true_a5_vib = (
            0.45 * np.sin(ph5) + 0.20 * np.sin(2.0 * ph5) + 0.08 * np.sin(3.0 * ph5)
            + 0.012 * rng.standard_normal(len(t))
        ).astype(np.float32)
        _t5, m5, _r5 = crepe_track_audio_with_raw(
            true_a5_vib, sr, hop_s=0.02, label="acapella", sensitivity=0.55
        )
        v5 = m5[np.isfinite(m5)]
        self.assertGreater(len(v5), 80)
        self.assertAlmostEqual(float(np.median(v5)), 81.0, delta=0.5)

        # Continuous mid-note +12 st plateau unwrapper (Pass A0)
        n = 120
        hz_u = np.full(n, 440.0, dtype=np.float64)
        conf_u = np.full(n, 0.90, dtype=np.float64)
        rms_u = np.full(n, 0.25, dtype=np.float64)
        odd_u = np.full(n, 0.14, dtype=np.float64)
        hz_u[45:75] = 880.0  # 0.6s mid-note octave flip
        unwrapped = finalize_pitch_curve(
            hz_u, conf_u, rms_u, sensitivity=0.55, is_acapella=True, hop_s=0.02, raw_odd=odd_u
        )
        self.assertTrue(np.all(np.isfinite(unwrapped[10:110])))
        self.assertEqual(int(np.sum(unwrapped >= 76.0)), 0, f"Mid-note +12st plateau not unwrapped: {unwrapped.max():.2f}")
        self.assertAlmostEqual(float(np.median(unwrapped[45:75])), 69.0, delta=0.2)


if __name__ == "__main__":
    unittest.main()
