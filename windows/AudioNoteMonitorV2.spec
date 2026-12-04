# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller Standalone Windows App Spec for Audio Note Monitor V2.0
Build from project root on Windows:
    pyinstaller --noconfirm --clean windows/AudioNoteMonitorV2.spec
Produces:
    dist/Audio Note Monitor V2/Audio Note Monitor V2.exe
"""

from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).resolve().parent
ICON_PATH = ROOT / "windows" / "AppIcon.ico"

datas = [
    (str(ROOT / "anm2" / "webui"), "anm2/webui"),
    (str(ROOT / "anm2" / "ui" / "checkmark.png"), "anm2/ui"),
]
if ICON_PATH.is_file():
    datas.append((str(ICON_PATH), "windows"))

for pkg in ("torchcrepe", "demucs", "yt_dlp_ejs", "certifi"):
    try:
        datas += collect_data_files(pkg)
    except Exception:
        pass

hiddenimports = [
    "anm2.bridge",
    "anm2.bridge.server",
    "anm2.bridge.web_host",
    "webview",
    "sounddevice",
    "soundfile",
    "soxr",
    "pyaudiowpatch",
    "pyqtgraph",
    "torchcrepe",
    "demucs",
    "demucs.apply",
    "demucs.pretrained",
    "demucs.htdemucs",
    "yt_dlp",
    "yt_dlp_ejs",
    "certifi",
]
try:
    hiddenimports += collect_submodules("yt_dlp_ejs")
except Exception:
    pass

a = Analysis(
    [str(ROOT / "main.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "IPython", "notebook"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Audio Note Monitor V2",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    icon=str(ICON_PATH) if ICON_PATH.is_file() else None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="Audio Note Monitor V2",
)
