"""
Shared audio device helpers for Live + Separate tracking tabs.

Lists CoreAudio (and other host) input/output devices, ranks inputs to avoid
defaulting to Bluetooth HFP microphones (which degrade stereo output to 8-16 kHz),
resolves saved prefs, and opens robust InputStream/OutputStream with multi-rate
fallbacks to prevent PortAudio -9986 failures.
"""

from __future__ import annotations

from typing import Any, Callable

import numpy as np
import sounddevice as sd

from .system_audio import system_audio_label

# Special id used by live System Audio capture (not a PortAudio index)
SYSTEM_AUDIO_ID = "system_audio"

DeviceId = int | str | None

BLUETOOTH_KEYWORDS = (
    "airpod",
    "wf-",
    "wh-",
    "beats",
    "bose",
    "buds",
    "jabra",
    "soundcore",
    "sennheiser",
    "bluetooth",
    "headset",
    "hands-free",
    "earbuds",
)

BUILTIN_MIC_KEYWORDS = (
    "macbook",
    "built-in",
    "built in",
    "internal microphone",
    "internal mic",
    "microphone array",
    "intel smart sound",
    "mac mini",
    "imac",
    "studio display",
)

LOOPBACK_KEYWORDS = (
    "blackhole",
    "background music",
    "soundflower",
    "loopback",
    "stereo mix",
    "what u hear",
    "vb-audio",
    "cable output",
    "voicemeeter",
)


def is_bluetooth_device(name: str | None) -> bool:
    """Return True if a device label strongly suggests a Bluetooth audio endpoint."""
    if not name:
        return False
    lower = name.lower()
    return any(k in lower for k in BLUETOOTH_KEYWORDS)


def rank_input_device(dev_id: DeviceId, name: str) -> int:
    """
    Rank input devices for automatic selection so Bluetooth headsets are NEVER
    chosen by default (avoiding HFP 8-16 kHz audio degradation).

    Lower score = higher priority.
    """
    if dev_id == SYSTEM_AUDIO_ID:
        return 0
    lower = (name or "").lower()
    if is_bluetooth_device(lower):
        return 99
    if any(k in lower for k in BUILTIN_MIC_KEYWORDS):
        return 1
    if any(k in lower for k in LOOPBACK_KEYWORDS):
        return 2
    return 10


def pick_best_input_device(devices: list[tuple[DeviceId, str]]) -> DeviceId:
    """Return the highest-priority input device ID (never prefers Bluetooth if non-BT exists)."""
    if not devices:
        return None
    best_id, _ = min(devices, key=lambda item: rank_input_device(item[0], item[1]))
    return best_id


def refresh_host_devices() -> None:
    """
    Force PortAudio to re-scan hardware.

    sounddevice caches the device table; plug/unplug headphones or change
    the system default will not show up until host APIs are re-initialized.
    Safe to call when no streams are open.
    """
    try:
        sd._terminate()  # type: ignore[attr-defined]
    except Exception:
        pass
    try:
        sd._initialize()  # type: ignore[attr-defined]
    except Exception:
        pass
    try:
        _ = sd.query_hostapis()
        _ = sd.query_devices()
    except Exception:
        pass


def list_input_devices(
    *,
    include_system_audio: bool = True,
    system_audio_available: bool = False,
    refresh: bool = False,
) -> list[tuple[DeviceId, str]]:
    """Return [(id, label), ...] for capture devices."""
    if refresh:
        refresh_host_devices()

    out: list[tuple[DeviceId, str]] = []
    if include_system_audio and system_audio_available:
        out.append(
            (SYSTEM_AUDIO_ID, system_audio_label())
        )
    try:
        devices = sd.query_devices()
        n = len(devices)
        for i in range(n):
            try:
                d = devices[i]
                if int(d.get("max_input_channels") or 0) < 1:
                    continue
                name_raw = str(d.get("name") or "")
                if "ui sounds" in name_raw.lower():
                    continue
                host = sd.query_hostapis(d["hostapi"])["name"]
                out.append((i, f"{name_raw}  [{host}]"))
            except Exception:
                continue
    except Exception:
        pass
    return out


def list_output_devices(*, refresh: bool = False) -> list[tuple[DeviceId, str]]:
    """Return [(id, label), ...] for playback devices."""
    if refresh:
        refresh_host_devices()

    out: list[tuple[DeviceId, str]] = []
    seen_ids: set[Any] = set()

    try:
        default_out = sd.default.device[1]
        if isinstance(default_out, int) and default_out >= 0:
            d = sd.query_devices(default_out)
            if int(d.get("max_output_channels") or 0) >= 1:
                host = sd.query_hostapis(d["hostapi"])["name"]
                out.append(
                    (
                        default_out,
                        f"Default — {d['name']}  [{host}]",
                    )
                )
                seen_ids.add(default_out)
    except Exception:
        pass

    try:
        devices = sd.query_devices()
        n = len(devices)
        for i in range(n):
            try:
                d = devices[i]
                if int(d.get("max_output_channels") or 0) < 1:
                    continue
                name_raw = str(d.get("name") or "")
                if "ui sounds" in name_raw.lower():
                    continue
                if i in seen_ids:
                    continue
                host = sd.query_hostapis(d["hostapi"])["name"]
                out.append((i, f"{name_raw}  [{host}]"))
                seen_ids.add(i)
            except Exception:
                continue
    except Exception:
        pass

    if not out:
        out.append((None, "System default output"))
    return out


def resolve_device_in_list(
    devices: list[tuple[DeviceId, str]],
    want_id: Any,
    want_name: str = "",
) -> DeviceId:
    """
    Pick best matching id from a device list given saved prefs.

    Prefer name match after a refresh (indices often shift when devices
    are plugged/unplugged).
    """
    name = (want_name or "").lower().strip()
    if name.startswith("default — "):
        name = name[len("default — ") :]
    if name.startswith("default - "):
        name = name[len("default - ") :]

    if name:
        for dev_id, label in devices:
            lab = label.lower()
            lab_core = lab[len("default — ") :] if lab.startswith("default — ") else lab
            if name == lab or name == lab_core:
                return dev_id
        for dev_id, label in devices:
            lab = label.lower()
            core = lab.split("  [")[0]
            if name in lab or name in core or core in name:
                return dev_id

    if want_id is not None:
        for dev_id, _ in devices:
            if dev_id == want_id:
                return dev_id
            try:
                if str(dev_id) == str(want_id):
                    return dev_id
            except Exception:
                pass
    return devices[0][0] if devices else None


def device_info(device: DeviceId) -> dict:
    try:
        if device is None or device == SYSTEM_AUDIO_ID:
            return dict(sd.query_devices(kind="output"))
        if isinstance(device, int):
            return dict(sd.query_devices(device))
    except Exception:
        pass
    return {}


def open_input_stream(
    callback: Callable,
    *,
    device: DeviceId = None,
    prefer_channels: int = 2,
) -> tuple[sd.InputStream, int, int]:
    """
    Open a capture stream with device-native rate/channel detection and fallback.

    Returns (stream, actual_sample_rate, actual_channels).
    Raises RuntimeError if every attempt fails.
    """
    dev: int | None
    if device is None or device == SYSTEM_AUDIO_ID:
        try:
            d = sd.default.device[0]
            dev = int(d) if d is not None and int(d) >= 0 else None
        except Exception:
            dev = None
    elif isinstance(device, int):
        dev = device
    else:
        try:
            dev = int(device)  # type: ignore[arg-type]
        except Exception:
            dev = None

    if dev is not None:
        try:
            info = sd.query_devices(dev)
            if int(info.get("max_input_channels") or 0) < 1:
                dev = None
        except Exception:
            dev = None

    max_ch = 1
    dev_sr = 48000.0
    try:
        info = (
            sd.query_devices(dev)
            if dev is not None
            else sd.query_devices(kind="input")
        )
        max_ch = max(1, int(info.get("max_input_channels") or 1))
        dev_sr = float(info.get("default_samplerate") or 48000.0)
    except Exception:
        pass

    rates: list[int] = []
    for r in (int(round(dev_sr)), 48000, 44100, 16000):
        if r > 0 and r not in rates:
            rates.append(r)

    if max_ch >= 2 and prefer_channels >= 2:
        ch_try = [2, 1]
    else:
        ch_try = [1]

    blocks = (2048, 1024, 4096, 0)
    last_err: Exception | None = None
    for ch in ch_try:
        for rate in rates:
            for blk in blocks:
                try:
                    kwargs: dict[str, Any] = dict(
                        device=dev,
                        channels=ch,
                        samplerate=rate,
                        dtype="float32",
                        callback=callback,
                    )
                    if blk > 0:
                        kwargs["blocksize"] = blk
                    stream = sd.InputStream(**kwargs)
                    stream.start()
                    return stream, int(rate), int(ch)
                except Exception as e:
                    last_err = e
                    continue

    raise RuntimeError(
        f"Could not open audio input device "
        f"(id={dev!r}, tried rates={rates}, ch={ch_try}).\n{last_err}"
    )


def open_output_stream(
    callback: Callable,
    *,
    sample_rate: int,
    device: DeviceId = None,
    channels_prefer: int = 2,
) -> tuple[sd.OutputStream, int, int]:
    """
    Open a playback stream with fallbacks.

    Returns (stream, actual_sample_rate, actual_channels).
    Raises RuntimeError if every attempt fails.
    """
    dev: int | None
    if device is None or device == SYSTEM_AUDIO_ID:
        try:
            d = sd.default.device[1]
            dev = int(d) if d is not None and int(d) >= 0 else None
        except Exception:
            dev = None
    elif isinstance(device, int):
        dev = device
    else:
        try:
            dev = int(device)  # type: ignore[arg-type]
        except Exception:
            dev = None

    if dev is not None:
        try:
            info = sd.query_devices(dev)
            if int(info.get("max_output_channels") or 0) < 1:
                dev = None
        except Exception:
            dev = None

    max_ch = 2
    dev_sr = float(sample_rate)
    lat = 0.1
    name = ""
    try:
        info = (
            sd.query_devices(dev)
            if dev is not None
            else sd.query_devices(kind="output")
        )
        max_ch = int(info.get("max_output_channels") or 2)
        dev_sr = float(info.get("default_samplerate") or sample_rate)
        lat = float(info.get("default_high_output_latency") or 0.1)
        name = str(info.get("name") or "").lower()
    except Exception:
        pass

    is_bt = is_bluetooth_device(name)
    if is_bt or lat >= 0.15:
        blocks = (4096, 2048, 1024, 0)
    elif lat >= 0.05:
        blocks = (2048, 4096, 1024, 0)
    else:
        blocks = (1024, 2048, 0)

    rates: list[int] = []
    for r in (int(sample_rate), int(round(dev_sr)), 48000, 44100):
        if r > 0 and r not in rates:
            rates.append(r)

    if max_ch >= 2 and channels_prefer >= 2:
        ch_try = [2, 1]
    else:
        ch_try = [1]
        if max_ch >= 2:
            ch_try.append(2)

    last_err: Exception | None = None
    for ch in ch_try:
        for rate in rates:
            for blk in blocks:
                try:
                    kwargs: dict[str, Any] = dict(
                        samplerate=rate,
                        channels=ch,
                        dtype="float32",
                        latency="high",
                        callback=callback,
                        device=dev,
                    )
                    if blk > 0:
                        kwargs["blocksize"] = blk
                    stream = sd.OutputStream(**kwargs)
                    stream.start()
                    return stream, int(rate), int(ch)
                except Exception as e:
                    last_err = e
                    continue

    raise RuntimeError(
        f"Could not open audio output device "
        f"(id={dev!r}, tried rates={rates}, ch={ch_try}).\n{last_err}"
    )


def fill_output(
    outdata: np.ndarray,
    mono: np.ndarray,
    *,
    channels: int,
) -> None:
    """Write mono samples into outdata (handles mono or stereo)."""
    n = len(mono)
    frames = outdata.shape[0]
    outdata.fill(0)
    if n <= 0:
        return
    take = min(n, frames)
    if channels >= 2 and outdata.ndim > 1 and outdata.shape[1] >= 2:
        outdata[:take, 0] = mono[:take]
        outdata[:take, 1] = mono[:take]
    else:
        outdata[:take, 0] = mono[:take]
