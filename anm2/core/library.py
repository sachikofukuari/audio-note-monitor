"""
Persistent library for Separate Audio Tracking & V1 migration.

Caches downloads by video id, stores job history atomically (pitch + audio paths),
uses zero-decode metadata probing on open, and cleanly imports/merges V1 history.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import numpy as np

from .paths import CACHE_DIR, LEGACY_OFFLINE_DIR, OFFLINE_DIR
from .pipeline import DATA_DIR, OfflineJobResult, ensure_data_dir, probe_audio_info

HISTORY_FILE = "history.json"
CACHE_DIR_NAME = "cache"
_HISTORY_LOCK = threading.Lock()


def _safe_video_id(video_id: str) -> str:
    """Sanitize a remote video ID for safe filesystem paths and globs."""
    cleaned = re.sub(r"[^A-Za-z0-9_-]", "_", str(video_id or "").strip())
    return cleaned.strip("._-")[:80]


def library_root() -> Path:
    return ensure_data_dir()


def cache_dir() -> Path:
    d = library_root() / CACHE_DIR_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d


def history_path() -> Path:
    return library_root() / HISTORY_FILE


def _clip_key(start_s: float | None, end_s: float | None) -> str:
    if start_s is None and end_s is None:
        return "full"
    a = int(round(float(start_s or 0.0)))
    b = "end" if end_s is None else str(int(round(float(end_s))))
    return f"{a}-{b}"


@dataclass
class HistoryEntry:
    entry_id: str
    video_id: str
    url: str
    title: str
    clip_start: float | None
    clip_end: float | None
    duration: float
    sample_rate: int
    full_mix: str
    acapella: str | None
    pitch_json: str | None
    created_at: float
    updated_at: float

    def display_label(self) -> str:
        clip = ""
        if self.clip_start is not None or self.clip_end is not None:
            def fmt(s: float | None) -> str:
                if s is None:
                    return "end"
                m = int(s // 60)
                sec = s % 60
                return f"{m}:{sec:04.1f}" if sec else f"{m}:00"
            clip = f"  [{fmt(self.clip_start)}–{fmt(self.clip_end)}]"
        return f"{self.title}{clip}"


def _scan_pitch_sidecars(root_dir: Path | None = None) -> list[HistoryEntry]:
    """Build history entries from existing *.pitch.json files."""
    root = root_dir or library_root()
    found: list[HistoryEntry] = []
    if not root.is_dir():
        return found
    for p in root.glob("*.pitch.json"):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            full_p = Path(str(data.get("full_mix") or ""))
            if not full_p.is_file():
                cand = p.name.replace(".pitch.json", ".mp3")
                full_p = root / cand
                if not full_p.is_file():
                    for alt in root.glob(p.name.replace(".pitch.json", "") + ".*"):
                        if alt.suffix.lower() in (".mp3", ".wav", ".m4a", ".flac", ".ogg") and "acapella" not in alt.name:
                            full_p = alt
                            break
            if not full_p.is_file():
                continue
            aca = data.get("acapella")
            aca_p = Path(aca) if aca else None
            if aca_p and not aca_p.is_file():
                aca_p = None
            mtime = p.stat().st_mtime
            found.append(
                HistoryEntry(
                    entry_id=str(uuid.uuid4()),
                    video_id=str(data.get("id") or ""),
                    url=str(data.get("url") or data.get("webpage_url") or ""),
                    title=str(data.get("title") or full_p.stem),
                    clip_start=data.get("clip_start"),
                    clip_end=data.get("clip_end"),
                    duration=float(data.get("duration") or 0),
                    sample_rate=int(data.get("sample_rate") or 44100),
                    full_mix=str(full_p),
                    acapella=str(aca_p) if aca_p else None,
                    pitch_json=str(p),
                    created_at=mtime,
                    updated_at=mtime,
                )
            )
        except Exception:
            continue
    return found


def _parse_history_file(path: Path) -> list[HistoryEntry]:
    out: list[HistoryEntry] = []
    if not path.is_file():
        return out
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        items = raw.get("entries") if isinstance(raw, dict) else raw
        for d in items or []:
            try:
                out.append(
                    HistoryEntry(
                        entry_id=str(
                            d.get("entry_id") or d.get("id") or uuid.uuid4()
                        ),
                        video_id=str(d.get("video_id") or ""),
                        url=str(d.get("url") or ""),
                        title=str(d.get("title") or "Untitled"),
                        clip_start=d.get("clip_start"),
                        clip_end=d.get("clip_end"),
                        duration=float(d.get("duration") or 0),
                        sample_rate=int(d.get("sample_rate") or 44100),
                        full_mix=str(d.get("full_mix") or ""),
                        acapella=d.get("acapella"),
                        pitch_json=d.get("pitch_json"),
                        created_at=float(d.get("created_at") or 0),
                        updated_at=float(d.get("updated_at") or 0),
                    )
                )
            except Exception:
                continue
    except Exception:
        return []
    return out


def load_history() -> list[HistoryEntry]:
    path = history_path()
    with _HISTORY_LOCK:
        out = _parse_history_file(path)

    if not out:
        scanned = _scan_pitch_sidecars()
        if scanned:
            save_history(scanned)
            out = scanned

    out.sort(key=lambda e: e.updated_at or e.created_at, reverse=True)
    return out


def save_history(entries: list[HistoryEntry]) -> None:
    """Atomically save library history index."""
    path = history_path()
    payload = {
        "version": 1,
        "entries": [asdict(e) for e in entries],
    }
    with _HISTORY_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        os.replace(tmp, path)


def _near_clip(a: float | None, b: float | None) -> bool:
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    return abs(float(a) - float(b)) < 0.6


def find_history_entry(
    video_id: str,
    start_s: float | None,
    end_s: float | None,
) -> HistoryEntry | None:
    """Exact match on video + clip window (rounded to ~0.5s)."""
    for e in load_history():
        if e.video_id != video_id:
            continue
        if _near_clip(e.clip_start, start_s) and _near_clip(e.clip_end, end_s):
            if e.full_mix and Path(e.full_mix).is_file():
                return e
    return None


def find_cached_full_mix(video_id: str) -> Path | None:
    """Look for a previously downloaded full-mix for this video id."""
    safe_id = _safe_video_id(video_id)
    if not safe_id:
        return None
    root = library_root().resolve()
    cache = cache_dir().resolve()
    candidates: list[Path] = []
    for folder in (cache, root):
        candidates.extend(folder.glob(f"{safe_id}.*"))
        candidates.extend(folder.glob(f"*_{safe_id}_full.mp3"))
        candidates.extend(folder.glob(f"*_{safe_id}_full.wav"))
        candidates.extend(folder.glob(f"*_{safe_id}.mp3"))
    preferred = (cache / f"{safe_id}_full.mp3").resolve()
    if preferred.is_relative_to(cache) and preferred.is_file() and preferred.stat().st_size > 4096:
        return preferred
    for p in sorted(candidates, key=lambda x: x.stat().st_mtime, reverse=True):
        try:
            rp = p.resolve()
        except Exception:
            continue
        if not (rp.is_relative_to(cache) or rp.is_relative_to(root)):
            continue
        if not rp.is_file():
            continue
        if rp.suffix.lower() not in (".mp3", ".wav", ".m4a", ".webm", ".opus"):
            continue
        if rp.stat().st_size < 4096:
            continue
        name = rp.name.lower()
        if "_clip" in name or "acapella" in name or name.endswith(".pitch.json"):
            continue
        return rp
    return None


def cache_full_mix(video_id: str, src: Path) -> Path:
    """Copy full mix into cache/{id}_full.<ext> for reuse."""
    safe_id = _safe_video_id(video_id)
    if not safe_id:
        return src
    cache = cache_dir().resolve()
    ext = re.sub(r"[^A-Za-z0-9.]", "", src.suffix.lower()) or ".mp3"
    if not ext.startswith("."):
        ext = f".{ext}"
    dst = (cache / f"{safe_id}_full{ext}").resolve()
    if not dst.is_relative_to(cache):
        return src
    if src.resolve() == dst:
        return dst
    try:
        if not dst.is_file() or dst.stat().st_size != src.stat().st_size:
            shutil.copy2(src, dst)
        return dst
    except Exception:
        return src


def register_job_result(
    result: OfflineJobResult,
    *,
    video_id: str | None = None,
    pitch_path: Path | None = None,
) -> HistoryEntry:
    meta = result.meta or {}
    vid = str(video_id or meta.get("id") or "")
    now = time.time()
    clip_start = meta.get("clip_start")
    clip_end = meta.get("clip_end")
    entries = load_history()
    existing = None
    for e in entries:
        if e.video_id == vid and e.full_mix == str(result.full_mix_path):
            existing = e
            break
        if (
            vid
            and e.video_id == vid
            and _near_clip(e.clip_start, clip_start)
            and _near_clip(e.clip_end, clip_end)
        ):
            existing = e
            break

    pitch = str(pitch_path) if pitch_path else None
    if pitch is None:
        cand = Path(result.full_mix_path).with_suffix(".pitch.json")
        if cand.is_file():
            pitch = str(cand)

    if existing:
        existing.title = result.title
        existing.url = result.source_url
        existing.duration = float(meta.get("duration") or existing.duration)
        existing.sample_rate = int(result.sample_rate)
        existing.full_mix = str(result.full_mix_path)
        existing.acapella = str(result.acapella_path) if result.acapella_path else None
        existing.pitch_json = pitch
        existing.updated_at = now
        entry = existing
    else:
        entry = HistoryEntry(
            entry_id=str(uuid.uuid4()),
            video_id=vid,
            url=result.source_url,
            title=result.title,
            clip_start=float(clip_start) if clip_start is not None else None,
            clip_end=float(clip_end) if clip_end is not None else None,
            duration=float(meta.get("duration") or 0),
            sample_rate=int(result.sample_rate),
            full_mix=str(result.full_mix_path),
            acapella=str(result.acapella_path) if result.acapella_path else None,
            pitch_json=pitch,
            created_at=now,
            updated_at=now,
        )
        entries.insert(0, entry)

    save_history(entries)
    return entry


def load_entry_as_result(entry: HistoryEntry) -> OfflineJobResult:
    """Rebuild OfflineJobResult from a history entry + pitch JSON using fast metadata probe."""
    full = Path(entry.full_mix)
    if not full.is_file():
        raise FileNotFoundError(f"Cached mix missing: {full}")

    aca_path = Path(entry.acapella) if entry.acapella else None
    if aca_path and not aca_path.is_file():
        aca_path = None

    full_t = np.zeros(0, dtype=np.float64)
    full_midi = np.zeros(0, dtype=np.float64)
    aca_t = aca_midi = None
    full_raw = aca_raw = None
    sr = entry.sample_rate
    extra_meta: dict[str, Any] = {}

    pitch_p = Path(entry.pitch_json) if entry.pitch_json else full.with_suffix(".pitch.json")
    if pitch_p.is_file():
        data = json.loads(pitch_p.read_text(encoding="utf-8"))
        sr = int(data.get("sample_rate") or sr)
        if data.get("crepe_sensitivity") is not None:
            extra_meta["crepe_sensitivity"] = float(data["crepe_sensitivity"])
        if data.get("decoder_version") is not None:
            extra_meta["decoder_version"] = int(data["decoder_version"])

        def _arr(key_t: str, key_m: str):
            ts = data.get(key_t) or []
            ms = data.get(key_m) or []
            t = np.asarray(ts, dtype=np.float64)
            m = np.array(
                [np.nan if v is None else float(v) for v in ms], dtype=np.float64
            )
            return t, m

        def _raw_dict(key_r: str) -> dict[str, np.ndarray] | None:
            d = data.get(key_r)
            if isinstance(d, dict) and d.get("hz"):
                out = {
                    "raw_hz": np.asarray(d["hz"], dtype=np.float64),
                    "raw_conf": np.asarray(d["conf"], dtype=np.float64),
                    "raw_rms": np.asarray(d["rms"], dtype=np.float64),
                }
                if d.get("odd") is not None:
                    out["raw_odd"] = np.asarray(d["odd"], dtype=np.float64)
                if d.get("sub") is not None:
                    out["raw_sub"] = np.asarray(d["sub"], dtype=np.float64)
                return out
            return None

        full_t, full_midi = _arr("full_t", "full_midi")
        full_raw = _raw_dict("full_raw")
        if data.get("acapella_t") is not None:
            aca_t, aca_midi = _arr("acapella_t", "acapella_midi")
            aca_raw = _raw_dict("acapella_raw")
        if data.get("acapella") and Path(data["acapella"]).is_file():
            aca_path = Path(data["acapella"])

    try:
        dur, sr_a = probe_audio_info(full)
        sr = sr_a
    except Exception:
        dur = entry.duration

    return OfflineJobResult(
        title=entry.title,
        source_url=entry.url,
        full_mix_path=full,
        acapella_path=aca_path,
        sample_rate=sr,
        full_t=full_t,
        full_midi=full_midi,
        acapella_t=aca_t,
        acapella_midi=aca_midi,
        meta={
            "id": entry.video_id,
            "duration": dur,
            "clip_start": entry.clip_start,
            "clip_end": entry.clip_end,
            "webpage_url": entry.url,
            "from_history": True,
            **extra_meta,
        },
        full_raw=full_raw,
        acapella_raw=aca_raw,
    )


def storage_size_bytes() -> int:
    total = 0
    root = library_root()
    for p in root.rglob("*"):
        if p.is_file():
            try:
                total += p.stat().st_size
            except Exception:
                pass
    return total


def format_bytes(n: int | float) -> str:
    val = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if val < 1024:
            return f"{val:.0f} {unit}" if unit == "B" else f"{val:.1f} {unit}"
        val /= 1024.0
    return f"{val:.1f} TB"


def clear_storage(*, keep_history_file: bool = False) -> int:
    """Delete all cached media + history. Returns bytes freed (approx)."""
    root = library_root()
    before = storage_size_bytes()
    for p in list(root.iterdir()):
        try:
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
            elif p.is_file():
                if keep_history_file and p.name == HISTORY_FILE:
                    continue
                p.unlink(missing_ok=True)
        except Exception:
            pass
    if not keep_history_file:
        save_history([])
    ensure_data_dir()
    cache_dir()
    after = storage_size_bytes()
    return max(0, before - after)


clear_all_data = clear_storage


def _is_managed_storage_path(p: Path) -> bool:
    """Return True only when p resolves strictly inside OFFLINE_DIR or CACHE_DIR."""
    try:
        rp = p.resolve()
        roots = (OFFLINE_DIR.resolve(), CACHE_DIR.resolve(), library_root().resolve())
        return any(rp != r and rp.is_relative_to(r) for r in roots)
    except Exception:
        return False


def remove_history_entry(entry_id: str, *, delete_files: bool = False) -> None:
    entries = load_history()
    keep: list[HistoryEntry] = []
    for e in entries:
        if e.entry_id != entry_id:
            keep.append(e)
            continue
        if delete_files:
            for path_s in (e.full_mix, e.acapella, e.pitch_json):
                if not path_s:
                    continue
                try:
                    cand = Path(path_s)
                    # Never delete original user files stored outside app-managed library/cache dirs
                    if _is_managed_storage_path(cand):
                        cand.unlink(missing_ok=True)
                except Exception:
                    pass
    save_history(keep)


def _rewrite_legacy_path(
    raw_path: str | None,
    legacy_dir: Path,
    v2_dir: Path,
) -> str | None:
    """Rewrite a V1 offline file path string to the corresponding V2 location."""
    if not raw_path:
        return None
    s = str(raw_path)
    legacy_variants = {str(legacy_dir)}
    try:
        legacy_variants.add(str(legacy_dir.resolve()))
    except Exception:
        pass
    target_str = str(v2_dir)
    for old_prefix in legacy_variants:
        if s.startswith(old_prefix):
            return target_str + s[len(old_prefix) :]
    p = Path(s)
    # Fallback by filename in V2 offline or cache
    for cand in (v2_dir / p.name, v2_dir / CACHE_DIR_NAME / p.name):
        if cand.is_file():
            return str(cand)
    return s


def import_v1_history(
    *,
    legacy_dir: Path | None = None,
    target_dir: Path | None = None,
) -> dict[str, int]:
    """
    Copy missing media & sidecars from V1 offline directory into V2, rewrite legacy
    paths inside copied .pitch.json files and history entries, and merge deduplicated
    entries into V2's history.json.
    """
    src_root = Path(legacy_dir) if legacy_dir is not None else LEGACY_OFFLINE_DIR
    dst_root = Path(target_dir) if target_dir is not None else library_root()

    if not src_root.is_dir():
        return {"entries_added": 0, "files_copied": 0, "already_present": 0}

    dst_root.mkdir(parents=True, exist_ok=True)
    files_copied = 0
    copied_sidecars: list[Path] = []

    for item in src_root.rglob("*"):
        if not item.is_file():
            continue
        if item.name in (".DS_Store", HISTORY_FILE) or item.name.endswith(".tmp"):
            continue
        rel = item.relative_to(src_root)
        dest = dst_root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.exists():
            shutil.copy2(item, dest)
            files_copied += 1
            if dest.name.endswith(".pitch.json"):
                copied_sidecars.append(dest)

    # Rewrite embedded V1 paths inside newly copied .pitch.json sidecars
    old_prefix = str(src_root)
    new_prefix = str(dst_root)
    try:
        old_resolved = str(src_root.resolve())
    except Exception:
        old_resolved = old_prefix

    for sidecar in copied_sidecars:
        try:
            data = json.loads(sidecar.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                changed = False
                for k in ("full_mix", "acapella"):
                    val = data.get(k)
                    if isinstance(val, str):
                        rewritten = _rewrite_legacy_path(val, src_root, dst_root)
                        if rewritten != val:
                            data[k] = rewritten
                            changed = True
                    if isinstance(data.get(k), str) and old_resolved in data[k]:
                        data[k] = data[k].replace(old_resolved, new_prefix)
                        changed = True
                if changed:
                    tmp = sidecar.with_name(f"{sidecar.name}.{os.getpid()}.tmp")
                    tmp.write_text(json.dumps(data), encoding="utf-8")
                    os.replace(tmp, sidecar)
        except Exception:
            continue

    # Load V1 entries (explicit history.json + any orphaned sidecars)
    v1_entries = _parse_history_file(src_root / HISTORY_FILE)
    v1_sidecars = _scan_pitch_sidecars(src_root)
    known_v1_mix_names = {Path(e.full_mix).name for e in v1_entries if e.full_mix}
    for sc in v1_sidecars:
        if sc.full_mix and Path(sc.full_mix).name not in known_v1_mix_names:
            v1_entries.append(sc)

    # Load current V2 history
    v2_hist_file = dst_root / HISTORY_FILE
    existing_entries = _parse_history_file(v2_hist_file)
    if not existing_entries:
        existing_entries = _scan_pitch_sidecars(dst_root)

    existing_mix_names = {
        Path(e.full_mix).name for e in existing_entries if e.full_mix
    }

    entries_added = 0
    already_present = 0

    for old_e in v1_entries:
        new_full = _rewrite_legacy_path(old_e.full_mix, src_root, dst_root) or ""
        if not new_full or not Path(new_full).is_file():
            continue
        new_aca = _rewrite_legacy_path(old_e.acapella, src_root, dst_root)
        if new_aca and not Path(new_aca).is_file():
            new_aca = None
        new_pitch = _rewrite_legacy_path(old_e.pitch_json, src_root, dst_root)
        if new_pitch and not Path(new_pitch).is_file():
            new_pitch = None

        mix_name = Path(new_full).name
        is_dup = mix_name in existing_mix_names
        if not is_dup and old_e.video_id:
            for ex in existing_entries:
                if (
                    ex.video_id == old_e.video_id
                    and _near_clip(ex.clip_start, old_e.clip_start)
                    and _near_clip(ex.clip_end, old_e.clip_end)
                ):
                    is_dup = True
                    break

        if is_dup:
            already_present += 1
            continue

        migrated = HistoryEntry(
            entry_id=old_e.entry_id or str(uuid.uuid4()),
            video_id=old_e.video_id,
            url=old_e.url,
            title=old_e.title,
            clip_start=old_e.clip_start,
            clip_end=old_e.clip_end,
            duration=old_e.duration,
            sample_rate=old_e.sample_rate,
            full_mix=new_full,
            acapella=new_aca,
            pitch_json=new_pitch,
            created_at=old_e.created_at,
            updated_at=old_e.updated_at or old_e.created_at or time.time(),
        )
        existing_entries.append(migrated)
        existing_mix_names.add(mix_name)
        entries_added += 1

    existing_entries.sort(key=lambda e: e.updated_at or e.created_at, reverse=True)
    # Atomic write directly to target dst_root (supports custom target_dir in tests!)
    payload = {"version": 1, "entries": [asdict(e) for e in existing_entries]}
    with _HISTORY_LOCK:
        tmp = v2_hist_file.with_name(f"{v2_hist_file.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        os.replace(tmp, v2_hist_file)

    return {
        "entries_added": entries_added,
        "files_copied": files_copied,
        "already_present": already_present,
    }
