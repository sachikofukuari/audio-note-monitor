<p align="center">
  <img src="docs/assets/banner.png" alt="Audio Note Monitor" width="100%" />
</p>

<h1 align="center">Audio Note Monitor</h1>

<p align="center">
  Real-time microphone and system audio pitch monitor with vocal isolation for macOS and Windows.
</p>

<p align="center">
  <a href="https://sachikofukuari.github.io/audio-note-monitor/">Website &amp; Downloads</a> •
  <a href="https://github.com/sachikofukuari/audio-note-monitor/releases/tag/v1.1.0">Downloads (v1.1.0)</a> •
  <a href="#features">Features</a> •
  <a href="#building-from-source">Build from Source</a>
</p>

---

## Downloads (`v1.1.0`)

| Platform | File | Notes | Download |
| :--- | :--- | :--- | :--- |
| **macOS** (Apple Silicon) | `Audio-Note-Monitor-macOS.dmg` | Self-contained app — open the disk image and drag to Applications | [Download `.dmg` (488 MB)](https://github.com/sachikofukuari/audio-note-monitor/releases/download/v1.1.0/Audio-Note-Monitor-macOS.dmg) |
| **Windows 10 / 11** (Installer) | `Audio-Note-Monitor-Windows-Setup.exe` | Self-contained installer with Desktop and Start Menu shortcuts | [Download `Setup.exe` (449 MB)](https://github.com/sachikofukuari/audio-note-monitor/releases/download/v1.1.0/Audio-Note-Monitor-Windows-Setup.exe) |
| **Windows 10 / 11** (Portable) | `Audio-Note-Monitor-Windows-Portable.zip` | Self-contained no-install bundle — unzip and run `Audio Note Monitor.exe` | [Download Portable `.zip` (457 MB)](https://github.com/sachikofukuari/audio-note-monitor/releases/download/v1.1.0/Audio-Note-Monitor-Windows-Portable.zip) |
| **Checksums** | `SHA256SUMS.txt` | SHA-256 verification hashes | [View `SHA256SUMS.txt`](https://github.com/sachikofukuari/audio-note-monitor/releases/download/v1.1.0/SHA256SUMS.txt) |

> [!NOTE]
> - **macOS:** First launch outside the Mac App Store may require right-click → **Open**. Enable **Microphone** and **Screen & System Audio Recording** in System Settings for live capture.
> - **Windows:** Microsoft Defender SmartScreen may show a one-time **"More info → Run anyway"** prompt because the installer is not signed with a paid certificate (`windows/SIGNING.md` explains how to sign your own build).

---

## Screenshots

<table>
  <tr>
    <td width="50%">
      <img src="docs/assets/screenshot-live.png" alt="Audio Note Monitor — Live Pitch Monitor" />
      <p align="center"><strong>Live Pitch Monitor</strong> — Follow notes in real time from your microphone or system audio.</p>
    </td>
    <td width="50%">
      <img src="docs/assets/screenshot-studio.png" alt="Audio Note Monitor — Song Studio" />
      <p align="center"><strong>Song Studio</strong> — Isolate vocals from songs and track pitch across your saved library.</p>
    </td>
  </tr>
</table>

---

## Features

- **Microphone & System Audio:** Monitor your microphone or directly capture desktop audio without setting up virtual audio cables.
- **Live Pitch & Spectrum View:** Watch detected notes on a chromatic piano-roll timeline with zoom, playback scrubbing, and an optional spectrum view.
- **Song Studio:** Open local audio files or media links, separate vocals from the mix, re-track sensitivity anytime, and keep a local library of analyzed songs.
- **Runs Locally & Stays Updated:** Everything installs in one package with no sign-in or cloud processing, and the app notifies you on launch when a new release is available so you can install it directly.

---

## Building from Source

### macOS (Apple Silicon)
```bash
python3 -m pip install -r requirements.txt
bash install_app.sh              # Builds Audio Note Monitor.app -> ~/Applications & /Applications
bash packaging/build_dmg.sh      # Outputs dist/Audio-Note-Monitor-macOS.dmg
```

### Windows Bundle (from macOS)
Requires `brew install mingw-w64 makensis`:
```bash
bash packaging/build_windows_exe.sh
# Outputs dist/Audio-Note-Monitor-Windows-Setup.exe & dist/Audio-Note-Monitor-Windows-Portable.zip
```

### Run from Python Source
```bash
python3 main.py --webui
```

---

## License

Released under the [MIT License](LICENSE).
