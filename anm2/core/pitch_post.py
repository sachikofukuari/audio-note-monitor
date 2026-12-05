"""
Harmonic-aware CREPE posterior decoding, +1 octave disambiguation, hysteresis
voicing, pitch-aware gap bridging, and instant sensitivity re-gating.

Pure NumPy (zero eager PyTorch imports) so startup remains fast across platforms.
"""

from __future__ import annotations

from typing import Callable

import numpy as np

A4_HZ = 440.0
A4_MIDI = 69
PITCH_BINS = 360
CENTS_PER_BIN = 20.0
CREPE_CENTS_OFFSET = 1997.3794084376191

# Exact CREPE bin frequency/MIDI lookup tables (matches torchcrepe.convert without dither)
CREPE_BINS = np.arange(PITCH_BINS, dtype=np.float64)
CREPE_CENTS = CENTS_PER_BIN * CREPE_BINS + CREPE_CENTS_OFFSET
CREPE_HZ = 10.0 * (2.0 ** (CREPE_CENTS / 1200.0))
CREPE_MIDI = A4_MIDI + 12.0 * np.log2(CREPE_HZ / A4_HZ)

# 2048-pt Hann FFT gives 7.8125 Hz/bin resolution at 16 kHz for odd/even harmonic checks
_FFT_LEN = 2048
_HANN_1024 = np.hanning(1024).astype(np.float32)
_FFT_FREQS_16K = np.fft.rfftfreq(_FFT_LEN, d=1.0 / 16000.0)


def _build_log_transition_matrix() -> np.ndarray:
    """
    Log-transition matrix across the 360 CREPE bins (20 cents/bin).

    Unlike torchcrepe.decode.viterbi's hard-zero cutoff at +/-12 bins, small
    melodic leaps remain permitted so paths cannot stay trapped in an octave
    false minimum after a genuine phrase jump, while isolated +/-60-bin
    (+/-12 semitone) octave flips receive an extra penalty.
    """
    idx = np.arange(PITCH_BINS, dtype=np.int32)
    diff = np.abs(idx[:, None] - idx[None, :]).astype(np.float64)

    trans = np.full((PITCH_BINS, PITCH_BINS), -4.5, dtype=np.float64)

    close = diff <= 12.0
    trans[close] = -0.022 * (diff[close] ** 1.45)

    step = (diff > 12.0) & (diff <= 25.0)
    trans[step] = -0.82 - 0.16 * (diff[step] - 12.0)

    octave_flip = (diff >= 54.0) & (diff <= 66.0)
    trans[octave_flip] = -9.5

    # 3rd harmonic (±19 st = ±95 bins) & 2-octave / 4th harmonic (±24 st = ±120 bins)
    third_harm = (diff >= 90.0) & (diff <= 100.0)
    trans[third_harm] = -7.5

    double_octave = (diff >= 114.0) & (diff <= 126.0)
    trans[double_octave] = -8.5
    return trans


_LOG_TRANS = _build_log_transition_matrix()


def freq_to_bin_range(fmin: float, fmax: float) -> tuple[int, int]:
    lo = int(np.searchsorted(CREPE_HZ, max(10.0, float(fmin)), side="left"))
    hi = int(np.searchsorted(CREPE_HZ, float(fmax), side="right"))
    lo = max(0, min(PITCH_BINS - 2, lo))
    hi = max(lo + 1, min(PITCH_BINS, hi))
    return lo, hi


def refine_bin_hz(probs_row: np.ndarray, bin_idx: int, radius: int = 4) -> float:
    """Compute local probability-weighted centroid frequency around `bin_idx`."""
    b = int(max(0, min(PITCH_BINS - 1, bin_idx)))
    lo = max(0, b - radius)
    hi = min(PITCH_BINS, b + radius + 1)
    weights = np.maximum(0.0, np.asarray(probs_row[lo:hi], dtype=np.float64))
    w_sum = float(np.sum(weights))
    if w_sum <= 1e-12:
        return float(CREPE_HZ[b])
    cents = float(np.sum(weights * CREPE_CENTS[lo:hi]) / w_sum)
    return float(10.0 * (2.0 ** (cents / 1200.0)))


def _band_peak_batch(mags: np.ndarray, freqs: np.ndarray, target_hz: np.ndarray, df: float) -> np.ndarray:
    """Local spectral peak magnitude in +-max(2 bins, 3%) around `target_hz` (shape [N, F])."""
    n_frames = mags.shape[0]
    n_bins = mags.shape[1]
    if n_frames == 0:
        return np.zeros(0, dtype=np.float64)

    centers = np.rint(target_hz / df).astype(np.int32)
    half_w = np.maximum(2, np.rint((0.03 * target_hz) / df).astype(np.int32))
    half_w = np.minimum(half_w, 6)

    out = np.zeros(n_frames, dtype=np.float64)
    valid = (centers >= 0) & (centers < n_bins) & np.isfinite(target_hz) & (target_hz > 20.0)
    rows = np.nonzero(valid)[0]
    for r in rows:
        c = int(centers[r])
        hw = int(half_w[r])
        a = max(1, c - hw)
        b = min(n_bins, c + hw + 1)
        if b > a:
            out[r] = float(np.max(mags[r, a:b]))
    return out


def compute_odd_harmonic_ratio(frame_16k: np.ndarray, freq_hz: float, sr: int = 16000) -> float:
    """
    Spectral energy ratio at odd sub-harmonics (0.5f, 1.5f, 2.5f) vs (0.5f..3f).

    Values >= 0.22 indicate `freq_hz` is an overtone lock-on whose true fundamental
    lies at `freq_hz / 2` (e.g. A4 sang strongly on 880 Hz instead of A5).
    """
    x = np.asarray(frame_16k, dtype=np.float32).reshape(-1)
    if len(x) < 256 or not np.isfinite(freq_hz) or freq_hz <= 40.0:
        return 0.0
    if len(x) >= 1024:
        win_x = (x[-1024:] - float(np.mean(x[-1024:]))) * _HANN_1024
    else:
        pad = np.zeros(1024, dtype=np.float32)
        pad[-len(x) :] = x - float(np.mean(x))
        win_x = pad * _HANN_1024
    mag = np.abs(np.fft.rfft(win_x, n=_FFT_LEN))[None, :]
    cand = np.array([float(freq_hz)], dtype=np.float64)
    return float(batch_odd_harmonic_ratios(mag, sr, cand)[0])


def batch_odd_harmonic_ratios(
    mags: np.ndarray,
    sr: int,
    cand_hz: np.ndarray,
) -> np.ndarray:
    """Vectorized odd-subharmonic presence score in [0, 1] for candidate octave-doubled F0s."""
    if mags.shape[0] == 0:
        return np.zeros(0, dtype=np.float64)
    freqs = _FFT_FREQS_16K if int(sr) == 16000 else np.fft.rfftfreq(_FFT_LEN, d=1.0 / float(sr))
    df = float(freqs[1] - freqs[0])
    nyq = 0.5 * float(sr)
    cand = np.asarray(cand_hz, dtype=np.float64)

    e_05 = _band_peak_batch(mags, freqs, 0.5 * cand, df)
    e_10 = _band_peak_batch(mags, freqs, 1.0 * cand, df)
    e_15 = _band_peak_batch(mags, freqs, 1.5 * cand, df)
    e_20 = _band_peak_batch(mags, freqs, 2.0 * cand, df)
    e_25 = np.where(2.5 * cand < nyq - 40.0, _band_peak_batch(mags, freqs, 2.5 * cand, df), 0.0)
    e_30 = np.where(3.0 * cand < nyq - 40.0, _band_peak_batch(mags, freqs, 3.0 * cand, df), 0.0)

    odd_e = e_05 + e_15 + 0.7 * e_25
    total_e = odd_e + e_10 + e_20 + 0.7 * e_30 + 1e-12
    return np.clip(odd_e / total_e, 0.0, 1.0)


def disambiguate_single_frame_octave(
    probs_360: np.ndarray,
    frame_16k: np.ndarray,
    fmin: float = 50.0,
    fmax: float = 2000.0,
    sr: int = 16000,
) -> tuple[float, float, float]:
    """
    Live 1-frame CREPE decoding with spectral harmonic octave verification.
    Returns `(freq_hz, confidence, odd_ratio)`.
    """
    lo_b, hi_b = freq_to_bin_range(fmin, fmax)
    probs = np.asarray(probs_360, dtype=np.float64).reshape(PITCH_BINS)
    band = np.where((CREPE_BINS >= lo_b) & (CREPE_BINS < hi_b), probs, -1.0)
    b_top = int(np.argmax(band))
    p_top = float(max(0.0, probs[b_top]))
    hz_top = refine_bin_hz(probs, b_top)

    odd_ratio = 0.0
    if b_top - 60 >= lo_b:
        odd_ratio = compute_odd_harmonic_ratio(frame_16k, hz_top, sr=sr)
        sub_lo = max(lo_b, b_top - 64)
        sub_hi = min(hi_b, b_top - 55)
        if sub_hi > sub_lo:
            sub_slice = probs[sub_lo:sub_hi]
            b_lower = sub_lo + int(np.argmax(sub_slice))
            p_lower = float(probs[b_lower])
            if (
                (odd_ratio >= 0.09 and p_lower >= 0.08 * p_top)
                or (odd_ratio >= 0.15 and p_lower >= 0.03 * p_top)
                or odd_ratio >= 0.24
            ):
                hz_low = refine_bin_hz(probs, b_lower)
                return hz_low, float(max(p_top, p_lower)), odd_ratio

    return hz_top, p_top, odd_ratio


def _viterbi_block_decode(emissions: np.ndarray) -> np.ndarray:
    """Fast log-space Viterbi over one contiguous active block of shape [L, 360]."""
    length = emissions.shape[0]
    if length == 0:
        return np.zeros(0, dtype=np.int32)
    if length == 1:
        return np.array([int(np.argmax(emissions[0]))], dtype=np.int32)

    dp = emissions[0].copy()
    backptr = np.empty((length, PITCH_BINS), dtype=np.int16)
    backptr[0] = 0

    for t in range(1, length):
        scores = dp[:, None] + _LOG_TRANS
        best_prev = np.argmax(scores, axis=0)
        dp = scores[best_prev, np.arange(PITCH_BINS)] + emissions[t]
        backptr[t] = best_prev.astype(np.int16)

    path = np.empty(length, dtype=np.int32)
    path[-1] = int(np.argmax(dp))
    for t in range(length - 2, -1, -1):
        path[t] = int(backptr[t + 1, path[t + 1]])
    return path


def decode_crepe_posteriors_offline(
    probs_active: np.ndarray,
    active_indices: np.ndarray,
    active_frames_16k: np.ndarray,
    total_frames: int,
    rms_all: np.ndarray,
    *,
    fmin: float = 50.0,
    fmax: float = 1800.0,
    sr: int = 16000,
    hop_s: float = 0.02,
    cancel_check: Callable[[], None] | None = None,
) -> dict[str, np.ndarray]:
    """
    Harmonic-aware posterior reweighting + smooth non-trapping Viterbi +
    phrase-register consistency verification for offline tracks.
    """
    if cancel_check is not None:
        cancel_check()

    n_total = int(total_frames)
    raw_hz = np.zeros(n_total, dtype=np.float64)
    raw_conf = np.zeros(n_total, dtype=np.float64)
    raw_odd = np.zeros(n_total, dtype=np.float64)
    raw_sub = np.zeros(n_total, dtype=np.float64)
    rms_out = np.asarray(rms_all[:n_total], dtype=np.float64)

    if len(active_indices) == 0 or probs_active.shape[0] == 0:
        return {
            "raw_hz": raw_hz,
            "raw_conf": raw_conf,
            "raw_rms": rms_out,
            "raw_odd": raw_odd,
            "raw_sub": raw_sub,
        }

    lo_b, hi_b = freq_to_bin_range(fmin, fmax)
    probs = np.asarray(probs_active, dtype=np.float64).copy()
    if lo_b > 0:
        probs[:, :lo_b] = 0.0
    if hi_b < PITCH_BINS:
        probs[:, hi_b:] = 0.0

    # Vectorized 2048-pt Hann FFT magnitude spectrum on active frames
    frames = np.asarray(active_frames_16k, dtype=np.float32)
    frames_zm = frames - np.mean(frames, axis=1, keepdims=True)
    mags = np.abs(np.fft.rfft(frames_zm * _HANN_1024[None, :], n=_FFT_LEN, axis=1))
    freqs = _FFT_FREQS_16K if int(sr) == 16000 else np.fft.rfftfreq(_FFT_LEN, d=1.0 / float(sr))
    df = float(freqs[1] - freqs[0])

    top_bins = np.argmax(probs, axis=1)
    top_probs = probs[np.arange(len(probs)), top_bins]
    top_hz = CREPE_HZ[top_bins]
    odd_scores = batch_odd_harmonic_ratios(mags, sr, top_hz)
    e_13_all = _band_peak_batch(mags, freqs, top_hz / 3.0, df)
    e_23_all = _band_peak_batch(mags, freqs, (2.0 * top_hz) / 3.0, df)
    e_33_all = _band_peak_batch(mags, freqs, top_hz, df)

    # Harmonic-aware posterior reweighting before Viterbi so +1 octave / 3rd-harmonic lock-ons cannot win
    probs_adj = probs.copy()
    lower_peaks = np.zeros(len(probs), dtype=np.float64)
    for k in range(len(probs)):
        b = int(top_bins[k])
        if b - 60 >= lo_b:
            sub_lo = max(lo_b, b - 64)
            sub_hi = min(hi_b, b - 55)
            if sub_hi > sub_lo:
                p_low = float(np.max(probs[k, sub_lo:sub_hi]))
                lower_peaks[k] = p_low
                odd = float(odd_scores[k])
                p_top = float(top_probs[k])
                dual_hit = odd >= 0.09 and p_low >= 0.06 * p_top
                strong_hit = (odd >= 0.14 and p_low >= 0.025 * p_top) or odd >= 0.24
                if dual_hit or strong_hit:
                    strength = min(0.95, max(0.62, 0.55 + 1.4 * odd + 0.45 * (p_low / max(p_top, 1e-6))))
                    win_lo = max(lo_b, b - 4)
                    win_hi = min(hi_b, b + 5)
                    for src_b in range(win_lo, win_hi):
                        dst_b = src_b - 60
                        if lo_b <= dst_b < hi_b:
                            mass = probs[k, src_b] * strength
                            probs_adj[k, dst_b] = max(probs_adj[k, dst_b], mass)
                            probs_adj[k, src_b] *= max(0.08, 1.0 - 0.85 * strength)
                    continue

        if top_hz[k] >= 650.0 and b - 95 >= lo_b:
            e13 = float(e_13_all[k])
            e23 = float(e_23_all[k])
            e33 = float(e_33_all[k])
            ratio_3 = (e13 + e23) / (e13 + e23 + e33 + 1e-12)
            sub3_lo = max(lo_b, b - 99)
            sub3_hi = min(hi_b, b - 90)
            p_low3 = float(np.max(probs[k, sub3_lo:sub3_hi])) if sub3_hi > sub3_lo else 0.0
            if ratio_3 >= 0.32 and e13 >= 0.20 * e33 and p_low3 >= 0.06 * top_probs[k]:
                lower_peaks[k] = max(lower_peaks[k], p_low3)
                shift3 = min(0.82, max(0.35, 1.15 * ratio_3))
                win_lo = max(lo_b, b - 4)
                win_hi = min(hi_b, b + 5)
                for src_b in range(win_lo, win_hi):
                    dst_b = src_b - 95
                    if lo_b <= dst_b < hi_b:
                        mass = probs[k, src_b] * shift3
                        probs_adj[k, dst_b] = max(probs_adj[k, dst_b], mass)
                        probs_adj[k, src_b] *= 1.0 - 0.72 * shift3

    if cancel_check is not None:
        cancel_check()

    # Song-level vocal register soft prior around median high-confidence voiced bin
    hi_mask = top_probs >= 0.30
    if int(np.sum(hi_mask)) >= 5:
        eff_bins = top_bins.copy()
        down_fix = (top_bins - 60 >= lo_b) & (odd_scores >= 0.26)
        eff_bins[down_fix] = eff_bins[down_fix] - 60
        center_bin = float(np.median(eff_bins[hi_mask]))
    else:
        center_bin = 140.0  # ~C4

    register_log_prior = -0.14 * (((CREPE_BINS - center_bin) / 48.0) ** 2)
    probs_norm = probs_adj / np.maximum(np.sum(probs_adj, axis=1, keepdims=True), 1e-8)
    emissions_all = np.log(np.clip(probs_norm, 1e-6, 1.0)) + register_log_prior[None, :]
    if lo_b > 0:
        emissions_all[:, :lo_b] = -50.0
    if hi_b < PITCH_BINS:
        emissions_all[:, hi_b:] = -50.0

    # Split active frames into contiguous blocks across gaps > 6 frames (120 ms)
    act_idx = np.asarray(active_indices, dtype=np.int64)
    diffs = np.diff(act_idx)
    split_pts = np.nonzero(diffs > 6)[0] + 1
    block_slices = np.split(np.arange(len(act_idx)), split_pts)

    decoded_bins = np.zeros(len(act_idx), dtype=np.int32)
    for blk in block_slices:
        if cancel_check is not None:
            cancel_check()
        decoded_bins[blk] = _viterbi_block_decode(emissions_all[blk])

    decoded_hz = np.array(
        [refine_bin_hz(probs_adj[k], int(decoded_bins[k])) for k in range(len(act_idx))],
        dtype=np.float64,
    )
    decoded_sub = np.zeros(len(act_idx), dtype=np.float64)
    for k in range(len(act_idx)):
        b_dec = int(decoded_bins[k])
        if b_dec - 60 >= lo_b:
            s_lo = max(lo_b, b_dec - 64)
            s_hi = min(hi_b, b_dec - 55)
            if s_hi > s_lo:
                decoded_sub[k] = float(np.max(probs[k, s_lo:s_hi]))

    decoded_conf = np.maximum(
        probs[np.arange(len(act_idx)), decoded_bins],
        probs_adj[np.arange(len(act_idx)), decoded_bins],
    )

    # Recompute odd-harmonic score specifically at decoded pitch for phrase verification
    decoded_odd = batch_odd_harmonic_ratios(mags, sr, decoded_hz)

    raw_hz[act_idx] = decoded_hz
    raw_conf[act_idx] = np.clip(decoded_conf, 0.0, 1.0)
    raw_odd[act_idx] = decoded_odd
    raw_sub[act_idx] = np.clip(decoded_sub, 0.0, 1.0)

    # Pitch-coherent note-segment octave verification: demote +1 octave belts without touching pure high notes
    hi_confident = (raw_hz > 0.0) & (raw_conf >= 0.22)
    if int(np.sum(hi_confident)) >= 6:
        reg_midi = float(np.median(A4_MIDI + 12.0 * np.log2(raw_hz[hi_confident] / A4_HZ)))
        voiced_idx = np.nonzero(raw_hz > 0.0)[0]
        if len(voiced_idx) > 0:
            v_midi = A4_MIDI + 12.0 * np.log2(raw_hz[voiced_idx] / A4_HZ)
            split_mask = (np.diff(voiced_idx) > 6) | (np.abs(np.diff(v_midi)) >= 6.5)
            v_splits = np.nonzero(split_mask)[0] + 1
            for grp in np.split(voiced_idx, v_splits):
                if len(grp) < 2:
                    continue
                g_hz = raw_hz[grp]
                g_midi = float(np.median(A4_MIDI + 12.0 * np.log2(g_hz / A4_HZ)))
                if (g_midi - reg_midi) < 8.5 or (float(np.median(g_hz)) * 0.5) < fmin:
                    continue

                med_odd = float(np.median(raw_odd[grp]))
                p75_odd = float(np.percentile(raw_odd[grp], 75))
                frac_sub = float(np.mean(raw_sub[grp] >= 0.06))
                p75_sub = float(np.percentile(raw_sub[grp], 75))

                pre_slice = raw_hz[max(0, grp[0] - 12) : grp[0]]
                pre_valid = pre_slice[pre_slice > 0.0]
                left_m = (
                    float(np.median(A4_MIDI + 12.0 * np.log2(pre_valid[-6:] / A4_HZ)))
                    if len(pre_valid) > 0
                    else None
                )
                post_slice = raw_hz[grp[-1] + 1 : min(n_total, grp[-1] + 13)]
                post_valid = post_slice[post_slice > 0.0]
                right_m = (
                    float(np.median(A4_MIDI + 12.0 * np.log2(post_valid[:6] / A4_HZ)))
                    if len(post_valid) > 0
                    else None
                )

                down_m = g_midi - 12.0
                anchored_both = (
                    left_m is not None
                    and right_m is not None
                    and abs(down_m - left_m) <= 2.5
                    and abs(down_m - right_m) <= 2.5
                )
                anchored_one = (left_m is not None and abs(down_m - left_m) <= 2.2) or (
                    right_m is not None and abs(down_m - right_m) <= 2.2
                )

                should_demote = (
                    (med_odd >= 0.085 and (frac_sub >= 0.25 or p75_sub >= 0.08))
                    or (anchored_both and (med_odd >= 0.05 or p75_sub >= 0.04 or p75_odd >= 0.09))
                    or (anchored_one and (med_odd >= 0.075 or p75_sub >= 0.06))
                    or (med_odd >= 0.19)
                )
                if should_demote:
                    raw_hz[grp] = g_hz * 0.5
                    raw_conf[grp] = np.maximum(raw_conf[grp], raw_sub[grp])

    return {
        "raw_hz": raw_hz,
        "raw_conf": raw_conf,
        "raw_rms": rms_out,
        "raw_odd": raw_odd,
        "raw_sub": raw_sub,
    }


def _apply_hysteresis_voicing(
    conf: np.ndarray,
    rms: np.ndarray,
    valid_hz: np.ndarray,
    *,
    conf_high: float,
    energy_high: float,
    hz: np.ndarray | None = None,
    loud_p90: float = 0.0,
) -> np.ndarray:
    """Pitch-jump-aware dual-threshold Schmitt trigger on confidence + RMS."""
    n = len(conf)
    voiced = np.zeros(n, dtype=bool)
    conf_low = max(0.03, conf_high * 0.55)
    energy_low = max(5e-5, energy_high * 0.50)
    high_jump_energy = max(energy_high * 1.6, loud_p90 * 0.14)
    high_jump_conf = max(conf_high, 0.24)

    midis_raw = np.full(n, np.nan, dtype=np.float64)
    if hz is not None:
        midis_raw[valid_hz] = A4_MIDI + 12.0 * np.log2(hz[valid_hz] / A4_HZ)

    state = False
    last_midi: float | None = None
    frames_since_voiced = 999
    for i in range(n):
        if not valid_hz[i]:
            state = False
            frames_since_voiced += 1
            continue

        m_cur = float(midis_raw[i]) if hz is not None and np.isfinite(midis_raw[i]) else None
        up_jump = (m_cur - last_midi) if (m_cur is not None and last_midi is not None) else 0.0
        jump = abs(up_jump)

        if not state:
            if last_midi is not None and frames_since_voiced <= 12 and up_jump >= 9.0:
                accept = conf[i] >= high_jump_conf and rms[i] >= high_jump_energy
            else:
                accept = conf[i] >= conf_high and rms[i] >= energy_high
            if accept:
                state = True
                voiced[i] = True
                # 1-frame gentle onset inclusion only when pitch stays close
                if i > 0 and valid_hz[i - 1] and conf[i - 1] >= conf_low and rms[i - 1] >= energy_low:
                    if m_cur is None or not np.isfinite(midis_raw[i - 1]) or abs(float(midis_raw[i - 1]) - m_cur) <= 5.0:
                        voiced[i - 1] = True
        else:
            if m_cur is not None and up_jump >= 9.0:
                keep = conf[i] >= high_jump_conf and rms[i] >= high_jump_energy
            elif m_cur is not None and jump > 5.0:
                keep = conf[i] >= conf_high and rms[i] >= energy_high
            else:
                keep = conf[i] >= conf_low and rms[i] >= energy_low
            if keep:
                voiced[i] = True
            else:
                state = False

        if voiced[i]:
            if m_cur is not None:
                last_midi = m_cur
            frames_since_voiced = 0
        else:
            frames_since_voiced += 1

    # Despike isolated 1-2 frame blip islands, plus 3-4 frame quiet islands surrounded by silence
    quiet_island_thr = max(energy_high * 1.3, loud_p90 * 0.12)
    i = 0
    while i < n:
        if not voiced[i]:
            i += 1
            continue
        j = i
        while j < n and voiced[j]:
            j += 1
        w = j - i
        if w <= 2:
            left_sil = i == 0 or not np.any(voiced[max(0, i - 4) : i])
            right_sil = j >= n or not np.any(voiced[j : min(n, j + 4)])
            if left_sil and right_sil:
                voiced[i:j] = False
        elif w <= 4:
            left_sil = i == 0 or not np.any(voiced[max(0, i - 3) : i])
            right_sil = j >= n or not np.any(voiced[j : min(n, j + 3)])
            if left_sil and right_sil and float(np.median(rms[i:j])) < quiet_island_thr:
                voiced[i:j] = False
        i = j

    return voiced


def finalize_pitch_curve(
    raw_hz: np.ndarray,
    raw_conf: np.ndarray,
    raw_rms: np.ndarray,
    *,
    sensitivity: float = 0.55,
    is_acapella: bool = True,
    fmin: float = 50.0,
    fmax: float = 1800.0,
    hop_s: float = 0.02,
    raw_odd: np.ndarray | None = None,
) -> np.ndarray:
    """
    Convert cached raw decoded frame arrays into a clean MIDI pitch contour.
    Runs in a few milliseconds, powering both initial passes and instant Re-Track.
    """
    hz = np.asarray(raw_hz, dtype=np.float64)
    conf = np.asarray(raw_conf, dtype=np.float64)
    rms = np.asarray(raw_rms, dtype=np.float64)
    n = min(len(hz), len(conf), len(rms))
    if n == 0:
        return np.zeros(0, dtype=np.float64)
    hz, conf, rms = hz[:n], conf[:n], rms[:n]

    s = float(np.clip(sensitivity, 0.0, 1.0))
    conf_high = float(0.18 - 0.125 * s)
    energy_mul = float((0.12 - 0.08 * s) if is_acapella else (0.10 - 0.07 * s))

    nonzero_rms = rms[rms > 1e-6]
    if len(nonzero_rms) > 16:
        loud = float(np.percentile(rms, 90))
        energy_high = max(1e-4, loud * energy_mul)
    else:
        loud = 0.0
        energy_high = 1e-4
    energy_low = max(5e-5, energy_high * 0.45)

    valid_hz = np.isfinite(hz) & (hz > fmin * 0.9) & (hz < fmax * 1.05)
    voiced = _apply_hysteresis_voicing(
        conf,
        rms,
        valid_hz,
        conf_high=conf_high,
        energy_high=energy_high,
        hz=hz,
        loud_p90=loud,
    )

    midis = np.full(n, np.nan, dtype=np.float64)
    midis[voiced] = A4_MIDI + 12.0 * np.log2(hz[voiced] / A4_HZ)

    # Pitch-aware gap bridging: close breathy consonant/dip dropouts cleanly without slashing leaps
    max_gap_tight = max(6, int(round((0.14 + 0.10 * s) / max(hop_s, 1e-3))))  # 140..240 ms
    max_gap_step = max(4, int(round(0.10 / max(hop_s, 1e-3))))               # 100 ms
    i = 0
    while i < n:
        if np.isfinite(midis[i]):
            i += 1
            continue
        j = i
        while j < n and not np.isfinite(midis[j]):
            j += 1
        gap = j - i
        left = i - 1
        right = j if j < n else -1
        if left >= 0 and right >= 0:
            dm = abs(midis[right] - midis[left])
            gap_has_energy = float(np.max(rms[i:j])) >= energy_low * 0.35
            allow = (gap <= max_gap_tight and dm <= 2.5 and gap_has_energy) or (
                gap <= max_gap_step and dm <= 4.0 and gap_has_energy
            )
            if allow:
                for k in range(i, j):
                    raw_ok = valid_hz[k] and conf[k] >= conf_high * 0.25
                    if raw_ok:
                        cand_m = A4_MIDI + 12.0 * np.log2(hz[k] / A4_HZ)
                        interp_m = midis[left] + ((k - left) / float(right - left)) * (midis[right] - midis[left])
                        if abs(cand_m - interp_m) <= 2.5:
                            midis[k] = cand_m
                            continue
                    midis[k] = midis[left] + ((k - left) / float(right - left)) * (midis[right] - midis[left])
        i = j

    # Mid-note +12 st octave unwrapper, interior needle cleanup, & phrase-edge whip cleanup
    max_oct_w = max(20, int(round(2.0 / max(hop_s, 1e-3))))
    max_spike_w = max(3, min(6, int(round(0.10 / max(hop_s, 1e-3)))))
    odd_arr = np.asarray(raw_odd[:n], dtype=np.float64) if raw_odd is not None else None
    i = 0
    while i < n:
        if not np.isfinite(midis[i]):
            i += 1
            continue
        j = i
        while j < n and np.isfinite(midis[j]):
            j += 1
        run = midis[i:j].copy()
        rms_run = rms[i:j]
        L = len(run)

        # Pass A0: continuous mid-note +1 octave plateau unwrapper (up to 2.0s)
        pos = 1
        while pos < L - 1:
            if not np.isfinite(run[pos]) or not np.isfinite(run[pos - 1]):
                pos += 1
                continue
            if 10.5 <= (run[pos] - run[pos - 1]) <= 13.5:
                left_slice = run[max(0, pos - 5) : pos]
                left_fin = left_slice[np.isfinite(left_slice)]
                if len(left_fin) > 0:
                    left_med = float(np.median(left_fin))
                    end = -1
                    lim = min(L, pos + max_oct_w + 1)
                    for cand_end in range(pos + 1, lim):
                        if (
                            np.isfinite(run[cand_end])
                            and np.isfinite(run[cand_end - 1])
                            and abs(run[cand_end] - left_med) <= 3.5
                            and 10.5 <= (run[cand_end - 1] - run[cand_end]) <= 13.5
                        ):
                            end = cand_end
                            break
                    if end != -1:
                        right_slice = run[end : min(L, end + 5)]
                        right_fin = right_slice[np.isfinite(right_slice)]
                        if len(right_fin) > 0:
                            right_med = float(np.median(right_fin))
                            seg = run[pos:end]
                            if (
                                np.all(np.isfinite(seg))
                                and abs(right_med - left_med) <= 3.5
                                and 10.8 <= (float(np.median(seg)) - left_med) <= 13.2
                                and np.all(np.abs((seg - 12.0) - left_med) <= 3.0)
                            ):
                                if odd_arr is not None:
                                    should_fold = float(np.median(odd_arr[i + pos : i + end])) >= 0.03
                                else:
                                    short_unassisted = len(seg) <= max(10, int(round(0.40 / max(hop_s, 1e-3))))
                                    l_rms = float(np.median(rms_run[max(0, pos - 5) : pos]))
                                    r_rms = float(np.median(rms_run[end : min(L, end + 5)]))
                                    s_rms = float(np.median(rms_run[pos:end]))
                                    should_fold = short_unassisted or s_rms < 0.35 * max(l_rms, r_rms)
                                if should_fold:
                                    run[pos:end] = seg - 12.0
                                    pos = end + 1
                                    continue
            pos += 1

        # Pass A: interior narrow needle spikes (e.g., 2-4 frame +19/+24 st harmonic blips)
        pos = 1
        while pos < L - 1:
            if not np.isfinite(run[pos]) or not np.isfinite(run[pos - 1]):
                pos += 1
                continue
            if abs(run[pos] - run[pos - 1]) >= 7.0:
                left_slice = run[max(0, pos - 4) : pos]
                left_fin = left_slice[np.isfinite(left_slice)]
                if len(left_fin) > 0:
                    left_med = float(np.median(left_fin))
                    end = -1
                    lim = min(L, pos + max_spike_w + 1)
                    for cand_end in range(pos + 1, lim):
                        if np.isfinite(run[cand_end]) and abs(run[cand_end] - left_med) <= 6.0:
                            end = cand_end
                            break
                    if end != -1:
                        right_slice = run[end : min(L, end + 4)]
                        right_fin = right_slice[np.isfinite(right_slice)]
                        if len(right_fin) > 0:
                            right_med = float(np.median(right_fin))
                            seg = run[pos:end]
                            dl = seg - left_med
                            dr = seg - right_med
                            same_dir = (np.all(dl >= 7.0) and np.all(dr >= 7.0)) or (
                                np.all(dl <= -7.0) and np.all(dr <= -7.0)
                            )
                            if same_dir and abs(left_med - right_med) <= 6.0:
                                if (end - pos) <= 3 and abs(left_med - right_med) <= 3.5:
                                    for k_i in range(pos, end):
                                        frac = (k_i - (pos - 1)) / float(end - (pos - 1))
                                        run[k_i] = run[pos - 1] + frac * (run[end] - run[pos - 1])
                                else:
                                    run[pos:end] = np.nan
                                pos = end + 1
                                continue
            pos += 1

        # Pass A2: quiet reverb/bleed harmonic towers (width <= 20 frames / 400 ms)
        max_tower_w = max(12, min(22, int(round(0.40 / max(hop_s, 1e-3)))))
        pos = 1
        while pos < L - 1:
            if not np.isfinite(run[pos]) or not np.isfinite(run[pos - 1]):
                pos += 1
                continue
            if (run[pos] - run[pos - 1]) >= 8.5:
                left_slice = run[max(0, pos - 5) : pos]
                left_fin = left_slice[np.isfinite(left_slice)]
                if len(left_fin) > 0:
                    left_med = float(np.median(left_fin))
                    left_rms = float(np.median(rms_run[max(0, pos - 5) : pos]))
                    end = -1
                    lim = min(L, pos + max_tower_w + 1)
                    for cand_end in range(pos + 1, lim):
                        if np.isfinite(run[cand_end]) and abs(run[cand_end] - left_med) <= 6.0:
                            end = cand_end
                            break
                    if end != -1:
                        right_slice = run[end : min(L, end + 5)]
                        right_fin = right_slice[np.isfinite(right_slice)]
                        if len(right_fin) > 0:
                            right_med = float(np.median(right_fin))
                            right_rms = float(np.median(rms_run[end : min(L, end + 5)]))
                            seg = run[pos:end]
                            if (
                                np.all(np.isfinite(seg))
                                and np.all(seg - left_med >= 8.5)
                                and np.all(seg - right_med >= 8.5)
                                and abs(left_med - right_med) <= 6.0
                            ):
                                tower_rms = float(np.median(rms_run[pos:end]))
                                if tower_rms < max(loud * 0.18, energy_high * 1.8) or tower_rms < 0.40 * max(
                                    left_rms, right_rms
                                ):
                                    run[pos:end] = np.nan
                                    pos = end + 1
                                    continue
            pos += 1

        # Pass B: phrase-edge harmonic whips (trailing/leading frames jumping >= 8.5 st)
        if L >= 6:
            max_tail = min(15, L - 4)
            for k in range(1, max_tail + 1):
                if not np.isfinite(run[L - k]) or not np.isfinite(run[L - k - 1]):
                    continue
                if abs(run[L - k] - run[L - k - 1]) >= 8.5:
                    tail = run[L - k : L]
                    body = run[max(0, L - k - 5) : L - k]
                    if np.all(np.isfinite(tail)) and np.all(np.isfinite(body)):
                        if abs(float(np.median(tail)) - float(np.median(body))) >= 8.5:
                            tail_rms = float(np.median(rms_run[L - k : L]))
                            body_rms = float(np.median(rms_run[max(0, L - k - 5) : L - k]))
                            if (
                                k <= 3
                                or (k <= 6 and tail_rms < 0.65 * body_rms)
                                or tail_rms < max(loud * 0.16, 0.35 * body_rms)
                            ):
                                run[L - k : L] = np.nan
                                break

            max_head = min(5, L - 4)
            for k in range(1, max_head + 1):
                if not np.isfinite(run[k]) or not np.isfinite(run[k - 1]):
                    continue
                if abs(run[k] - run[k - 1]) >= 8.5:
                    head = run[0:k]
                    body = run[k : min(L, k + 5)]
                    if np.all(np.isfinite(head)) and np.all(np.isfinite(body)):
                        if abs(float(np.median(head)) - float(np.median(body))) >= 8.5:
                            head_rms = float(np.median(rms_run[0:k]))
                            body_rms = float(np.median(rms_run[k : min(L, k + 5)]))
                            if head_rms < 0.65 * body_rms or k <= 3:
                                run[0:k] = np.nan
                                break

        midis[i:j] = run
        i = j

    # Light jump-aware smoothing inside contiguous voiced runs (preserves crisp note changes)
    smooth_a = float(0.62 + 0.14 * s)
    out = midis.copy()
    i = 0
    while i < n:
        if not np.isfinite(midis[i]):
            i += 1
            continue
        j = i
        while j < n and np.isfinite(midis[j]):
            j += 1
        run = midis[i:j].copy()
        if len(run) >= 3:
            # 3-tap median spike cleanup inside run (never blurs edges)
            med_run = run.copy()
            for r_i in range(1, len(run) - 1):
                if abs(run[r_i] - run[r_i - 1]) > 1.5 and abs(run[r_i] - run[r_i + 1]) > 1.5:
                    med_run[r_i] = float(np.median(run[r_i - 1 : r_i + 2]))
            run = med_run
        ema = run[0]
        smoothed = np.empty_like(run)
        smoothed[0] = ema
        for r_i in range(1, len(run)):
            if abs(run[r_i] - ema) <= 2.8:
                ema = smooth_a * run[r_i] + (1.0 - smooth_a) * ema
            else:
                ema = run[r_i]
            smoothed[r_i] = ema
        out[i:j] = smoothed
        i = j

    return out
