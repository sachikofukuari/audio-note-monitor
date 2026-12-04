#!/usr/bin/env python3
"""
Assemble a 100% self-contained relocatable Apple Silicon (arm64) runtime + CLI bin:
  <dest>/runtime/   (python-build-standalone 3.12 arm64 + backend AI/DSP deps, no PyQt6)
  <dest>/bin/       (static arm64 ffmpeg, ffprobe, deno)

Caches downloads and the audited staging directory under .build_cache/macos-arm64/
so install_app.sh and build_dmg.sh stay fast while guaranteeing offline isolation.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CACHE_DIR = ROOT / ".build_cache" / "macos-arm64"
PIP_CACHE_DIR = CACHE_DIR / "pip-cache"
STAGED_DIR = CACHE_DIR / "staged"
STAMP_FILE = STAGED_DIR / ".stamp.json"

PYTHON_STANDALONE_URL = (
    "https://github.com/astral-sh/python-build-standalone/releases/download/"
    "20261201/cpython-3.12.16%2B20261201-aarch64-apple-darwin-install_only_stripped.tar.gz"
)
PYTHON_STANDALONE_TGZ = CACHE_DIR / "cpython-3.12.16+20261201-aarch64-apple-darwin-install_only_stripped.tar.gz"

FFMPEG_URL = "https://ffmpeg.martin-riedl.de/redirect/latest/macos/arm64/release/ffmpeg.zip"
FFMPEG_ZIP = CACHE_DIR / "ffmpeg-macos-arm64.zip"

FFPROBE_URL = "https://ffmpeg.martin-riedl.de/redirect/latest/macos/arm64/release/ffprobe.zip"
FFPROBE_ZIP = CACHE_DIR / "ffprobe-macos-arm64.zip"

DENO_URL = "https://github.com/denoland/deno/releases/latest/download/deno-aarch64-apple-darwin.zip"
DENO_ZIP = CACHE_DIR / "deno-aarch64-apple-darwin.zip"

MACOS_BACKEND_PACKAGES = [
    "numpy>=1.26.0",
    "scipy>=1.13.0",
    "sounddevice>=0.4.7",
    "soundfile>=0.12.1",
    "soxr>=0.4.0",
    "torch>=2.4.0",
    "torchaudio>=2.4.0",
    "torchcrepe>=0.0.22",
    "demucs>=4.0.0",
    "yt-dlp[default]>=2025.1.0",
    "yt-dlp-ejs>=0.5.0",
    "certifi",
    "packaging>=24.0",
    "Pillow>=10.0.0",
]

STAMP_SCHEMA_VERSION = 1
MACHO_MAGICS = (
    b"\xcf\xfa\xed\xfe",  # MH_MAGIC_64
    b"\xfe\xed\xfa\xcf",  # MH_CIGAM_64
    b"\xca\xfe\xba\xbe",  # FAT_MAGIC
    b"\xbe\xba\xfe\xca",  # FAT_CIGAM
)
FORBIDDEN_DYLIB_PREFIXES = ("/opt/homebrew/", "/usr/local/", "/Users/")


def _safe_rmtree(path: Path) -> None:
    if not (path.exists() or path.is_symlink()):
        return
    if path.is_symlink() or path.is_file():
        path.unlink(missing_ok=True)
        return
    stale = path.with_name(f"._stale_{path.name}_{os.getpid()}")
    if stale.exists():
        shutil.rmtree(stale, ignore_errors=True)
    try:
        os.replace(path, stale)
        shutil.rmtree(stale, ignore_errors=True)
    except OSError:
        shutil.rmtree(path, ignore_errors=True)


def _is_macho_file(path: Path) -> bool:
    if path.is_symlink() or not path.is_file():
        return False
    try:
        with path.open("rb") as fh:
            return fh.read(4) in MACHO_MAGICS
    except OSError:
        return False


def _download_cached(url: str, dest: Path, label: str, *, min_bytes: int = 100_000) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file() and dest.stat().st_size >= min_bytes:
        print(f"[cache] {label}: {dest.name} ({dest.stat().st_size / (1024 * 1024):.1f} MB)")
        return dest
    print(f"[download] {label}: {url}")
    tmp = dest.with_suffix(dest.suffix + ".tmp")
    tmp.unlink(missing_ok=True)

    # Prefer curl (uses macOS Security Keychain TLS roots reliably across Python builds; GET-only)
    curl_bin = shutil.which("curl") or "/usr/bin/curl"
    r = subprocess.run(
        [
            curl_bin,
            "-fL",
            "--retry",
            "3",
            "--connect-timeout",
            "20",
            "--max-time",
            "600",
            "-A",
            "AudioNoteMonitor-Builder/1.0",
            "-o",
            str(tmp),
            url,
        ],
        capture_output=True,
        text=True,
    )
    if r.returncode != 0 or not tmp.is_file() or tmp.stat().st_size < min_bytes:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"Failed downloading {label} from {url}: {r.stderr.strip()}")
    os.replace(tmp, dest)
    print(f"[ok] {label}: {dest.stat().st_size / (1024 * 1024):.1f} MB")
    return dest


def _extract_python_standalone(tgz_path: Path, runtime_dir: Path) -> None:
    _safe_rmtree(runtime_dir)
    tmp_extract = runtime_dir.parent / (runtime_dir.name + "_extract_tmp")
    _safe_rmtree(tmp_extract)
    tmp_extract.mkdir(parents=True, exist_ok=True)

    root_resolved = tmp_extract.resolve()
    with tarfile.open(tgz_path, "r:gz") as tf:
        for member in tf.getmembers():
            member_path = (root_resolved / member.name).resolve()
            if member_path != root_resolved and not member_path.is_relative_to(root_resolved):
                raise RuntimeError(f"Unsafe tar member path: {member.name}")
            if member.issym():
                link_target = Path(member.linkname)
                if link_target.is_absolute():
                    raise RuntimeError(f"Unsafe absolute symlink in tarball: {member.name} -> {member.linkname}")
        tf.extractall(tmp_extract, filter="tar")

    inner_python = tmp_extract / "python"
    if not (inner_python / "bin" / "python3").exists():
        raise RuntimeError(f"Unexpected python-build-standalone layout inside {tgz_path}")
    shutil.move(str(inner_python), str(runtime_dir))
    shutil.rmtree(tmp_extract, ignore_errors=True)


def _install_backend_packages(runtime_dir: Path) -> None:
    PIP_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    py_exe = runtime_dir / "bin" / "python3"
    if not py_exe.is_file():
        raise RuntimeError(f"Missing bundled python3 at {py_exe}")

    env = {
        "PATH": f"{runtime_dir / 'bin'}:/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": os.environ.get("HOME", "/tmp"),
        "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
        "PYTHONHOME": str(runtime_dir),
        "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "0",
        "PIP_CACHE_DIR": str(PIP_CACHE_DIR),
    }
    print("[pip] Installing Apple Silicon arm64 backend packages into bundled runtime...")
    subprocess.run(
        [
            "/usr/bin/arch",
            "-arm64",
            str(py_exe),
            "-m",
            "pip",
            "install",
            "--upgrade",
            "--prefer-binary",
            "--no-warn-script-location",
            *MACOS_BACKEND_PACKAGES,
        ],
        env=env,
        check=True,
    )

    # Sanity-check imports in isolated runtime environment
    verify_code = (
        "import numpy, scipy, sounddevice, soundfile, soxr, torch, torchaudio, "
        "torchcrepe, demucs, yt_dlp, yt_dlp_ejs, certifi, packaging, PIL; "
        "print('PIP_STACK_OK torch=' + torch.__version__ + ' mps=' + str(torch.backends.mps.is_available()))"
    )
    subprocess.run(
        ["/usr/bin/arch", "-arm64", str(py_exe), "-c", verify_code],
        env=env,
        check=True,
    )


def _trim_runtime(runtime_dir: Path) -> None:
    prune_paths = [
        runtime_dir / "include",
        runtime_dir / "share",
        runtime_dir / "lib" / "python3.12" / "test",
        runtime_dir / "lib" / "python3.12" / "tkinter",
        runtime_dir / "lib" / "python3.12" / "idlelib",
        runtime_dir / "lib" / "python3.12" / "turtledemo",
        runtime_dir / "lib" / "python3.12" / "pydoc_data",
        runtime_dir / "lib" / "python3.12" / "ensurepip",
        runtime_dir / "lib" / "python3.12" / "lib2to3",
        runtime_dir / "lib" / "python3.12" / "config-3.12-darwin",
        runtime_dir / "lib" / "python3.12" / "site-packages" / "torch" / "include",
        runtime_dir / "lib" / "python3.12" / "site-packages" / "torch" / "test",
        runtime_dir / "lib" / "python3.12" / "site-packages" / "torch" / "share",
    ]
    for d in prune_paths:
        if d.exists():
            shutil.rmtree(d, ignore_errors=True)

    for pat in ("tcl*", "tk*", "libtcl*", "libtk*"):
        for p in (runtime_dir / "lib").glob(pat):
            if p.is_dir() and not p.is_symlink():
                shutil.rmtree(p, ignore_errors=True)
            else:
                p.unlink(missing_ok=True)

    # Remove static archives (.a) inside runtime/lib while keeping dynamic libraries (.dylib/.so)
    for root_dir, _dirs, files in os.walk(runtime_dir / "lib"):
        for fname in files:
            if fname.endswith(".a"):
                Path(root_dir, fname).unlink(missing_ok=True)

    # Post-trim sanity check so missing runtime files (like torch/bin/torch_shm_manager) fail fast
    py_exe = runtime_dir / "bin" / "python3"
    verify_env = {
        "PATH": f"{runtime_dir / 'bin'}:/usr/bin:/bin",
        "HOME": os.environ.get("HOME", "/tmp"),
        "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
        "PYTHONHOME": str(runtime_dir),
        "PYTHONNOUSERSITE": "1",
    }
    subprocess.run(
        [
            "/usr/bin/arch",
            "-arm64",
            str(py_exe),
            "-c",
            "import numpy, scipy, sounddevice, soundfile, soxr, torch, torchaudio, torchcrepe, demucs, yt_dlp, yt_dlp_ejs, certifi, packaging, PIL; print('POST_TRIM_OK')",
        ],
        env=verify_env,
        check=True,
    )


def _unpack_single_zip_binary(zip_path: Path, binary_name: str, dest_dir: Path) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    out_path = dest_dir / binary_name
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            if Path(info.filename).name == binary_name:
                tmp = out_path.with_suffix(".tmp")
                with zf.open(info, "r") as src, tmp.open("wb") as dst:
                    shutil.copyfileobj(src, dst, length=1024 * 1024)
                tmp.chmod(0o755)
                os.replace(tmp, out_path)
                return out_path
    raise RuntimeError(f"Could not find {binary_name} inside {zip_path}")


def _verify_static_arm64_binary(bin_path: Path) -> None:
    if not bin_path.is_file() or not _is_macho_file(bin_path):
        raise RuntimeError(f"Not a valid Mach-O binary: {bin_path}")
    file_out = subprocess.check_output(["file", str(bin_path)], text=True)
    if "arm64" not in file_out:
        raise RuntimeError(f"Expected arm64 binary at {bin_path}, got: {file_out.strip()}")
    otool_out = subprocess.check_output(["otool", "-L", str(bin_path)], text=True)
    for line in otool_out.splitlines()[1:]:
        dep = line.strip().split(" ", 1)[0]
        if dep.startswith(FORBIDDEN_DYLIB_PREFIXES):
            raise RuntimeError(f"Non-relocatable dependency in {bin_path}: {dep}")


def _stage_cli_tools(bin_dir: Path) -> None:
    _safe_rmtree(bin_dir)
    bin_dir.mkdir(parents=True, exist_ok=True)

    # ffmpeg + ffprobe (fallback to host /usr/local/bin static arm64 builds only if download fails and host passes audit)
    for name, url, zpath in (
        ("ffmpeg", FFMPEG_URL, FFMPEG_ZIP),
        ("ffprobe", FFPROBE_URL, FFPROBE_ZIP),
    ):
        dest = bin_dir / name
        try:
            _download_cached(url, zpath, f"static arm64 {name}", min_bytes=5_000_000)
            _unpack_single_zip_binary(zpath, name, bin_dir)
            _verify_static_arm64_binary(dest)
        except Exception as dl_err:
            host_fallback = Path("/usr/local/bin") / name
            if host_fallback.is_file():
                print(f"[warn] Download failed ({dl_err}); checking host static arm64 {host_fallback}")
                shutil.copy2(host_fallback, dest)
                dest.chmod(0o755)
                _verify_static_arm64_binary(dest)
            else:
                raise

    # deno
    _download_cached(DENO_URL, DENO_ZIP, "static arm64 deno", min_bytes=10_000_000)
    deno_dest = _unpack_single_zip_binary(DENO_ZIP, "deno", bin_dir)
    _verify_static_arm64_binary(deno_dest)


def _audit_all_macho_dependencies(staged_dir: Path) -> int:
    macho_files: list[Path] = []
    for root_dir, _dirs, files in os.walk(staged_dir):
        for fname in files:
            p = Path(root_dir, fname)
            if _is_macho_file(p):
                macho_files.append(p)

    if not macho_files:
        raise RuntimeError(f"No Mach-O files found under {staged_dir}")

    def check_one(p: Path) -> str | None:
        r = subprocess.run(["otool", "-L", str(p)], capture_output=True, text=True)
        if r.returncode != 0:
            return f"otool failed on {p}: {r.stderr.strip()}"
        for line in r.stdout.splitlines():
            # Universal/fat Mach-O headers repeat "<path> (architecture ...):" unindented
            if not line.startswith(("\t", " ")):
                continue
            dep = line.strip().split(" ", 1)[0]
            if dep.startswith(FORBIDDEN_DYLIB_PREFIXES):
                return f"Forbidden external dylib in {p}: {dep}"
        return None

    errors: list[str] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        for err in pool.map(check_one, macho_files):
            if err:
                errors.append(err)

    if errors:
        raise RuntimeError("Mach-O portability audit failed:\n" + "\n".join(errors[:20]))
    print(f"[audit] Verified {len(macho_files)} Mach-O binaries have zero Homebrew/local dylib links")
    return len(macho_files)


def _copy_staged_to_dest(staged_dir: Path, dest_resources: Path) -> None:
    dest_resources.mkdir(parents=True, exist_ok=True)
    for sub in ("runtime", "bin"):
        src = staged_dir / sub
        dst = dest_resources / sub
        if not src.is_dir():
            raise RuntimeError(f"Missing staged directory: {src}")
        _safe_rmtree(dst)
        shutil.copytree(src, dst, symlinks=True)
    print(f"[bundle] Copied self-contained runtime + bin -> {dest_resources}")


def _stamp_valid() -> bool:
    if not STAMP_FILE.is_file():
        return False
    try:
        data = json.loads(STAMP_FILE.read_text(encoding="utf-8"))
        if data.get("schema") != STAMP_SCHEMA_VERSION:
            return False
        if data.get("packages") != MACOS_BACKEND_PACKAGES:
            return False
        for req in (
            STAGED_DIR / "runtime" / "bin" / "python3",
            STAGED_DIR / "bin" / "ffmpeg",
            STAGED_DIR / "bin" / "ffprobe",
            STAGED_DIR / "bin" / "deno",
        ):
            if not req.exists():
                return False
        return True
    except Exception:
        return False


def build_staged(*, rebuild: bool = False) -> Path:
    if not rebuild and _stamp_valid():
        print(f"[cache] Reusing audited macOS arm64 staged runtime at {STAGED_DIR}")
        return STAGED_DIR

    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    _download_cached(PYTHON_STANDALONE_URL, PYTHON_STANDALONE_TGZ, "python-build-standalone 3.12 arm64", min_bytes=10_000_000)

    _safe_rmtree(STAGED_DIR)
    STAGED_DIR.mkdir(parents=True, exist_ok=True)

    runtime_dir = STAGED_DIR / "runtime"
    bin_dir = STAGED_DIR / "bin"

    _extract_python_standalone(PYTHON_STANDALONE_TGZ, runtime_dir)
    _install_backend_packages(runtime_dir)
    _trim_runtime(runtime_dir)
    _stage_cli_tools(bin_dir)
    macho_count = _audit_all_macho_dependencies(STAGED_DIR)

    STAMP_FILE.write_text(
        json.dumps(
            {
                "schema": STAMP_SCHEMA_VERSION,
                "packages": MACOS_BACKEND_PACKAGES,
                "macho_count": macho_count,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"[ok] Built & audited staged macOS bundle at {STAGED_DIR}")
    return STAGED_DIR


def main() -> int:
    ap = argparse.ArgumentParser(description="Build self-contained macOS arm64 runtime + CLI bundle")
    ap.add_argument("--dest", type=Path, default=None, help="Destination Contents/Resources directory")
    ap.add_argument("--rebuild-cache", action="store_true", help="Force clean rebuild of staged runtime cache")
    ap.add_argument("--verify-only", action="store_true", help="Only run otool Mach-O audit on staged or --dest runtime")
    args = ap.parse_args()

    if args.verify_only:
        target = args.dest if args.dest else STAGED_DIR
        _audit_all_macho_dependencies(target)
        return 0

    staged = build_staged(rebuild=args.rebuild_cache)
    if args.dest is not None:
        _copy_staged_to_dest(staged, args.dest)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
