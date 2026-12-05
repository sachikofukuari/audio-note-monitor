(() => {
  const NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"];
  const MIDI_MIN = 12;
  const CHART_MIDI_MAX = 115;

  const ICONS = {
    waveform: '<svg class="svg-ico" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M2 8h2l1.5-4.5L8 12.5 10.5 5l1.5 3h2"/></svg>',
    speaker: '<svg class="svg-ico" viewBox="0 0 16 16" fill="currentColor"><path d="M2 5.8v4.4h2.8l3.7 3V2.8L4.8 5.8H2zm8.8-.3a.7.7 0 0 1 1 .1 4.2 4.2 0 0 1 0 4.8.7.7 0 1 1-1.1-.8 2.8 2.8 0 0 0 0-3.2.7.7 0 0 1 .1-.9zm2-1.8a.7.7 0 0 1 1 .1 6.7 6.7 0 0 1 0 8.4.7.7 0 1 1-1.1-.9 5.3 5.3 0 0 0 0-6.6.7.7 0 0 1 .1-1z"/></svg>',
    speakerSlash: '<svg class="svg-ico" viewBox="0 0 16 16" fill="currentColor"><path d="M2 5.8v4.4h2.8l3.7 3V2.8L4.8 5.8H2z"/><path d="M10.4 5.6l3.4 3.4-.9.9-3.4-3.4.9-.9zm3.4 0l-.9-.9-3.4 3.4.9.9 3.4-3.4z"/></svg>',
    mic: '<svg class="svg-ico" viewBox="0 0 16 16" fill="currentColor"><rect x="6" y="2" width="4" height="7" rx="2"/><path d="M4.2 7.2a3.8 3.8 0 0 0 7.6 0h1.4a5.2 5.2 0 0 1-4.5 5.15V14h2v1.3H5.3V14h2v-1.65A5.2 5.2 0 0 1 2.8 7.2h1.4z"/></svg>',
    stop: '<svg class="svg-ico" viewBox="0 0 16 16" fill="currentColor"><rect x="3.5" y="3.5" width="9" height="9" rx="1.8"/></svg>',
    checkCircle: '<svg class="svg-ico rose" viewBox="0 0 16 16" fill="currentColor"><path d="M8 1.5a6.5 6.5 0 1 0 0 13 6.5 6.5 0 0 0 0-13zm2.9 4.8-3.6 3.9-2-2 .9-.9 1.1 1.1 2.7-3 .9.9z"/></svg>',
    circle: '<svg class="svg-ico dim" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5"><circle cx="8" cy="8" r="5.5"/></svg>',
    trash: '<svg class="svg-ico" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M3 4.5h10M6 4.5V3h4v1.5M4.8 4.5l.6 8.5h5.2l.6-8.5"/></svg>',
  };

  const state = {
    mode: "live",
    sidebarOpen: false,
    bridgeConnected: false,
    inputDevices: [],
    outputDevices: [],
    selectedInputKey: "__system__",
    selectedOutputKey: "default",
    outputVolume: 80,
    isRecording: false,
    isLivePlaying: false,
    livePoints: [],
    livePlayhead: 0,
    liveAudioMax: 0,
    liveNote: { note: "—", freqHz: null, cents: 0, midiF: null },
    rmsLevel: 0,
    btWarning: false,
    backendSummary: "Initializing…",
    acapellaMode: true,
    sensitivity: 20,
    highpassHz: 90,
    spectrumVisible: true,
    spectrumFreqs: [],
    spectrumMags: [],
    liveFollow: true,
    liveLockZoom: false,
    liveXRange: [0, 15],
    liveYRange: [45, 81],

    offlineSession: null,
    activeHistoryId: "",
    useAcapella: true,
    offlinePlaying: false,
    offlinePlayhead: 0,
    studioFollow: true,
    studioLockZoom: false,
    studioXRange: [0, 30],
    studioYRange: [45, 81],
    studioReadout: { note: "—", freqHz: null, cents: 0, midiF: null },
    jobBusy: false,
    jobPercent: 0,
    jobMessage: "",
    activeJobToken: null,
    jobTokenCounter: 0,

    history: [],
    historyFilter: "",
    storageLabel: "0 MB",
    healthItems: [],
    updateInfo: { state: "checking", summary: "Checking tools…", details: "" },
    appUpdate: {
      state: "idle",
      current_version: "1.1.2",
      latest_version: "",
      release_notes: "",
      release_url: "https://github.com/sachikofukuari/audio-note-monitor/releases",
      can_auto_install: true,
      should_prompt: false,
      progress: 0,
      summary: "v1.1.2",
      details: "",
      error: "",
    },
    dismissedPromptVersion: "",

    liveAnchorT: 0,
    liveAnchorMs: 0,
    offlineAnchorT: 0,
    offlineAnchorMs: 0,
  };

  const ANM2_TOKEN = document.querySelector('meta[name="anm2-token"]')?.content || "";
  function apiPost(url, payload) {
    const headers = { "X-ANM2-Token": ANM2_TOKEN };
    const opts = { method: "POST", headers };
    if (payload !== undefined) {
      headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(payload);
    }
    return fetch(url, opts);
  }

  let reqCounter = 0;
  function sendCmd(cmd, extra = {}) {
    reqCounter += 1;
    return apiPost("/api/cmd", { cmd, id: `w${reqCounter}`, ...extra })
      .catch((err) => console.error("cmd error:", err));
  }

  function midiToNoteName(midi) {
    const r = Math.round(midi);
    const idx = ((r % 12) + 12) % 12;
    const oct = Math.floor(r / 12) - 1;
    return `${NOTE_NAMES[idx]}${oct}`;
  }

  function midiToFreq(midi) {
    return 440.0 * Math.pow(2.0, (midi - 69.0) / 12.0);
  }

  function isCNote(midi) {
    return ((midi % 12) + 12) % 12 === 0;
  }

  function isNatural(midi) {
    const m = ((midi % 12) + 12) % 12;
    return m === 0 || m === 2 || m === 4 || m === 5 || m === 7 || m === 9 || m === 11;
  }

  function formatSeconds(sec) {
    if (!Number.isFinite(sec) || sec < 0) return "0:00";
    const w = Math.floor(sec);
    return `${Math.floor(w / 60)}:${String(w % 60).padStart(2, "0")}`;
  }

  function formatPrecise(sec) {
    if (!Number.isFinite(sec) || sec < 0) return "0.00 s";
    return `${sec.toFixed(2)} s`;
  }

  function centeredFollowRange(playhead, span) {
    const safeSpan = Math.max(1.0, span);
    const half = safeSpan * 0.5;
    return [playhead - half, playhead + half];
  }

  function scrollZoomFactor(deltaY, isPixelMode, vertical = false) {
    if (isPixelMode) {
      const clamped = Math.max(-36, Math.min(36, deltaY));
      return Math.exp(-clamped * (vertical ? 0.0038 : 0.0045));
    }
    const clamped = Math.max(-1.5, Math.min(1.5, deltaY));
    return Math.exp(-clamped * (vertical ? 0.055 : 0.07));
  }

  function visibleAxisNotes(yRange, plotH) {
    const lo = Math.max(MIDI_MIN, Math.floor(yRange[0]));
    const hi = Math.min(CHART_MIDI_MAX, Math.ceil(yRange[1]));
    const pxPer = plotH / Math.max(1.0, yRange[1] - yRange[0]);
    const out = [];
    for (let m = lo; m <= hi; m++) {
      if (pxPer >= 10.5) out.push(m);
      else if (pxPer >= 6.5 && isNatural(m)) out.push(m);
      else if (((m % 12) + 12) % 12 === 0 || ((m % 12) + 12) % 12 === 7) out.push(m);
    }
    return out;
  }

  function displayPlayhead() {
    const now = performance.now();
    if (state.mode === "live") {
      if (!(state.isRecording || state.isLivePlaying) || state.liveAnchorMs <= 0) return state.livePlayhead;
      const dt = Math.min(0.05, Math.max(0, (now - state.liveAnchorMs) / 1000.0));
      return state.liveAnchorT + dt;
    }
    if (!state.offlinePlaying || state.offlineAnchorMs <= 0) return state.offlinePlayhead;
    const dt = Math.min(0.05, Math.max(0, (now - state.offlineAnchorMs) / 1000.0));
    const dur = state.offlineSession ? state.offlineSession.duration : state.offlineAnchorT + dt;
    return Math.min(dur, state.offlineAnchorT + dt);
  }

  function activeXRange() {
    const base = state.mode === "live" ? state.liveXRange : state.studioXRange;
    const follow = state.mode === "live" ? state.liveFollow : state.studioFollow;
    const animating = state.mode === "live" ? (state.isRecording || state.isLivePlaying) : state.offlinePlaying;
    if (follow && (animating || (state.mode === "studio" && state.offlineSession && state.offlinePlayhead > 0.01))) {
      return centeredFollowRange(displayPlayhead(), base[1] - base[0]);
    }
    return base;
  }

  function readoutAt(t, pts) {
    if (!pts || !pts.length) return { note: "—", freqHz: null, cents: 0, midiF: null };
    let lo = 0, hi = pts.length - 1;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (pts[mid][0] < t) lo = mid + 1;
      else hi = mid;
    }
    let best = lo;
    if (lo > 0 && Math.abs(pts[lo - 1][0] - t) < Math.abs(pts[lo][0] - t)) best = lo - 1;
    const [ptT, midi] = pts[best];
    if (Math.abs(ptT - t) > 0.25 || midi === null) return { note: "—", freqHz: null, cents: 0, midiF: null };
    const hz = midiToFreq(midi);
    const mi = Math.round(midi);
    return { note: midiToNoteName(mi), freqHz: hz, cents: (midi - mi) * 100.0, midiF: midi };
  }

  function fitYToRange(pts, xRange, isLive) {
    const vals = [];
    for (const [t, m] of pts) {
      if (t >= xRange[0] && t <= xRange[1] && m !== null) vals.push(m);
    }
    let next = [45, 81];
    if (vals.length) {
      const lo = Math.min(...vals);
      const hi = Math.max(...vals);
      const pad = Math.max(4.0, (hi - lo) * 0.16);
      const y0 = Math.max(MIDI_MIN, lo - pad);
      const y1 = Math.min(CHART_MIDI_MAX, hi + pad);
      next = [y0, Math.max(y0 + 10, y1)];
    }
    if (isLive) state.liveYRange = next;
    else state.studioYRange = next;
  }

  const $ = (id) => document.getElementById(id);
  const pitchCanvas = $("pitchCanvas");
  const specCanvas = $("spectrumCanvas");

  function updateChrome() {
    $("modeLiveBtn").classList.toggle("active", state.mode === "live");
    $("modeStudioBtn").classList.toggle("active", state.mode === "studio");
    $("sidebarToggleBtn").classList.toggle("hidden", state.mode !== "studio");
    $("librarySidebar").classList.toggle("collapsed", !(state.mode === "studio" && state.sidebarOpen));

    $("liveDockRow").classList.toggle("hidden", state.mode !== "live");
    $("studioTransportRow").classList.toggle("hidden", state.mode !== "studio" || !state.offlineSession);
    $("studioSourceCard").classList.toggle("hidden", state.mode !== "studio");
    $("rmsGroup").style.display = state.mode === "live" ? "flex" : "none";
    specCanvas.classList.toggle("hidden", !(state.mode === "live" && state.spectrumVisible));

    const outDev = state.outputDevices.find((d) => d.key === state.selectedOutputKey);
    $("outputNameText").textContent = outDev ? outDev.name : "Default";
    $("volumeSlider").value = state.outputVolume;
    $("volumePct").textContent = `${Math.round(state.outputVolume)}%`;
    $("muteBtn").classList.toggle("muted", state.outputVolume <= 1);
    $("muteBtn").innerHTML = state.outputVolume <= 1 ? ICONS.speakerSlash : ICONS.speaker;

    const inDev = state.inputDevices.find((d) => d.key === state.selectedInputKey);
    $("inputDeviceLabel").textContent = inDev ? inDev.name : "Select Input";

    $("liveStartStopBtn").innerHTML = state.isRecording
      ? `${ICONS.stop}<span>Stop</span>`
      : `${ICONS.mic}<span>Start</span>`;
    $("liveVocalBtn").textContent = state.acapellaMode ? "Acapella" : "Full Mix";
    $("livePlayBtn").textContent = state.isLivePlaying ? "Pause" : "Play";
    $("livePlayBtn").disabled = state.liveAudioMax <= 0.05;
    $("liveFollowBtn").classList.toggle("inactive", !state.liveFollow);
    $("liveLockBtn").classList.toggle("inactive", !state.liveLockZoom);

    if (state.offlineSession) {
      $("studioVocalBtn").textContent = state.offlineSession.hasAcapella && state.useAcapella ? "Acapella" : "Full Mix";
      $("studioVocalBtn").disabled = !(state.offlineSession.hasAcapella && state.offlineSession.hasFullMix);
      $("retrackBtn").classList.toggle("hidden", !state.offlineSession.canReTrack);
    } else {
      $("retrackBtn").classList.add("hidden");
    }
    $("studioPlayBtn").textContent = state.offlinePlaying ? "Pause" : "Play";
    $("studioFollowBtn").classList.toggle("inactive", !state.studioFollow);
    $("studioLockBtn").classList.toggle("inactive", !state.studioLockZoom);

    $("downloadTrackBtn").classList.toggle("hidden", state.jobBusy);
    $("cancelJobBtn").classList.toggle("hidden", !state.jobBusy);
    const showProg = state.jobBusy || (state.jobPercent > 0 && state.jobPercent < 100);
    const pctClamped = Math.max(0, Math.min(100, Number(state.jobPercent || 0)));
    $("jobProgressRow").classList.toggle("hidden", !showProg);
    $("jobProgressFill").style.width = `${pctClamped}%`;
    $("jobProgressPct").textContent = `${Math.round(pctClamped)}%`;
    $("jobMessageText").textContent = state.jobMessage;

    $("btWarningPill").classList.toggle("hidden", !(state.mode === "live" && state.btWarning));

    if (!state.bridgeConnected) {
      $("statusLabel").textContent = "Starting…";
      $("statusDot").style.background = "var(--amber)";
    } else if (["downloading", "verifying", "installing", "restarting"].includes(state.appUpdate.state)) {
      $("statusLabel").textContent = `Updating ${Math.round(state.appUpdate.progress || 0)}%`;
      $("statusDot").style.background = "var(--rose-accent)";
    } else if (state.appUpdate.state === "update_available" && state.appUpdate.latest_version) {
      $("statusLabel").textContent = `Update v${state.appUpdate.latest_version}`;
      $("statusDot").style.background = "var(--rose-accent)";
    } else if (state.updateInfo.state === "offline" || state.appUpdate.state === "offline") {
      $("statusLabel").textContent = "Offline · Ready";
      $("statusDot").style.background = "var(--amber)";
    } else {
      $("statusLabel").textContent = "Ready";
      $("statusDot").style.background = "var(--emerald)";
    }

    renderAppUpdateUI();

    $("backendSummaryText").textContent = state.backendSummary;
    syncSliders();
    renderTopHUD();
    renderHistory();
    renderPopovers();

    if (window.ANM2LiquidGlass) {
      document.querySelectorAll(".lg-surface").forEach((el) => window.ANM2LiquidGlass.redrawGlass(el));
    }
  }

  function syncSliders() {
    document.querySelectorAll("input[type='range'].rose-slider").forEach((el) => {
      const min = Number(el.min || 0);
      const max = Number(el.max || 100);
      const val = Number(el.value || 0);
      const pct = Math.max(0, Math.min(100, ((val - min) / Math.max(1, max - min)) * 100));
      el.style.setProperty("--pct", `${pct}%`);
    });
  }

  function renderTopHUD() {
    const curT = displayPlayhead();
    if (state.mode === "studio") {
      const s = state.offlineSession;
      $("topTitleIcon").innerHTML = ICONS.waveform;
      $("topTitleText").textContent = s ? s.title : "Song Studio — Ready";
      $("topDurationText").textContent = s ? `${formatPrecise(curT)} / ${formatSeconds(s.duration)}` : "0.00 s / 0:00";
      $("topPtsText").textContent = s ? `· ${s.voicedCount} pts` : "";
      $("topPtsText").classList.toggle("hidden", !s);
    } else {
      const inDev = state.inputDevices.find((d) => d.key === state.selectedInputKey);
      $("topTitleIcon").innerHTML = state.selectedInputKey === "__system__" ? ICONS.speaker : ICONS.mic;
      $("topTitleText").textContent = inDev ? inDev.name : "Live Audio";
      $("topDurationText").textContent = `${formatPrecise(curT)} / ${formatSeconds(state.liveAudioMax)}`;
      $("topPtsText").classList.add("hidden");
    }

    const r = state.mode === "live" ? state.liveNote : state.studioReadout;
    $("heroNote").textContent = r.note || "—";
    $("heroNote").classList.toggle("dim", !r.freqHz);
    $("heroHz").textContent = r.freqHz ? `${r.freqHz.toFixed(1)} Hz` : "— Hz";

    if (r.freqHz) {
      const c = Math.max(-50, Math.min(50, r.cents || 0));
      $("centsDot").classList.remove("hidden");
      $("centsDot").style.left = `${50 + (c / 50) * 44}%`;
      const inTune = Math.abs(r.cents) <= 15;
      $("centsDot").style.background = inTune ? "var(--emerald)" : "var(--rose-accent)";
      $("centsText").textContent = `${r.cents >= 0 ? "+" : ""}${Math.round(r.cents)} ¢`;
      $("centsText").style.color = inTune ? "var(--emerald)" : "var(--text-secondary)";
    } else {
      $("centsDot").classList.add("hidden");
      $("centsText").textContent = "Cents";
      $("centsText").style.color = "var(--text-secondary)";
    }

    const norm = Math.max(0, Math.min(1, state.rmsLevel * 8.5));
    $("rmsFill").style.width = `${Math.max(4, norm * 56)}px`;
    $("rmsFill").style.background = norm > 0.7 ? "var(--rose-accent)" : "var(--emerald)";
    $("liveBadge").textContent = state.isRecording ? "LIVE" : "IDLE";
    $("liveBadge").style.color = state.isRecording ? "var(--rose-accent)" : "var(--text-secondary)";
  }

  function renderHistory() {
    const q = state.historyFilter.trim().toLowerCase();
    const list = q ? state.history.filter((h) => h.title.toLowerCase().includes(q) || h.url.toLowerCase().includes(q)) : state.history;
    $("historyMetaLabel").textContent = `${state.history.length} songs · ${state.storageLabel}`;
    const host = $("historyList");
    host.innerHTML = "";
    if (!list.length) {
      const empty = document.createElement("div");
      empty.className = "history-empty";
      empty.innerHTML = `${ICONS.waveform}<strong style="font-size:13px;color:var(--text-primary);">No Saved Songs</strong><span style="font-size:11.5px;">Track a YouTube URL or local audio file in Song Studio to save it here.</span>`;
      host.appendChild(empty);
      return;
    }

    for (const item of list) {
      const row = document.createElement("button");
      row.className = `history-row${item.entry_id === state.activeHistoryId ? " active" : ""}`;
      row.innerHTML = `
        <span class="rose">${ICONS.waveform}</span>
        <div style="min-width:0;flex:1;">
          <div class="history-title"></div>
          <div class="history-sub"></div>
        </div>
        <span class="history-del" title="Delete Song">${ICONS.trash}</span>
      `;
      row.querySelector(".history-title").textContent = item.title;
      const clipTxt = item.clip_start != null
        ? ` · ${formatSeconds(item.clip_start)}–${item.clip_end != null ? formatSeconds(item.clip_end) : "end"}`
        : "";
      row.querySelector(".history-sub").textContent = `${formatSeconds(item.duration)}${item.has_acapella ? " · Acapella" : ""}${clipTxt}`;
      row.addEventListener("click", (e) => {
        if (e.target.closest(".history-del")) {
          e.stopPropagation();
          sendCmd("history_remove", { entry_id: item.entry_id, delete_files: true });
          return;
        }
        state.mode = "studio";
        state.sidebarOpen = true;
        state.activeHistoryId = item.entry_id;
        $("urlInput").value = item.url;
        sendCmd("history_open", { entry_id: item.entry_id });
        updateChrome();
      });
      host.appendChild(row);
    }
  }

  function renderPopovers() {
    const outHost = $("outputList");
    outHost.innerHTML = "";
    for (const d of state.outputDevices) {
      const btn = document.createElement("button");
      btn.className = "pop-item";
      const active = d.key === state.selectedOutputKey;
      btn.innerHTML = `${active ? ICONS.checkCircle : ICONS.circle}<span></span>`;
      btn.querySelector("span").textContent = d.name;
      btn.addEventListener("click", () => {
        state.selectedOutputKey = d.key;
        sendCmd("set_output_device", { device_id: d.key, device_name: d.name });
        $("outputPopover").classList.add("hidden");
        updateChrome();
      });
      outHost.appendChild(btn);
    }

    const inHost = $("inputList");
    inHost.innerHTML = "";
    for (const d of state.inputDevices) {
      const btn = document.createElement("button");
      btn.className = "pop-item";
      const active = d.key === state.selectedInputKey;
      btn.innerHTML = `${active ? ICONS.checkCircle : ICONS.circle}<span></span>`;
      btn.querySelector("span").textContent = d.name;
      btn.addEventListener("click", () => {
        state.selectedInputKey = d.key;
        sendCmd("save_prefs", { patch: { device_id: d.key, device_name: d.name } });
        if (state.isRecording) {
          sendCmd("live_stop");
          sendCmd("live_start", { device_id: d.key, device_name: d.name, acapella_mode: state.acapellaMode, sensitivity: state.sensitivity, highpass_hz: state.highpassHz });
        }
        $("inputPopover").classList.add("hidden");
        updateChrome();
      });
      inHost.appendChild(btn);
    }
  }

  function drawCanvas() {
    const dpr = window.devicePixelRatio || 1;
    const rect = pitchCanvas.getBoundingClientRect();
    if (rect.width > 10 && rect.height > 10) {
      const pw = Math.round(rect.width * dpr);
      const ph = Math.round(rect.height * dpr);
      if (pitchCanvas.width !== pw || pitchCanvas.height !== ph) {
        pitchCanvas.width = pw;
        pitchCanvas.height = ph;
      }
      const ctx = pitchCanvas.getContext("2d");
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, rect.width, rect.height);

      const rightAxisW = 104;
      const bottomAxisH = 24;
      const plotW = Math.max(120, rect.width - rightAxisW);
      const plotH = Math.max(120, rect.height - bottomAxisH);

      const xRange = activeXRange();
      const yRange = state.mode === "live" ? state.liveYRange : state.studioYRange;
      const xSpan = Math.max(0.1, xRange[1] - xRange[0]);
      const ySpan = Math.max(1.0, yRange[1] - yRange[0]);
      const pxPer = plotH / ySpan;

      const notes = visibleAxisNotes(yRange, plotH);
      ctx.textBaseline = "middle";
      ctx.textAlign = "center";
      for (const m of notes) {
        const y = plotH - ((m - yRange[0]) / ySpan) * plotH;
        if (y < 6 || y > plotH - 4) continue;
        const cNote = isCNote(m);
        const nat = isNatural(m);
        ctx.strokeStyle = cNote ? "rgba(244,114,182,0.24)" : nat ? "rgba(255,255,255,0.065)" : "rgba(255,255,255,0.032)";
        ctx.lineWidth = cNote ? 1.0 : 0.5;
        ctx.beginPath();
        ctx.moveTo(0, y);
        ctx.lineTo(plotW, y);
        ctx.stroke();

        const fs = cNote ? 11 : pxPer >= 14 ? 10 : 8.5;
        ctx.font = `${cNote ? 600 : 400} ${fs}px ui-monospace, Consolas, monospace`;
        if (y >= 58) {
          ctx.fillStyle = cNote ? "rgba(251,207,232,0.92)" : nat ? "rgba(255,255,255,0.72)" : "rgba(255,255,255,0.44)";
          ctx.fillText(midiToNoteName(m), plotW + 24, y);
          const hz = midiToFreq(m);
          ctx.fillStyle = "rgba(255,255,255,0.52)";
          ctx.fillText(hz >= 100 ? hz.toFixed(0) : hz.toFixed(1), plotW + 74, y);
        }
      }

      ctx.strokeStyle = "rgba(255,255,255,0.10)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(plotW, 0);
      ctx.lineTo(plotW, plotH);
      ctx.stroke();

      const nice = [0.5, 1, 2, 5, 10, 15, 30, 60, 120];
      const tStep = nice.find((s) => s >= xSpan / 7.0) || 120;
      const firstT = Math.max(0, Math.ceil(xRange[0] / tStep) * tStep);
      ctx.font = "500 10px ui-monospace, Consolas, monospace";
      for (let t = firstT; t <= xRange[1]; t += tStep) {
        const x = ((t - xRange[0]) / xSpan) * plotW;
        if (x < 12 || x > plotW - 12) continue;
        ctx.strokeStyle = "rgba(255,255,255,0.065)";
        ctx.lineWidth = 0.6;
        ctx.beginPath();
        ctx.moveTo(x, 0);
        ctx.lineTo(x, plotH);
        ctx.stroke();
        ctx.fillStyle = "rgba(255,255,255,0.52)";
        ctx.fillText(t >= 60 ? formatSeconds(t) : tStep < 1 ? `${t.toFixed(1)}s` : `${Math.round(t)}s`, x, plotH + 12);
      }

      const pts = state.mode === "live" ? state.livePoints : (state.offlineSession ? state.offlineSession.points : []);
      if (pts.length >= 2) {
        const step = Math.max(1, Math.floor(pts.length / 2800));
        const trace = () => {
          ctx.beginPath();
          let pen = false, prevT = 0;
          for (let i = 0; i < pts.length; i += step) {
            const [ptT, m] = pts[i];
            if (ptT < xRange[0] - 0.5 || ptT > xRange[1] + 0.5 || m === null) { pen = false; continue; }
            if (pen && ptT - prevT > 0.35) pen = false;
            const x = ((ptT - xRange[0]) / xSpan) * plotW;
            const y = Math.max(-8, Math.min(plotH + 8, plotH - ((m - yRange[0]) / ySpan) * plotH));
            if (pen) ctx.lineTo(x, y);
            else { ctx.moveTo(x, y); pen = true; }
            prevT = ptT;
          }
        };
        ctx.lineCap = "round";
        ctx.lineJoin = "round";
        ctx.strokeStyle = "rgba(244,114,182,0.32)";
        ctx.lineWidth = 6;
        trace();
        ctx.stroke();
        ctx.strokeStyle = "#fbcfe8";
        ctx.lineWidth = 2;
        trace();
        ctx.stroke();
      }

      // Centered playhead needle + golden pitch dot & floating readout tag
      const playT = displayPlayhead();
      if (playT >= xRange[0] && playT <= xRange[1]) {
        const nx = ((playT - xRange[0]) / xSpan) * plotW;
        ctx.strokeStyle = "rgba(251,191,36,0.88)";
        ctx.lineWidth = 1.5;
        ctx.beginPath();
        ctx.moveTo(nx, 0);
        ctx.lineTo(nx, plotH);
        ctx.stroke();

        const r = state.mode === "live" ? state.liveNote : state.studioReadout;
        if (r.midiF != null && r.freqHz != null) {
          const py = plotH - ((r.midiF - yRange[0]) / ySpan) * plotH;
          if (py >= 14 && py <= plotH - 14) {
            ctx.fillStyle = "#fbbf24";
            ctx.strokeStyle = "#ffffff";
            ctx.lineWidth = 1.4;
            ctx.beginPath();
            ctx.arc(nx, py, 4.5, 0, Math.PI * 2);
            ctx.fill();
            ctx.stroke();

            const tag = `${r.note} · ${r.freqHz.toFixed(1)} Hz`;
            const rightSide = nx < plotW - 130;
            ctx.font = "600 11px -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif";
            ctx.textAlign = rightSide ? "left" : "right";
            ctx.fillStyle = "rgba(255,255,255,0.95)";
            ctx.fillText(tag, rightSide ? nx + 12 : nx - 12, Math.max(18, py - 14));
          }
        }
      }
    }

    if (state.mode === "live" && state.spectrumVisible) {
      const sRect = specCanvas.getBoundingClientRect();
      if (sRect.width > 10 && sRect.height > 10) {
        const sw = Math.round(sRect.width * dpr);
        const sh = Math.round(sRect.height * dpr);
        if (specCanvas.width !== sw || specCanvas.height !== sh) {
          specCanvas.width = sw;
          specCanvas.height = sh;
        }
        const sctx = specCanvas.getContext("2d");
        sctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        sctx.clearRect(0, 0, sRect.width, sRect.height);
        const fs = state.spectrumFreqs, ms = state.spectrumMags;
        const minL = Math.log10(25), maxL = Math.log10(8000);
        if (fs.length >= 4 && fs.length === ms.length) {
          sctx.beginPath();
          sctx.moveTo(0, sRect.height);
          for (let i = 0; i < fs.length; i++) {
            const f = Math.max(25, Math.min(8000, fs[i]));
            const x = ((Math.log10(f) - minL) / (maxL - minL)) * sRect.width;
            const norm = Math.max(0, Math.min(1, (ms[i] + 95) / 85));
            const y = sRect.height - 16 - norm * (sRect.height - 24);
            sctx.lineTo(x, y);
          }
          sctx.lineTo(sRect.width, sRect.height);
          sctx.closePath();
          const grad = sctx.createLinearGradient(0, 0, 0, sRect.height);
          grad.addColorStop(0, "rgba(244,114,182,0.45)");
          grad.addColorStop(1, "rgba(244,114,182,0.04)");
          sctx.fillStyle = grad;
          sctx.fill();

          sctx.beginPath();
          for (let i = 0; i < fs.length; i++) {
            const f = Math.max(25, Math.min(8000, fs[i]));
            const x = ((Math.log10(f) - minL) / (maxL - minL)) * sRect.width;
            const norm = Math.max(0, Math.min(1, (ms[i] + 95) / 85));
            const y = sRect.height - 16 - norm * (sRect.height - 24);
            if (i === 0) sctx.moveTo(x, y);
            else sctx.lineTo(x, y);
          }
          sctx.strokeStyle = "rgba(251,207,232,0.9)";
          sctx.lineWidth = 1.5;
          sctx.stroke();
        } else {
          sctx.font = "500 11px -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif";
          sctx.textAlign = "left";
          sctx.textBaseline = "middle";
          sctx.fillStyle = "rgba(255,255,255,0.35)";
          sctx.fillText("FFT Spectrum · listening…", 16, sRect.height * 0.5);
        }

        sctx.font = "400 9px ui-monospace, Consolas, monospace";
        sctx.textAlign = "center";
        sctx.textBaseline = "middle";
        sctx.fillStyle = "rgba(255,255,255,0.42)";
        for (const tick of [50, 100, 250, 500, 1000, 2000, 4000]) {
          const x = ((Math.log10(tick) - minL) / (maxL - minL)) * sRect.width;
          sctx.fillText(tick >= 1000 ? `${tick / 1000}k` : String(tick), x, sRect.height - 7);
        }
      }
    }

    if (state.isRecording || state.isLivePlaying || state.offlinePlaying) {
      renderTopHUD();
    }
    requestAnimationFrame(drawCanvas);
  }

  let dragState = null;
  pitchCanvas.addEventListener("wheel", (e) => {
    e.preventDefault();
    if (state.mode === "live") state.liveFollow = false;
    else state.studioFollow = false;

    const rect = pitchCanvas.getBoundingClientRect();
    const plotW = Math.max(120, rect.width - 104);
    const plotH = Math.max(120, rect.height - 24);
    const lx = e.clientX - rect.left;
    const ly = e.clientY - rect.top;
    const xR = state.mode === "live" ? state.liveXRange : state.studioXRange;
    const yR = state.mode === "live" ? state.liveYRange : state.studioYRange;
    const xSpan = xR[1] - xR[0], ySpan = yR[1] - yR[0];
    const precise = e.deltaMode === 0 && Math.abs(e.deltaY) >= 4;
    const normDelta = e.deltaMode === 0 ? -e.deltaY / 10.0 : (e.deltaY > 0 ? -1.0 : 1.0);

    if (e.altKey || e.ctrlKey || e.metaKey) {
      const lock = state.mode === "live" ? state.liveLockZoom : state.studioLockZoom;
      if (lock) return;
      const f = scrollZoomFactor(normDelta, precise, true);
      const nSpan = Math.max(6, Math.min(CHART_MIDI_MAX - MIDI_MIN, ySpan * f));
      const af = 1 - Math.max(0, Math.min(1, ly / plotH));
      const aM = yR[0] + af * ySpan;
      const ny0 = Math.max(MIDI_MIN, Math.min(CHART_MIDI_MAX - nSpan, aM - af * nSpan));
      if (state.mode === "live") state.liveYRange = [ny0, ny0 + nSpan];
      else state.studioYRange = [ny0, ny0 + nSpan];
    } else {
      const f = scrollZoomFactor(normDelta, precise, false);
      const maxSpan = Math.max(15, state.mode === "live" ? Math.max(15, state.liveAudioMax) : (state.offlineSession?.duration || 30));
      const nSpan = Math.max(1.5, Math.min(maxSpan, xSpan * f));
      const af = Math.max(0, Math.min(1, lx / plotW));
      const aT = xR[0] + af * xSpan;
      const nx0 = Math.max(0, Math.min(Math.max(0, maxSpan - nSpan), aT - af * nSpan));
      if (state.mode === "live") state.liveXRange = [nx0, nx0 + nSpan];
      else state.studioXRange = [nx0, nx0 + nSpan];
    }
    updateChrome();
  }, { passive: false });

  pitchCanvas.addEventListener("mousedown", (e) => {
    dragState = {
      x: e.clientX,
      y: e.clientY,
      moved: false,
      xR: [...(state.mode === "live" ? state.liveXRange : state.studioXRange)],
      yR: [...(state.mode === "live" ? state.liveYRange : state.studioYRange)],
    };
  });

  window.addEventListener("mousemove", (e) => {
    if (!dragState) return;
    const dx = e.clientX - dragState.x;
    const dy = e.clientY - dragState.y;
    if (!dragState.moved && Math.hypot(dx, dy) < 5) return;
    dragState.moved = true;

    if (state.mode === "live") state.liveFollow = false;
    else state.studioFollow = false;

    const rect = pitchCanvas.getBoundingClientRect();
    const plotW = Math.max(120, rect.width - 104);
    const plotH = Math.max(120, rect.height - 24);
    const xSpan = dragState.xR[1] - dragState.xR[0];
    const ySpan = dragState.yR[1] - dragState.yR[0];
    const maxT = Math.max(xSpan, state.mode === "live" ? Math.max(15, state.liveAudioMax) : (state.offlineSession?.duration || 30));
    const nx0 = Math.max(0, Math.min(maxT - xSpan, dragState.xR[0] - (dx / plotW) * xSpan));
    if (state.mode === "live") state.liveXRange = [nx0, nx0 + xSpan];
    else state.studioXRange = [nx0, nx0 + xSpan];

    const lock = state.mode === "live" ? state.liveLockZoom : state.studioLockZoom;
    if (!lock) {
      const ny0 = Math.max(MIDI_MIN, Math.min(CHART_MIDI_MAX - ySpan, dragState.yR[0] + (dy / plotH) * ySpan));
      if (state.mode === "live") state.liveYRange = [ny0, ny0 + ySpan];
      else state.studioYRange = [ny0, ny0 + ySpan];
    }
  });

  window.addEventListener("mouseup", (e) => {
    if (!dragState) return;
    const wasMoved = dragState.moved;
    dragState = null;
    if (!wasMoved) {
      const rect = pitchCanvas.getBoundingClientRect();
      const plotW = Math.max(120, rect.width - 104);
      const lx = e.clientX - rect.left;
      if (lx >= 0 && lx <= plotW) {
        const cur = activeXRange();
        const t = Math.max(0, cur[0] + (lx / plotW) * (cur[1] - cur[0]));
        if (state.mode === "live") {
          state.livePlayhead = t;
          state.liveAnchorT = t;
          state.liveAnchorMs = performance.now();
          if (state.isLivePlaying) sendCmd("live_seek", { t });
          state.liveNote = readoutAt(t, state.livePoints);
        } else {
          state.offlinePlayhead = t;
          state.offlineAnchorT = t;
          state.offlineAnchorMs = performance.now();
          if (state.offlinePlaying) sendCmd("offline_seek", { t });
          if (state.offlineSession) state.studioReadout = readoutAt(t, state.offlineSession.points);
        }
        renderTopHUD();
      }
    }
  });

  pitchCanvas.addEventListener("dblclick", () => fitAllActive());

  function fitAllActive() {
    if (state.mode === "live") {
      state.liveFollow = false;
      const maxT = Math.max(12, state.liveAudioMax, state.livePoints.length ? state.livePoints[state.livePoints.length - 1][0] : 12);
      state.liveXRange = [0, maxT];
      fitYToRange(state.livePoints, state.liveXRange, true);
    } else if (state.offlineSession) {
      state.studioFollow = false;
      state.studioXRange = [0, Math.max(1, state.offlineSession.duration)];
      fitYToRange(state.offlineSession.points, state.studioXRange, false);
    }
    updateChrome();
  }

  function openPopoverNear(popEl, anchorEl) {
    document.querySelectorAll(".popover").forEach((p) => p !== popEl && p.classList.add("hidden"));
    popEl.classList.toggle("hidden");
    if (popEl.classList.contains("hidden")) return;
    const r = anchorEl.getBoundingClientRect();
    const popW = Math.max(280, popEl.offsetWidth || 300);
    const maxRight = window.innerWidth - 116;
    const left = Math.min(maxRight - popW, Math.max(12, r.left - (popEl.id === "tuningPopover" ? 120 : 0)));
    popEl.style.left = `${left}px`;
    if (r.top > window.innerHeight * 0.5) {
      popEl.style.top = "auto";
      popEl.style.bottom = `${window.innerHeight - r.top + 8}px`;
    } else {
      popEl.style.bottom = "auto";
      popEl.style.top = `${r.bottom + 8}px`;
    }
    if (window.ANM2LiquidGlass) window.ANM2LiquidGlass.redrawGlass(popEl);
  }

  document.addEventListener("mousedown", (e) => {
    if (!e.target.closest(".popover") && !e.target.closest("#outputLineBtn") && !e.target.closest("#inputDeviceBtn") && !e.target.closest("#tuningBtn")) {
      document.querySelectorAll(".popover").forEach((p) => p.classList.add("hidden"));
    }
  });

  $("modeLiveBtn").onclick = () => { state.mode = "live"; state.sidebarOpen = false; updateChrome(); };
  $("modeStudioBtn").onclick = () => { state.mode = "studio"; state.sidebarOpen = true; updateChrome(); };
  $("sidebarToggleBtn").onclick = () => { state.sidebarOpen = !state.sidebarOpen; updateChrome(); };
  $("outputLineBtn").onclick = () => openPopoverNear($("outputPopover"), $("outputLineBtn"));
  $("inputDeviceBtn").onclick = () => openPopoverNear($("inputPopover"), $("inputDeviceBtn"));
  $("tuningBtn").onclick = () => openPopoverNear($("tuningPopover"), $("tuningBtn"));
  $("refreshOutputsBtn").onclick = () => sendCmd("list_devices", { refresh: true });
  $("refreshInputsBtn").onclick = () => sendCmd("list_devices", { refresh: true });

  $("volumeSlider").oninput = (e) => {
    state.outputVolume = Math.round(Number(e.target.value));
    $("volumePct").textContent = `${state.outputVolume}%`;
    syncSliders();
    sendCmd("set_volume", { volume: state.outputVolume / 100.0 });
  };
  $("muteBtn").onclick = () => {
    state.outputVolume = state.outputVolume > 0 ? 0 : 80;
    sendCmd("set_volume", { volume: state.outputVolume / 100.0 });
    updateChrome();
  };

  $("liveStartStopBtn").onclick = () => {
    if (state.isRecording) sendCmd("live_stop");
    else {
      const dev = state.inputDevices.find((d) => d.key === state.selectedInputKey);
      sendCmd("live_start", { device_id: state.selectedInputKey, device_name: dev ? dev.name : "", acapella_mode: state.acapellaMode, sensitivity: state.sensitivity, highpass_hz: state.highpassHz });
    }
  };
  $("liveVocalBtn").onclick = () => { state.acapellaMode = !state.acapellaMode; sendCmd("live_config", { acapella_mode: state.acapellaMode }); sendCmd("save_prefs", { patch: { acapella_mode: state.acapellaMode } }); updateChrome(); };
  $("livePlayBtn").onclick = () => {
    if (state.isLivePlaying) sendCmd("live_pause");
    else sendCmd("live_play", { t: state.livePlayhead, volume: state.outputVolume / 100.0, output_device_id: state.selectedOutputKey });
  };
  $("liveFollowBtn").onclick = () => { state.liveFollow = !state.liveFollow; if (state.liveFollow) state.liveXRange = centeredFollowRange(state.livePlayhead, state.liveXRange[1] - state.liveXRange[0]); updateChrome(); };
  $("liveFitBtn").onclick = fitAllActive;
  $("liveLockBtn").onclick = () => { state.liveLockZoom = !state.liveLockZoom; sendCmd("save_prefs", { patch: { lock_zoom: state.liveLockZoom } }); updateChrome(); };
  $("spectrumToggleBtn").onclick = () => { state.spectrumVisible = !state.spectrumVisible; updateChrome(); };
  $("liveClearBtn").onclick = () => { state.livePoints = []; state.livePlayhead = 0; state.liveAudioMax = 0; sendCmd("live_clear"); updateChrome(); };

  $("gateSlider").oninput = (e) => { state.sensitivity = Math.round(Number(e.target.value)); $("gateVal").textContent = String(state.sensitivity); syncSliders(); sendCmd("live_config", { sensitivity: state.sensitivity }); };
  $("hpSlider").oninput = (e) => { state.highpassHz = Math.round(Number(e.target.value) / 5) * 5; $("hpVal").textContent = `${state.highpassHz} Hz`; syncSliders(); sendCmd("live_config", { highpass_hz: state.highpassHz }); };

  function nextJobToken() {
    state.jobTokenCounter += 1;
    return `j${state.jobTokenCounter}`;
  }

  $("studioVocalBtn").onclick = () => {
    state.useAcapella = !state.useAcapella;
    if (!state.useAcapella) {
      const token = nextJobToken();
      state.activeJobToken = token;
      sendCmd("offline_set_source", { use_acapella: state.useAcapella, client_job_id: token });
    } else {
      sendCmd("offline_set_source", { use_acapella: state.useAcapella });
    }
    updateChrome();
  };
  $("studioPlayBtn").onclick = () => {
    if (state.offlinePlaying) sendCmd("offline_pause");
    else if (state.offlineSession) sendCmd("offline_play", { t: state.offlinePlayhead, volume: state.outputVolume / 100.0, output_device_id: state.selectedOutputKey });
  };
  $("studioFollowBtn").onclick = () => {
    state.studioFollow = !state.studioFollow;
    if (state.studioFollow) {
      const span = Math.max(4, Math.min(30, state.studioXRange[1] - state.studioXRange[0]));
      state.studioXRange = centeredFollowRange(state.offlinePlayhead, span);
    }
    updateChrome();
  };
  $("studioFitBtn").onclick = fitAllActive;
  $("studioLockBtn").onclick = () => { state.studioLockZoom = !state.studioLockZoom; sendCmd("save_prefs", { patch: { lock_zoom: state.studioLockZoom } }); updateChrome(); };
  $("newSessionBtn").onclick = () => { state.offlineSession = null; state.activeHistoryId = ""; state.offlinePlaying = false; state.offlinePlayhead = 0; sendCmd("offline_new_session"); updateChrome(); };

  function startDownloadUrl() {
    const url = $("urlInput").value.trim();
    if (!url) return;
    $("urlInput").blur();
    const token = nextJobToken();
    state.activeJobToken = token;
    state.jobBusy = true; state.jobPercent = 2; state.jobMessage = "Starting Song Studio…"; updateChrome();
    sendCmd("offline_run_url", { url, start_text: $("clipStartInput").value, end_text: $("clipEndInput").value, sensitivity: Number($("crepeSlider").value), skip_separate: false, client_job_id: token });
  }
  $("crepeSlider").oninput = (e) => { $("crepePct").textContent = `${Math.round(Number(e.target.value))}%`; syncSliders(); };
  $("downloadTrackBtn").onclick = startDownloadUrl;
  $("urlInput").addEventListener("keydown", (e) => { if (e.key === "Enter") startDownloadUrl(); });

  $("openFileBtn").onclick = async () => {
    const res = await apiPost("/api/pick_file", { kind: "audio" }).then((r) => r.json());
    if (res.path) {
      $("urlInput").value = res.path;
      $("urlInput").blur();
      const token = nextJobToken();
      state.activeJobToken = token;
      state.jobBusy = true; state.jobPercent = 5; state.jobMessage = "Loading file…"; updateChrome();
      sendCmd("offline_run_file", { path: res.path, start_text: $("clipStartInput").value, end_text: $("clipEndInput").value, sensitivity: Number($("crepeSlider").value), skip_separate: false, client_job_id: token });
    }
  };
  $("retrackBtn").onclick = () => {
    const token = nextJobToken();
    state.activeJobToken = token;
    state.jobBusy = true; state.jobPercent = 4; state.jobMessage = "Re-tracking CREPE…"; updateChrome();
    sendCmd("offline_retrack", { sensitivity: Number($("crepeSlider").value), client_job_id: token });
  };
  $("cancelJobBtn").onclick = () => {
    state.activeJobToken = null;
    state.jobBusy = false;
    state.jobPercent = 0;
    state.jobMessage = "Cancelled";
    updateChrome();
    sendCmd("offline_cancel");
  };
  $("historyFilterInput").oninput = (e) => { state.historyFilter = e.target.value; renderHistory(); };
  $("importV1Btn").onclick = () => sendCmd("history_import_v1");
  $("clearLibraryBtn").onclick = () => { state.activeHistoryId = ""; sendCmd("history_clear"); };

  function setSettingsTab(idx) {
    ["paneHealth", "paneAuth", "paneHelp"].forEach((id, i) => $(id).classList.toggle("hidden", i !== idx));
    ["tabHealthBtn", "tabAuthBtn", "tabHelpBtn"].forEach((id, i) => $(id).classList.toggle("active", i === idx));
  }

  function renderAppUpdateUI() {
    const u = state.appUpdate || {};
    const st = u.state || "idle";
    const busy = ["downloading", "verifying", "installing", "restarting"].includes(st);
    const pct = Math.max(0, Math.min(100, Number(u.progress || 0)));

    $("appUpdateSummary").textContent = u.summary || `v${u.current_version || "1.1.2"}`;
    $("appUpdateDetails").textContent = u.error || u.details || "";
    $("checkAppUpdatesBtn").disabled = busy || st === "checking";
    $("installAppUpdateBtn").classList.toggle("hidden", st !== "update_available" || !u.can_auto_install);
    $("appUpdateSettingsProgressWrap").classList.toggle("hidden", !busy);
    $("appUpdateSettingsProgressFill").style.width = `${pct}%`;

    const latest = u.latest_version || u.current_version || "";
    $("appUpdateModalTitle").textContent = u.latest_version
      ? `Audio Note Monitor v${u.latest_version} Available`
      : "Software Update";
    $("appUpdateModalSubtitle").textContent = `Installed: v${u.current_version || "1.1.2"} → Latest: v${latest}`;

    const hasNotes = Boolean((u.release_notes || "").trim());
    $("appUpdateNotes").textContent = u.release_notes || "";
    $("appUpdateNotes").classList.toggle("hidden", !hasNotes);

    $("appUpdateProgressWrap").classList.toggle("hidden", !busy);
    $("appUpdateProgressLabel").textContent = u.summary || "Updating…";
    $("appUpdateProgressPct").textContent = `${Math.round(pct)}%`;
    $("appUpdateProgressFill").style.width = `${pct}%`;
    $("appUpdateProgressDetail").textContent = u.details || "";

    const errText = u.error || (!u.can_auto_install && !busy ? (u.details || "") : "");
    $("appUpdateError").textContent = errText;
    $("appUpdateError").classList.toggle("hidden", !errText);

    $("promptSkipUpdateBtn").classList.toggle("hidden", busy || st !== "update_available" || !u.latest_version);
    $("promptCancelUpdateBtn").classList.toggle("hidden", st !== "downloading");
    $("promptLaterUpdateBtn").classList.toggle("hidden", busy);
    $("promptInstallUpdateBtn").classList.toggle("hidden", busy || !u.can_auto_install || st === "restarting");
    $("promptOpenReleaseBtn").classList.toggle("hidden", busy || (Boolean(u.can_auto_install) && !u.error));
  }

  $("healthBtn").onclick = () => {
    if (["update_available", "downloading", "verifying", "installing", "restarting"].includes(state.appUpdate.state)) {
      renderAppUpdateUI();
      $("appUpdateModal").classList.remove("hidden");
    } else {
      $("settingsModal").classList.remove("hidden");
    }
  };
  $("closeSettingsBtn").onclick = () => { $("settingsModal").classList.add("hidden"); };
  $("tabHealthBtn").onclick = () => setSettingsTab(0);
  $("tabAuthBtn").onclick = () => setSettingsTab(1);
  $("tabHelpBtn").onclick = () => setSettingsTab(2);
  $("checkAppUpdatesBtn").onclick = () => {
    state.appUpdate = { ...state.appUpdate, state: "checking", summary: "Checking GitHub for updates…", error: "" };
    updateChrome();
    sendCmd("app_update_check", { force: true, allow_prompt: true });
  };
  $("installAppUpdateBtn").onclick = () => {
    state.appUpdate = { ...state.appUpdate, state: "downloading", progress: Math.max(1, state.appUpdate.progress || 0), error: "", summary: "Preparing update…" };
    renderAppUpdateUI();
    $("appUpdateModal").classList.remove("hidden");
    updateChrome();
    sendCmd("app_update_install");
  };
  $("autoAppUpdateCheck").onchange = () => {
    sendCmd("save_prefs", { patch: { auto_check_app_updates: $("autoAppUpdateCheck").checked } });
  };
  $("promptInstallUpdateBtn").onclick = () => $("installAppUpdateBtn").click();
  $("promptLaterUpdateBtn").onclick = () => {
    if (state.appUpdate.latest_version) state.dismissedPromptVersion = state.appUpdate.latest_version;
    $("appUpdateModal").classList.add("hidden");
  };
  $("promptSkipUpdateBtn").onclick = () => {
    const ver = state.appUpdate.latest_version;
    state.dismissedPromptVersion = ver;
    $("appUpdateModal").classList.add("hidden");
    sendCmd("app_update_skip", { version: ver });
  };
  $("promptCancelUpdateBtn").onclick = () => sendCmd("app_update_cancel");
  $("promptOpenReleaseBtn").onclick = () => sendCmd("app_update_open_release", { url: state.appUpdate.release_url });
  $("checkUpdatesBtn").onclick = () => sendCmd("update_check", { auto_install: false, force: true });
  $("upgradeYtdlpBtn").onclick = () => sendCmd("update_upgrade");
  $("deepProbeBtn").onclick = () => sendCmd("health_check", { probe_heavy: true });
  $("pickCookiesBtn").onclick = async () => {
    const res = await apiPost("/api/pick_file", { kind: "cookies" }).then((r) => r.json());
    if (res.path) $("cookiesFileInput").value = res.path;
  };
  $("saveAuthBtn").onclick = () => {
    sendCmd("save_prefs", { patch: { cookies_browser: $("cookiesBrowserSelect").value, cookies_file: $("cookiesFileInput").value, ytdlp_token: $("poTokenInput").value, auto_update_enabled: $("autoUpdateCheck").checked, auto_check_app_updates: $("autoAppUpdateCheck").checked } });
  };
  $("revealFolderBtn").onclick = () => apiPost("/api/reveal_app_support");
  $("closeErrorBtn").onclick = () => $("errorModal").classList.add("hidden");

  document.addEventListener("pointerdown", (e) => {
    const active = document.activeElement;
    if (active && ["INPUT", "TEXTAREA", "SELECT"].includes(active.tagName)) {
      if (!(e.target instanceof Element) || !e.target.closest("input, textarea, select")) {
        active.blur();
      }
    }
  });

  window.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && ["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName || "")) {
      document.activeElement.blur();
      return;
    }
    if (e.code === "Space" && !["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName || "")) {
      e.preventDefault();
      if (state.mode === "live") $("livePlayBtn").click();
      else $("studioPlayBtn").click();
    }
  });

  let activeEventSource = null;
  function closeSSE() {
    if (activeEventSource) {
      try { activeEventSource.close(); } catch (_) {}
      activeEventSource = null;
    }
  }
  window.addEventListener("pagehide", closeSSE);
  window.addEventListener("beforeunload", closeSSE);

  function connectSSE() {
    closeSSE();
    const es = new EventSource("/api/events");
    activeEventSource = es;
    es.onmessage = (ev) => {
      const msg = JSON.parse(ev.data);
      switch (msg.event) {
        case "ready":
          state.bridgeConnected = true;
          state.backendSummary = msg.backend || "Ready";
          if (msg.app_version) {
            state.appUpdate.current_version = msg.app_version;
            if (!state.appUpdate.latest_version) state.appUpdate.summary = `v${msg.app_version}`;
          }
          if (msg.inputs) state.inputDevices = msg.inputs;
          if (msg.outputs) state.outputDevices = msg.outputs;
          if (msg.history) state.history = msg.history;
          if (msg.storage_label) state.storageLabel = msg.storage_label;
          if (msg.prefs) {
            state.outputVolume = Number(msg.prefs.output_volume ?? 80);
            state.acapellaMode = Boolean(msg.prefs.acapella_mode ?? true);
            state.useAcapella = state.acapellaMode;
            state.sensitivity = Math.max(2, Math.min(80, Number(msg.prefs.sensitivity ?? 20)));
            state.highpassHz = Number(msg.prefs.bass_reject ?? 90);
            $("crepeSlider").value = Number(msg.prefs.crepe_sensitivity ?? 55);
            $("crepePct").textContent = `${$("crepeSlider").value}%`;
            $("cookiesBrowserSelect").value = msg.prefs.cookies_browser || "";
            $("cookiesFileInput").value = msg.prefs.cookies_file || "";
            $("poTokenInput").value = msg.prefs.ytdlp_token || "";
            $("autoUpdateCheck").checked = Boolean(msg.prefs.auto_update_enabled ?? true);
            $("autoAppUpdateCheck").checked = Boolean(msg.prefs.auto_check_app_updates ?? true);
          }
          sendCmd("health_check", { probe_heavy: false });
          sendCmd("update_check", { auto_install: $("autoUpdateCheck").checked, force: false });
          if ($("autoAppUpdateCheck").checked) {
            sendCmd("app_update_check", { force: false, allow_prompt: true });
          }
          updateChrome();
          break;
        case "devices":
          if (msg.inputs) state.inputDevices = msg.inputs;
          if (msg.outputs) state.outputDevices = msg.outputs;
          updateChrome();
          break;
        case "live_state":
          state.isRecording = Boolean(msg.running);
          if (msg.audio_range) state.liveAudioMax = msg.audio_range[1];
          updateChrome();
          break;
        case "live_tick":
          state.rmsLevel = msg.level || 0;
          state.btWarning = Boolean(msg.bt_warning);
          state.livePlayhead = msg.t || 0;
          state.liveAnchorT = state.livePlayhead;
          state.liveAnchorMs = performance.now();
          if (msg.audio_range) state.liveAudioMax = msg.audio_range[1];
          state.liveNote = { note: msg.note || "—", freqHz: msg.freq_hz, cents: msg.cents || 0, midiF: msg.midi_f };
          if (state.livePoints.length && state.livePlayhead < state.livePoints[state.livePoints.length - 1][0] - 0.05) {
            state.livePoints = [];
          }
          state.livePoints.push([state.livePlayhead, msg.midi_f ?? null]);
          if (state.livePoints.length > 18000) state.livePoints.splice(0, state.livePoints.length - 18000);
          if (state.liveFollow) state.liveXRange = centeredFollowRange(state.livePlayhead, state.liveXRange[1] - state.liveXRange[0]);
          if (msg.spectrum) { state.spectrumFreqs = msg.spectrum.freqs || []; state.spectrumMags = msg.spectrum.mags || []; }
          break;
        case "live_playhead":
          state.isLivePlaying = Boolean(msg.playing);
          state.livePlayhead = msg.t || 0;
          state.liveAnchorT = state.livePlayhead;
          state.liveAnchorMs = performance.now();
          state.liveNote = readoutAt(state.livePlayhead, state.livePoints);
          if (state.liveFollow && state.isLivePlaying) state.liveXRange = centeredFollowRange(state.livePlayhead, state.liveXRange[1] - state.liveXRange[0]);
          updateChrome();
          break;
        case "job_progress":
          if (msg.client_job_id) {
            if (msg.client_job_id !== state.activeJobToken) break;
          } else if (!state.jobBusy) {
            break;
          }
          state.jobBusy = true;
          state.jobPercent = Math.max(0, Math.min(100, Number(msg.percent || 0)));
          state.jobMessage = msg.message || "";
          updateChrome();
          break;
        case "job_cancelled":
          if (msg.client_job_id && state.activeJobToken && msg.client_job_id !== state.activeJobToken) break;
          state.activeJobToken = null;
          state.jobBusy = false; state.jobPercent = 0; state.jobMessage = "Cancelled"; updateChrome();
          break;
        case "offline_loaded": {
          if (msg.client_job_id && msg.client_job_id !== state.activeJobToken) break;
          state.activeJobToken = null;
          state.jobBusy = false; state.jobPercent = 100;
          const s = msg.session;
          const pts = (s.t || []).map((tv, i) => [tv, (s.midi || [])[i] ?? null]);
          state.offlineSession = {
            title: s.title,
            url: s.source_url,
            hasAcapella: Boolean(s.has_acapella),
            hasFullMix: Boolean(s.has_full_mix),
            useAcapella: Boolean(s.use_acapella),
            duration: s.duration || 1,
            voicedCount: s.voiced_count || 0,
            canReTrack: Boolean(s.can_retrack),
            points: pts,
          };
          state.useAcapella = state.offlineSession.useAcapella;
          state.offlinePlaying = false; state.offlinePlayhead = 0; state.offlineAnchorT = 0; state.offlineAnchorMs = performance.now();
          state.studioFollow = true;
          state.studioXRange = [0, Math.min(30, Math.max(6, state.offlineSession.duration))];
          fitYToRange(pts, [0, state.offlineSession.duration], false);
          state.studioReadout = readoutAt(0, pts);
          updateChrome();
          break;
        }
        case "offline_curve":
          if (state.offlineSession) {
            state.offlineSession.points = (msg.t || []).map((tv, i) => [tv, (msg.midi || [])[i] ?? null]);
            state.offlineSession.useAcapella = Boolean(msg.use_acapella);
            state.useAcapella = state.offlineSession.useAcapella;
            state.studioReadout = readoutAt(state.offlinePlayhead, state.offlineSession.points);
            updateChrome();
          }
          break;
        case "offline_playhead":
          state.offlinePlaying = Boolean(msg.playing);
          state.offlinePlayhead = msg.t || 0;
          state.offlineAnchorT = state.offlinePlayhead;
          state.offlineAnchorMs = performance.now();
          if (state.offlineSession) state.studioReadout = readoutAt(state.offlinePlayhead, state.offlineSession.points);
          if (state.studioFollow && state.offlinePlaying) state.studioXRange = centeredFollowRange(state.offlinePlayhead, state.studioXRange[1] - state.studioXRange[0]);
          updateChrome();
          break;
        case "history_updated":
          state.history = msg.history || [];
          state.storageLabel = msg.storage_label || "0 MB";
          updateChrome();
          break;
        case "health_result":
          state.healthItems = msg.items || [];
          $("healthItemsList").innerHTML = "";
          for (const h of state.healthItems) {
            const div = document.createElement("div");
            div.className = "form-row";
            const col = h.status === "ok" ? "var(--emerald)" : h.status === "warn" ? "var(--amber)" : "var(--coral)";
            div.innerHTML = `<span class="status-dot" style="background:${col};flex-shrink:0;"></span><div><strong></strong> <span class="mono dim"></span><div class="dim" style="font-size:11.5px;"></div></div>`;
            div.querySelector("strong").textContent = h.name;
            div.querySelector("span.mono").textContent = h.version || "";
            div.querySelectorAll("div")[1].textContent = h.detail || "";
            $("healthItemsList").appendChild(div);
          }
          break;
        case "update_result":
        case "update_upgraded":
          if (msg.status) {
            state.updateInfo = msg.status;
            $("updateSummary").textContent = msg.status.summary || "Ready";
            $("updateDetails").textContent = msg.status.details || "";
            updateChrome();
          }
          break;
        case "app_update_status":
          if (msg.status) {
            state.appUpdate = msg.status;
            updateChrome();
            if (
              msg.status.should_prompt &&
              msg.status.latest_version &&
              msg.status.latest_version !== state.dismissedPromptVersion
            ) {
              $("appUpdateModal").classList.remove("hidden");
            }
          }
          break;
        case "app_update_ready_to_restart":
          state.appUpdate = {
            ...(msg.status || state.appUpdate),
            state: "restarting",
            progress: 100,
            summary: `Restarting to finish update v${msg.version || state.appUpdate.latest_version}…`,
          };
          updateChrome();
          $("appUpdateModal").classList.remove("hidden");
          break;
        case "error_advice":
          state.activeJobToken = null;
          state.jobBusy = false;
          state.jobPercent = 0;
          $("errorTitle").textContent = msg.advice?.title || msg.context || "Error";
          $("errorBody").textContent = [msg.advice?.summary || msg.raw || "", ...(msg.advice?.steps || []).map((s) => `• ${s}`)].join("\n");
          $("errorModal").classList.remove("hidden");
          updateChrome();
          break;
      }
    };
    es.onopen = () => sendCmd("init");
  }

  function loadShowcaseCaptureMode(screen) {
    state.bridgeConnected = true;
    state.backendSummary = "WASAPI + CREPE full (CUDA)";
    state.inputDevices = [
      { key: "__system__", name: "System Audio (what your PC is playing)" },
      { key: "0", name: "Microphone (Realtek Audio)" }
    ];
    state.selectedInputKey = "__system__";
    state.outputDevices = [
      { key: "default", name: "Default — External Headphones" },
      { key: "1", name: "Speakers (Realtek High Definition Audio)" }
    ];
    state.selectedOutputKey = "default";
    state.outputVolume = 80;
    state.acapellaMode = true;
    state.useAcapella = true;
    state.spectrumVisible = true;

    const livePts = [];
    for (let i = 0; i < 900; i++) {
      const t = i * 0.02;
      const voiced = (i % 150) < 120;
      livePts.push([t, voiced ? (61.03 + 4.5 * Math.sin(t * 0.65) + 0.28 * Math.sin(t * 32.0)) : null]);
    }
    state.livePoints = livePts;
    state.livePlayhead = 12.4;
    state.liveAnchorT = 12.4;
    state.liveAudioMax = 18.0;
    state.liveFollow = true;
    state.liveXRange = centeredFollowRange(12.4, 16.0);
    state.liveYRange = [48, 76];
    state.liveNote = { note: "C#4", freqHz: 277.2, cents: 3.0, midiF: 61.03 };
    state.rmsLevel = 0.065;
    state.isRecording = true;

    const fs = [], ms = [];
    for (let i = 0; i < 96; i++) {
      const f = 25.0 * Math.pow(8000.0 / 25.0, i / 95.0);
      const peak = Math.exp(-Math.pow((Math.log10(f) - Math.log10(277.2)) / 0.18, 2)) * 52.0;
      const h2 = Math.exp(-Math.pow((Math.log10(f) - Math.log10(554.4)) / 0.14, 2)) * 38.0;
      const h3 = Math.exp(-Math.pow((Math.log10(f) - Math.log10(831.6)) / 0.12, 2)) * 28.0;
      fs.push(f);
      ms.push(-78.0 + peak + h2 + h3);
    }
    state.spectrumFreqs = fs;
    state.spectrumMags = ms;

    const studioPts = [];
    for (let i = 0; i < 2500; i++) {
      const t = 45.0 + i * 0.02;
      const voiced = (i % 140) < 116;
      studioPts.push([t, voiced ? (66.0 + 6.0 * Math.sin(t * 0.45) + 0.32 * Math.sin(t * 30.0)) : null]);
    }
    state.offlineSession = {
      title: "[SKETCH A ROSE - USA] LK CỨ TRAO ĐI, CHƯA BAO GIỜ",
      url: "https://www.youtube.com/watch?v=6RWCiktXFfI",
      hasAcapella: true,
      hasFullMix: true,
      useAcapella: true,
      duration: 242.0,
      voicedCount: 2070,
      canReTrack: true,
      points: studioPts,
    };
    state.offlinePlayhead = 64.5;
    state.offlineAnchorT = 64.5;
    state.studioFollow = true;
    state.studioXRange = centeredFollowRange(64.5, 28.0);
    state.studioYRange = [50, 78];
    state.studioReadout = { note: "F#4", freqHz: 369.1, cents: -4.0, midiF: 65.96 };
    $("urlInput").value = state.offlineSession.url;
    $("clipStartInput").value = "0:45";
    $("clipEndInput").value = "2:00";

    state.history = [
      { entry_id: "1", title: "[SKETCH A ROSE - USA] LK CỨ TRAO ĐI, CHƯA BAO GIỜ", url: state.offlineSession.url, duration: 242, has_acapella: true, clip_start: 45, clip_end: 120 },
      { entry_id: "2", title: "Dưới Ánh Đèn Sân Khấu — Live Acoustic", url: "https://youtube.com/watch?v=abc", duration: 215, has_acapella: true, clip_start: null, clip_end: null },
      { entry_id: "3", title: "Vocal Warmup Scale C3–C5 (Acapella)", url: "https://youtube.com/watch?v=def", duration: 65, has_acapella: true, clip_start: 10, clip_end: 75 },
      { entry_id: "4", title: "Piano Ballad Backing Track", url: "https://youtube.com/watch?v=ghi", duration: 198, has_acapella: false, clip_start: null, clip_end: null },
    ];
    state.activeHistoryId = "1";
    state.storageLabel = "148.4 MB";
    state.updateInfo = { state: "up_to_date", summary: "yt-dlp & EJS are up to date", details: "yt-dlp 2026.02 · yt-dlp-ejs 0.3.2" };
    $("updateSummary").textContent = state.updateInfo.summary;
    $("updateDetails").textContent = state.updateInfo.details;

    state.healthItems = [
      { name: "Python Runtime", version: "3.14.0", status: "ok", detail: "Windows x64 + WASAPI" },
      { name: "CREPE Pitch Tracker", version: "0.0.22", status: "ok", detail: "CUDA / CPU active" },
      { name: "Demucs v4 Separation", version: "4.0.1", status: "ok", detail: "htdemucs cached & ready" },
      { name: "yt-dlp & EJS", version: "2026.02", status: "ok", detail: "Remote solver up to date" },
    ];
    $("healthItemsList").innerHTML = "";
    for (const h of state.healthItems) {
      const div = document.createElement("div");
      div.className = "form-row";
      div.innerHTML = `<span class="status-dot" style="background:var(--emerald);flex-shrink:0;"></span><div><strong></strong> <span class="mono dim"></span><div class="dim" style="font-size:11.5px;"></div></div>`;
      div.querySelector("strong").textContent = h.name;
      div.querySelector("span.mono").textContent = h.version;
      div.querySelectorAll("div")[1].textContent = h.detail;
      $("healthItemsList").appendChild(div);
    }

    if (screen.startsWith("live")) {
      state.mode = "live";
      state.sidebarOpen = false;
    } else {
      state.mode = "studio";
      state.sidebarOpen = true;
    }
    updateChrome();

    requestAnimationFrame(() => {
      if (screen === "live-output") {
        openPopoverNear($("outputPopover"), $("outputLineBtn"));
      } else if (screen === "live-tuning") {
        openPopoverNear($("tuningPopover"), $("tuningBtn"));
      } else if (screen === "settings-health") {
        setSettingsTab(0);
        $("settingsModal").classList.remove("hidden");
      } else if (screen === "settings-auth") {
        setSettingsTab(1);
        $("settingsModal").classList.remove("hidden");
      } else if (screen === "settings-help") {
        setSettingsTab(2);
        $("settingsModal").classList.remove("hidden");
      }
      if (window.ANM2LiquidGlass) {
        document.querySelectorAll(".lg-surface").forEach((el) => window.ANM2LiquidGlass.redrawGlass(el));
      }
    });
  }

  const captureScreen = new URLSearchParams(window.location.search).get("capture");
  if (captureScreen) {
    loadShowcaseCaptureMode(captureScreen);
  } else {
    connectSSE();
  }
  requestAnimationFrame(drawCanvas);
})();
