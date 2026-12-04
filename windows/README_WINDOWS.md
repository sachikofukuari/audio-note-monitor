# Audio Note Monitor — Windows 10 & Windows 11 Edition

100% self-contained Windows release of **Audio Note Monitor** featuring:
- **Zero Pre-Installed Dependencies:** Bundles Python 3.12 (signed by the Python Software Foundation), Visual C++ 2015–2022 redistributable DLLs, `pywebview` (Edge WebView2) + automatic Edge/Chrome `--app` & default browser fallbacks, `numpy`, `scipy`, `sounddevice`, `soundfile`, `soxr`, `PyAudioWPatch`, `torch`, `torchaudio`, `torchcrepe`, `demucs`, `yt-dlp`, `FFmpeg`, `FFprobe`, and `Deno` offline inside one package.
- **Native Liquid Glass WebUI + DWM Integration:** SVG `<feDisplacementMap>` chromatic glass refraction inside Edge WebView2 with Windows 11 dark titlebar & rounded corners (`anm2/bridge/web_host.py`).
- **Zero-Driver System Audio Capture (`WASAPI Loopback`)** via `PyAudioWPatch` (`System Audio (what your PC is playing)`).
- **Zero PowerShell / Zero Runtime Downloaders:** Neither Setup nor launch spawns `powershell.exe -ExecutionPolicy Bypass` or downloads third-party binaries at first run.

---

## Option 1: Single-File Windows Installer (`Audio-Note-Monitor-Windows-Setup.exe`)

1. Copy **`Audio-Note-Monitor-Windows-Setup.exe`** to your Windows 10 / 11 PC and double-click it.
2. Installs cleanly offline to `%LOCALAPPDATA%\Audio Note Monitor` (no admin rights required) and creates Start Menu + Desktop shortcuts pointing directly to PSF-signed `runtime\pythonw.exe`.

## Option 2: No-Install Portable ZIP (`Audio-Note-Monitor-Windows-Portable.zip`)

1. Extract the complete `Audio-Note-Monitor-Windows-Portable.zip` anywhere (e.g. `C:\Apps\AudioNoteMonitor`).
2. Double-click **`Audio Note Monitor.exe`** or **`Install & Launch (Windows).bat`**.

---

## Startup Logs & Code Signing

- Crash and startup diagnostics are saved automatically to `%APPDATA%\AudioNoteMonitor\crash.log` and `%APPDATA%\AudioNoteMonitor\app.log`.
- To sign the executables with a publicly trusted Authenticode certificate (such as Microsoft Trusted Signing) so Windows Defender SmartScreen shows your verified publisher immediately, see `windows/SIGNING.md` and `windows/sign_windows.ps1`.
