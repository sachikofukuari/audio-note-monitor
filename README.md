<p align="center">
  <img src="docs/assets/banner.png" alt="Audio Note Monitor Banner" width="100%" />
</p>

<h1 align="center">Audio Note Monitor</h1>

<p align="center">
  <strong>Real-time Vocal & System Audio Pitch Monitor + AI Song Studio</strong><br />
  Obsidian & Pastel-Rose Liquid Glass UI for macOS & Windows
</p>

<p align="center">
  <a href="https://sachikofukuari.github.io/audio-note-monitor/"><strong>Website & Downloads</strong></a> •
  <a href="https://github.com/sachikofukuari/audio-note-monitor/releases/tag/v1.0.0"><strong>v1.0.0 Release</strong></a> •
  <a href="#features"><strong>Features</strong></a> •
  <a href="#building-from-source"><strong>Build from Source</strong></a>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/macOS-26%2B%20SwiftUI%20Liquid%20Glass-f472b6?style=flat-square&logo=apple&logoColor=white" alt="macOS 26+" />
  <img src="https://img.shields.io/badge/Windows-10%20%2F%2011%20Self--Contained-f472b6?style=flat-square&logo=windows&logoColor=white" alt="Windows 10/11" />
  <img src="https://img.shields.io/badge/Pitch%20Engine-CREPE%20%2B%20YIN-34d399?style=flat-square" alt="CREPE + YIN" />
  <img src="https://img.shields.io/badge/License-MIT-white?style=flat-square" alt="MIT License" />
</p>

---

## Downloads (`v1.0.0`)

| Platform | Package | Details | Download |
| :--- | :--- | :--- | :--- |
| **macOS** (Apple Silicon, macOS 26+) | `Audio-Note-Monitor-macOS.dmg` | **100% self-contained offline installer** (native SwiftUI `.glassEffect()` ARM64 app bundling relocatable Python 3.12, Core Audio tap helper, PyTorch MPS, CREPE, Demucs, FFmpeg, Deno — just drag to Applications) | [Download `.dmg` (488 MB)](https://github.com/sachikofukuari/audio-note-monitor/releases/download/v1.0.0/Audio-Note-Monitor-macOS.dmg) |
| **Windows 10 / 11** (64-bit Installer) | `Audio-Note-Monitor-Windows-Setup.exe` | **100% self-contained offline installer** (bundles PSF-signed Python 3.12, MSVC runtime DLLs, WebView2 Liquid Glass UI, CREPE/PyTorch, Demucs, FFmpeg, Deno) | [Download `Setup.exe`](https://github.com/sachikofukuari/audio-note-monitor/releases/download/v1.0.0/Audio-Note-Monitor-Windows-Setup.exe) |
| **Windows 10 / 11** (No-Install ZIP) | `Audio-Note-Monitor-Windows-Portable.zip` | Same 100% self-contained offline bundle — unzip and run `Audio Note Monitor.exe` | [Download Portable `.zip`](https://github.com/sachikofukuari/audio-note-monitor/releases/download/v1.0.0/Audio-Note-Monitor-Windows-Portable.zip) |
| **Checksums** | `SHA256SUMS.txt` | SHA-256 verification hashes for all release packages | [View `SHA256SUMS.txt`](https://github.com/sachikofukuari/audio-note-monitor/releases/download/v1.0.0/SHA256SUMS.txt) |

> [!NOTE]
> **Platform Notes:**
> - **macOS:** Both `Audio-Note-Monitor-macOS.dmg` and the built `Audio Note Monitor.app` bundle every dependency offline — no Homebrew, Python, FFmpeg, or Deno pre-install needed. Drag **Audio Note Monitor.app** into **Applications**. First-time launches outside the Mac App Store require right-click → **Open** (or clearing quarantine) since binaries are ad-hoc signed, plus enabling **Microphone** and **Screen & System Audio Recording** in System Settings for live capture.
> - **Windows:** Both Windows packages include every dependency offline — no PowerShell downloaders or Python pre-install needed. Because the Windows installer does not yet carry a paid OV/EV publisher certificate, Microsoft Defender SmartScreen may show a one-time **"More info → Run anyway"** prompt on first download (`windows/SIGNING.md` documents how to attach Microsoft Trusted Signing).

---

## Screenshots

<table>
  <tr>
    <td width="50%">
      <img src="docs/assets/screenshot-live.png" alt="Audio Note Monitor — Live Monitor" />
      <p align="center"><strong>Live Pitch Monitor</strong> — 120 FPS centered-needle contour, chromatic note axis, real-time FFT spectrum, and zero-driver System Audio capture</p>
    </td>
    <td width="50%">
      <img src="docs/assets/screenshot-studio.png" alt="Audio Note Monitor — Song Studio" />
      <p align="center"><strong>Song Studio</strong> — Demucs vocal isolation, CREPE pitch tracking, local library history, and trim/re-track controls</p>
    </td>
  </tr>
</table>

---

## Features

- **Real-Time Live Pitch Monitor:** Track microphone input or live desktop audio (`Core Audio` process tap on macOS 14.2+, `WASAPI Loopback` via `PyAudioWPatch` on Windows) with **zero virtual audio cables**.
- **120 Hz Smooth Piano-Roll Canvas:** Full 12-note chromatic Y-axis labels, centered-needle follow mode, gentle mouse-wheel zoom, instant click-to-scrub playback, and a toggleable 96-bin logarithmic FFT spectrum HUD.
- **Song Studio (AI Vocal Separation + Offline Pitch Tracking):** Load local audio files (`.wav`, `.mp3`, `.m4a`, `.flac`, `.ogg`, `.opus`) or `http(s)` media URLs (`yt-dlp` + bundled `Deno` EJS), strip instrumentals with **Meta Demucs (`htdemucs`)**, and extract studio-grade vocal pitch contours with **CREPE (`torchcrepe`)** + instant non-destructive **Re-Track**.
- **Cross-Platform Liquid Glass UI:**
  - **macOS 26+:** Pure SwiftUI `.glassEffect()` + `GlassEffectContainer` rendered at native Apple Silicon speed over an isolated headless NDJSON bridge (`macos-swift/` + `anm2/bridge/server.py`).
  - **Windows 10/11:** SVG `<feDisplacementMap>` chromatic aberration glass refraction hosted inside native Edge WebView2 (`pywebview`), with automatic fallback to Edge/Chrome `--app` mode and Win11 DWM Acrylic/dark titlebar integration (`anm2/bridge/web_host.py` + `anm2/webui/`).
- **Hardened Local Architecture:**
  - Per-session `secrets.token_urlsafe` bearer authentication (`X-ANM2-Token` + `HttpOnly; SameSite=Strict` cookie), `Host` & `Origin` / `Sec-Fetch-Site` DNS-rebinding & CSRF guards, strict CSP, and `Path.is_relative_to()` traversal protection.
  - Managed-directory deletion guards so deleting Song Studio history never removes user-owned audio files on disk.
  - Strict bounded buffers (`SessionRecorder`, `livePoints`, `PythonBridge` `lineBuffer`) and clean monitor/pipe/SSE teardown to prevent memory and file-descriptor leaks.

---

## Repository Layout

```text
audio-note-monitor/
├── anm2/
│   ├── bridge/          # Headless NDJSON worker & hardened localhost HTTP/SSE host
│   ├── core/            # AudioEngine, WASAPI/CoreAudio capture, CREPE, Demucs, yt-dlp, library
│   ├── webui/           # Obsidian & pastel-rose Liquid Glass web UI (Windows host)
│   └── ui/              # Legacy PyQt6 fallback UI (--pyqt)
├── macos-swift/         # Native macOS 26+ SwiftUI .glassEffect() app
├── native/              # macOS Core Audio Process Tap CLI helper (Swift)
├── packaging/           # .dmg builder + Windows offline x64 bundler scripts
├── windows/             # Win64 zero-console C launcher, NSIS installer, Authenticode helpers
├── docs/                # GitHub Pages landing & OS download site
└── tests/               # Core, bridge, WebUI host, security/leak, and packaging test suite
```

---

## Building from Source

### macOS (Apple Silicon, macOS 26+)
```bash
python3 -m pip install -r requirements.txt
bash install_app.sh              # Builds Audio Note Monitor.app -> ~/Applications & /Applications
bash packaging/build_dmg.sh      # Outputs dist/Audio-Note-Monitor-macOS.dmg
```

### Windows Bundle Cross-Build (from macOS) or Native Windows
On macOS (requires `brew install mingw-w64 makensis`):
```bash
bash packaging/build_windows_exe.sh
# Outputs:
#   dist/Audio-Note-Monitor-Windows-Setup.exe
#   dist/Audio-Note-Monitor-Windows-Portable.zip
```
To run directly from source in Python on macOS or Windows:
```bash
python3 main.py --webui
```

---

## License

Released under the [MIT License](LICENSE).
