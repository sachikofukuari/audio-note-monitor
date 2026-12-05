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
      primaryBtn.textContent = "Download for Windows (449 MB)";
    }
    if (hint) {
      hint.textContent = "Detected Windows — recommended installer highlighted below.";
    }
    cardWin?.classList.add("recommended");
  } else if (plat.includes("mac") || ua.includes("macintosh")) {
    if (primaryBtn) {
      primaryBtn.href = MAC_URL;
      primaryBtn.textContent = "Download for macOS (488 MB)";
    }
    if (hint) {
      hint.textContent = "Detected macOS — Apple Silicon installer highlighted below.";
    }
    cardMac?.classList.add("recommended");
  } else if (hint) {
    hint.textContent = "Choose macOS or Windows below.";
  }
})();
