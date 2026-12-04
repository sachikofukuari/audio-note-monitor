#!/usr/bin/env python3
"""
Assemble a 100% self-contained offline Windows x64 bundle + portable ZIP:
  dist/AudioNoteMonitorV2-Windows/
    Audio Note Monitor V2.exe   (zero-console Win64 launcher, PSF pythonw fallback)
    Install & Launch (Windows).bat
    README.md
    main.py
    requirements-windows.txt
    anm2/                       (app + nikdelvin/liquid-glass webui, no PyQt6 required)
    windows/                    (AppIcon.ico, AudioNoteMonitorV2.pyw, sign_windows.ps1, SIGNING.md)
    runtime/                    (PSF-signed Python 3.12.10 embeddable + MSVC DLLs + all win_amd64 deps)
    bin/                        (ffmpeg.exe, ffprobe.exe, deno.exe)
"""

from __future__ import annotations

import os
import shutil
import ssl
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CACHE_DIR = ROOT / ".build_cache" / "win64"
WHEELS_DIR = CACHE_DIR / "wheels"
SDIST_DIR = CACHE_DIR / "sdist"

PYTHON_EMBED_URL = "https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-amd64.zip"
PYTHON_EMBED_ZIP = CACHE_DIR / "python-3.12.10-embed-amd64.zip"

FFMPEG_ZIP_URL = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
FFMPEG_ZIP = CACHE_DIR / "ffmpeg-release-essentials.zip"

DENO_ZIP_URL = "https://github.com/denoland/deno/releases/latest/download/deno-x86_64-pc-windows-msvc.zip"
DENO_ZIP = CACHE_DIR / "deno-x86_64-pc-windows-msvc.zip"

MAIN_WIN_PACKAGES = [
    "numpy",
    "scipy",
    "sounddevice",
    "soundfile",
    "soxr",
    "PyAudioWPatch",
    "torch",
    "torchaudio",
    "torchcrepe",
    "demucs",
    "yt-dlp[default]",
    "yt-dlp-ejs",
    "certifi",
    "packaging",
    "Pillow",
]

WEBVIEW_WIN_PACKAGES = [
    "pywebview>=5.0",
    "pythonnet",
    "clr-loader",
    "bottle",
    "typing-extensions",
    "cffi",
    "pycparser",
    "msvc-runtime",
]


def _ssl_context() -> ssl.SSLContext:
    try:
        import certifi  # type: ignore[import-not-found]

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def _download_cached(url: str, dest: Path, label: str) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file() and dest.stat().st_size > 100_000:
        print(f"[cache] {label}: {dest.name} ({dest.stat().st_size // (1024 * 1024)} MB)")
        return dest
    print(f"[download] {label}: {url}")
    tmp = dest.with_suffix(dest.suffix + ".tmp")
    ctx = _ssl_context()
    req = urllib.request.Request(url, headers={"User-Agent": "AudioNoteMonitorV2-Builder/2.2"})
    with urllib.request.urlopen(req, timeout=180, context=ctx) as resp, open(tmp, "wb") as out:
        shutil.copyfileobj(resp, out, length=1024 * 1024)
    os.replace(tmp, dest)
    print(f"[ok] {label}: {dest.stat().st_size / (1024 * 1024):.1f} MB")
    return dest


def _download_wheels() -> None:
    WHEELS_DIR.mkdir(parents=True, exist_ok=True)
    SDIST_DIR.mkdir(parents=True, exist_ok=True)

    # Clear legacy build artifacts inside wheel/sdist cache? Only fetch missing packages cleanly:
    pip_common = [
        sys.executable,
        "-m",
        "pip",
        "download",
        "-d",
        str(WHEELS_DIR),
        "--platform",
        "win_amd64",
        "--python-version",
        "312",
        "--implementation",
        "cp",
        "--abi",
        "cp312",
        "--only-binary=:all:",
    ]

    print("[pip] Resolving/caching main Windows x64 runtime + AI wheels...")
    subprocess.run(
        [
            *pip_common,
            "--extra-index-url",
            "https://download.pytorch.org/whl/cpu",
            *MAIN_WIN_PACKAGES,
        ],
        check=True,
    )

    print("[pip] Resolving/caching Windows WebView2 + VC++ runtime wheels...")
    subprocess.run(
        [
            *pip_common,
            "--no-deps",
            *WEBVIEW_WIN_PACKAGES,
        ],
        check=True,
    )

    print("[pip] Downloading pure-Python proxy-tools sdist...")
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "download",
            "-d",
            str(SDIST_DIR),
            "--no-deps",
            "--no-binary=:all:",
            "proxy-tools",
        ],
        check=True,
    )


def _safe_extract_member(zf: zipfile.ZipFile, member: zipfile.ZipInfo, dest_path: Path) -> None:
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    with zf.open(member, "r") as src, open(dest_path, "wb") as dst:
        shutil.copyfileobj(src, dst)


def _unpack_wheel(whl_path: Path, site_packages: Path, runtime_dir: Path) -> None:
    is_msvc_runtime = whl_path.name.lower().startswith("msvc_runtime-")
    sp_root = site_packages.resolve()
    rt_root = runtime_dir.resolve()
    with zipfile.ZipFile(whl_path, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            rel = info.filename.replace("\\", "/")
            parts = rel.split("/")

            # Place MSVC runtime DLLs directly beside pythonw.exe / python312.dll
            if is_msvc_runtime and Path(rel).suffix.lower() == ".dll":
                rt_target = (rt_root / Path(rel).name).resolve()
                _safe_extract_member(zf, info, rt_target)
                continue

            # Map *.data/purelib/* and *.data/platlib/* directly into site-packages
            if len(parts) >= 3 and parts[0].endswith(".data") and parts[1] in ("purelib", "platlib"):
                sub_rel = "/".join(parts[2:])
                if not sub_rel:
                    continue
                target = (sp_root / sub_rel).resolve()
            elif parts[0].endswith(".data"):
                continue
            else:
                target = (sp_root / rel).resolve()

            if not str(target).startswith(str(sp_root)):
                raise RuntimeError(f"Unsafe zip member path in {whl_path.name}: {rel}")
            _safe_extract_member(zf, info, target)


def _unpack_proxy_tools(site_packages: Path) -> None:
    archives = sorted(SDIST_DIR.glob("proxy*tools*"))
    if not archives:
        raise FileNotFoundError(f"Missing proxy-tools archive in {SDIST_DIR}")
    arch = archives[-1]
    dest_pkg = site_packages / "proxy_tools"
    dest_pkg.mkdir(parents=True, exist_ok=True)
    if arch.suffix == ".zip":
        with zipfile.ZipFile(arch, "r") as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                norm = info.filename.replace("\\", "/")
                idx = norm.find("/proxy_tools/")
                if idx != -1:
                    sub = norm[idx + len("/proxy_tools/"):]
                    _safe_extract_member(zf, info, dest_pkg / sub)
    else:
        with tarfile.open(arch, "r:*") as tf:
            for member in tf.getmembers():
                if not member.isfile():
                    continue
                norm = member.name.replace("\\", "/")
                idx = norm.find("/proxy_tools/")
                if idx != -1:
                    sub = norm[idx + len("/proxy_tools/"):]
                    out_p = dest_pkg / sub
                    out_p.parent.mkdir(parents=True, exist_ok=True)
                    src = tf.extractfile(member)
                    if src is not None:
                        with src, open(out_p, "wb") as dst:
                            shutil.copyfileobj(src, dst)


def _unpack_python_embed(runtime_dir: Path) -> None:
    runtime_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(PYTHON_EMBED_ZIP, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            target = (runtime_dir / info.filename).resolve()
            if not str(target).startswith(str(runtime_dir.resolve())):
                raise RuntimeError(f"Unsafe path in python embed zip: {info.filename}")
            _safe_extract_member(zf, info, target)

    # Replace python312._pth so site-packages, runtime dir, and app root (..) all resolve cleanly
    pth = runtime_dir / "python312._pth"
    pth.write_text(
        "python312.zip\n.\nLib\\site-packages\n..\nimport site\n",
        encoding="utf-8",
    )


def _unpack_ffmpeg_and_deno(bin_dir: Path) -> None:
    bin_dir.mkdir(parents=True, exist_ok=True)

    found_ffmpeg: set[str] = set()
    with zipfile.ZipFile(FFMPEG_ZIP, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            base = Path(info.filename).name.lower()
            if base in ("ffmpeg.exe", "ffprobe.exe"):
                _safe_extract_member(zf, info, bin_dir / base)
                found_ffmpeg.add(base)
    if found_ffmpeg != {"ffmpeg.exe", "ffprobe.exe"}:
        raise RuntimeError(f"FFmpeg archive missing expected binaries; found {found_ffmpeg}")

    found_deno = False
    with zipfile.ZipFile(DENO_ZIP, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            if Path(info.filename).name.lower() == "deno.exe":
                _safe_extract_member(zf, info, bin_dir / "deno.exe")
                found_deno = True
                break
    if not found_deno:
        raise RuntimeError("Deno archive missing deno.exe")


def _dir_size_bytes(path: Path) -> int:
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def build_bundle() -> None:
    _download_cached(PYTHON_EMBED_URL, PYTHON_EMBED_ZIP, "Python 3.12.10 embeddable x64")
    _download_cached(FFMPEG_ZIP_URL, FFMPEG_ZIP, "FFmpeg essentials x64")
    _download_cached(DENO_ZIP_URL, DENO_ZIP, "Deno Windows x64")
    _download_wheels()

    dist_dir = ROOT / "dist"
    win_pkg = dist_dir / "Audio-Note-Monitor-Windows"
    if win_pkg.exists():
        # Move aside first to avoid macOS Finder/Spotlight .DS_Store races during rmtree
        stale = dist_dir / f".stale_win_pkg_{os.getpid()}"
        if stale.exists():
            shutil.rmtree(stale, ignore_errors=True)
        os.replace(win_pkg, stale)
        shutil.rmtree(stale, ignore_errors=True)
    win_pkg.mkdir(parents=True, exist_ok=True)

    # 1. Copy app sources & compiled launcher
    shutil.copy2(ROOT / "main.py", win_pkg / "main.py")
    shutil.copy2(ROOT / "windows" / "Audio Note Monitor.exe", win_pkg / "Audio Note Monitor.exe")
    shutil.copy2(ROOT / "windows" / "requirements-windows.txt", win_pkg / "requirements-windows.txt")
    shutil.copy2(ROOT / "windows" / "Install & Launch (Windows).bat", win_pkg / "Install & Launch (Windows).bat")
    shutil.copy2(ROOT / "windows" / "README_WINDOWS.md", win_pkg / "README.md")

    shutil.copytree(
        ROOT / "anm2",
        win_pkg / "anm2",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store"),
    )
    shutil.copytree(
        ROOT / "windows",
        win_pkg / "windows",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store", "*.nsi", "*.c", "*.rc", "*.manifest", "*.exe", "*V2*"),
    )

    # 2. Populate self-contained Python runtime + wheels + MSVC DLLs
    runtime_dir = win_pkg / "runtime"
    site_packages = runtime_dir / "Lib" / "site-packages"
    site_packages.mkdir(parents=True, exist_ok=True)
    _unpack_python_embed(runtime_dir)

    wheels = sorted(WHEELS_DIR.glob("*.whl"))
    print(f"[bundle] Extracting {len(wheels)} Windows x64 wheels into runtime/Lib/site-packages...")
    for whl in wheels:
        _unpack_wheel(whl, site_packages, runtime_dir)
    _unpack_proxy_tools(site_packages)

    # 3. Populate bundled FFmpeg, FFprobe, and Deno
    bin_dir = win_pkg / "bin"
    print("[bundle] Extracting ffmpeg.exe, ffprobe.exe, and deno.exe into bin/...")
    _unpack_ffmpeg_and_deno(bin_dir)

    # 4. Verify critical self-contained runtime artifacts
    required = [
        win_pkg / "Audio Note Monitor.exe",
        win_pkg / "main.py",
        win_pkg / "windows" / "AudioNoteMonitor.pyw",
        win_pkg / "windows" / "AppIcon.ico",
        win_pkg / "anm2" / "webui" / "index.html",
        runtime_dir / "python.exe",
        runtime_dir / "pythonw.exe",
        runtime_dir / "python312._pth",
        runtime_dir / "msvcp140.dll",
        runtime_dir / "vcruntime140.dll",
        site_packages / "webview" / "__init__.py",
        site_packages / "clr_loader" / "__init__.py",
        site_packages / "proxy_tools" / "__init__.py",
        site_packages / "torch" / "__init__.py",
        site_packages / "torchcrepe" / "__init__.py",
        site_packages / "demucs" / "__init__.py",
        site_packages / "yt_dlp" / "__init__.py",
        site_packages / "pyaudiowpatch" / "__init__.py",
        bin_dir / "ffmpeg.exe",
        bin_dir / "ffprobe.exe",
        bin_dir / "deno.exe",
    ]
    missing = [str(p.relative_to(win_pkg)) for p in required if not p.is_file()]
    if missing:
        raise RuntimeError(f"Self-contained Windows bundle missing required files: {missing}")

    unpacked_mb = _dir_size_bytes(win_pkg) / (1024 * 1024)
    print(f"[bundle] Unpacked Audio-Note-Monitor-Windows size: {unpacked_mb:.1f} MB")

    # 5. Build portable ZIP
    zip_path = dist_dir / "Audio-Note-Monitor-Windows-Portable.zip"
    if zip_path.exists():
        zip_path.unlink()
    print(f"[zip] Compressing portable archive: {zip_path}...")
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for file_path in sorted(win_pkg.rglob("*")):
            if file_path.is_file():
                zf.write(file_path, arcname=str(file_path.relative_to(dist_dir)))

    zip_mb = zip_path.stat().st_size / (1024 * 1024)
    print(f"[ok] Built portable ZIP: {zip_path} ({zip_mb:.1f} MB)")


if __name__ == "__main__":
    build_bundle()
