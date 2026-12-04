(() => {
  const RELEASE_BASE = "https://github.com/sachikofukuari/audio-note-monitor/releases/download/v1.0.0/";
  const MAC_URL = `${RELEASE_BASE}Audio-Note-Monitor-macOS.dmg`;
  const WIN_SETUP_URL = `${RELEASE_BASE}Audio-Note-Monitor-Windows-Setup.exe`;

  const primaryBtn = document.getElementById("primaryDownloadBtn");
  const hint = document.getElementById("detectedOsHint");
  const cardMac = document.getElementById("cardMac");
  const cardWin = document.getElementById("cardWinSetup");

  const ua = (navigator.userAgent || "").toLowerCase();
  const plat = (navigator.userAgentData?.platform || navigator.platform || "").toLowerCase();

  if (plat.includes("win") || ua.includes("windows")) {
    if (primaryBtn) {
      primaryBtn.href = WIN_SETUP_URL;
      primaryBtn.textContent = "Download for Windows (Setup.exe · 449 MB)";
    }
    if (hint) {
      hint.textContent = "Detected Windows — highlighted the offline self-contained Setup installer.";
    }
    cardWin?.classList.add("recommended");
  } else if (plat.includes("mac") || ua.includes("macintosh")) {
    if (primaryBtn) {
      primaryBtn.href = MAC_URL;
      primaryBtn.textContent = "Download for macOS (.dmg · 488 MB)";
    }
    if (hint) {
      hint.textContent = "Detected macOS — highlighted the self-contained Apple Silicon Liquid Glass .dmg.";
    }
    cardMac?.classList.add("recommended");
  } else if (hint) {
    hint.textContent = "Select macOS (.dmg) or Windows 10/11 (Setup.exe / Portable .zip) below.";
  }
})();
