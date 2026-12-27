/* ClipForge // Viral Stream Autopilot Studio Frontend */

let APP_STATE = null;
let CURRENT_VIEW = "autopilot";
let SOURCE_MODE = "upload"; // "upload" | "twitch"
let SELECTED_STYLE = "hormozi";
let AUTO_PLATFORMS = new Set(["tiktok", "youtube", "instagram"]);
let UPLOADED_STREAM = null;
let ACTIVE_XHR = null;
let ACTIVE_CLIP_TAB = {};
let LAST_MANIFEST_SIG = "";
let POLL_TIMER = null;
let SETTINGS_HYDRATED = false;

const STAGE_ORDER = ["ingest", "transcribe", "detect", "render", "upload"];

function escHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function fmtDuration(sec) {
  const s = Math.max(0, Math.floor(Number(sec) || 0));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const r = s % 60;
  if (h > 0) return `${h}h ${m}m ${r}s`;
  return `${m}m ${r}s`;
}

function fmtTwitchTs(sec) {
  const s = Math.max(0, Math.floor(Number(sec) || 0));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const r = s % 60;
  return (h > 0 ? `${h}h` : "") + `${m}m${r}s`;
}

function fmtBytes(bytes) {
  const b = Number(bytes) || 0;
  if (b >= 1e9) return `${(b / 1e9).toFixed(2)} GB`;
  if (b >= 1e6) return `${(b / 1e6).toFixed(1)} MB`;
  if (b >= 1e3) return `${(b / 1e3).toFixed(0)} KB`;
  return `${b} B`;
}

function showToast(message, type = "info") {
  const stack = document.getElementById("toastStack");
  const el = document.createElement("div");
  el.className = `toast-item ${type === "ok" ? "ok" : type === "err" ? "err" : ""}`;
  el.textContent = message;
  stack.appendChild(el);
  setTimeout(() => {
    el.style.opacity = "0";
    el.style.transform = "translateY(8px)";
    el.style.transition = "all 0.25s ease";
    setTimeout(() => el.remove(), 260);
  }, 4500);
}

/* ==================== NAVIGATION ==================== */
function switchView(view) {
  CURRENT_VIEW = view;
  document.querySelectorAll(".view-panel").forEach((el) => el.classList.remove("active"));
  document.querySelectorAll(".nav-item").forEach((el) => el.classList.remove("active"));
  const panel = document.getElementById(`view-${view}`);
  if (panel) panel.classList.add("active");
  const nav = document.querySelector(`.nav-item[data-view="${view}"]`);
  if (nav) nav.classList.add("active");
  if (view === "settings") updateCamOverlay();
}

function setSourceMode(mode) {
  SOURCE_MODE = mode;
  document.getElementById("srcBtnUpload").classList.toggle("active", mode === "upload");
  document.getElementById("srcBtnTwitch").classList.toggle("active", mode === "twitch");
  document.getElementById("sourceUploadPane").style.display = mode === "upload" ? "block" : "none";
  document.getElementById("sourceTwitchPane").style.display = mode === "twitch" ? "block" : "none";
  updateLaunchButtonText();
}

function updateLaunchButtonText() {
  const auto = document.getElementById("optAutopilot").checked;
  const lbl = document.getElementById("launchBtnLabel");
  if (SOURCE_MODE === "upload") {
    lbl.textContent = auto
      ? "Autopilot starten: Stream schneiden & automatisch hochladen"
      : "Stream analysieren & 9:16 Clips rendern";
  } else {
    lbl.textContent = auto
      ? "Twitch VOD scannen, schneiden & automatisch hochladen"
      : "Twitch VOD scannen & 9:16 Clips rendern";
  }
}

/* ==================== UPLOAD STREAM FILE ==================== */
function setupDropzone() {
  const dz = document.getElementById("dropzone");
  const inp = document.getElementById("streamFileInput");

  ["dragenter", "dragover"].forEach((ev) => {
    dz.addEventListener(ev, (e) => {
      e.preventDefault();
      dz.classList.add("dragover");
    });
  });
  ["dragleave", "drop"].forEach((ev) => {
    dz.addEventListener(ev, (e) => {
      e.preventDefault();
      dz.classList.remove("dragover");
    });
  });
  dz.addEventListener("drop", (e) => {
    const file = e.dataTransfer?.files?.[0];
    if (file) uploadStreamFile(file);
  });
  inp.addEventListener("change", () => {
    const file = inp.files?.[0];
    if (file) uploadStreamFile(file);
    inp.value = "";
  });
}

function uploadStreamFile(file) {
  if (ACTIVE_XHR) {
    showToast("Es läuft bereits ein Datei-Upload.", "err");
    return;
  }
  const progBox = document.getElementById("uploadProgressBox");
  const readyBox = document.getElementById("uploadedReadyBox");
  progBox.style.display = "block";
  readyBox.style.display = "none";
  document.getElementById("uploadFileName").textContent = file.name;
  document.getElementById("uploadPctText").textContent = "0%";
  document.getElementById("uploadProgressFill").style.width = "0%";
  document.getElementById("uploadBytesText").textContent = `0 MB / ${fmtBytes(file.size)}`;

  const xhr = new XMLHttpRequest();
  ACTIVE_XHR = xhr;
  const url = `/api/upload-stream?filename=${encodeURIComponent(file.name)}`;
  xhr.open("POST", url, true);
  xhr.setRequestHeader("Content-Type", "application/octet-stream");

  xhr.upload.onprogress = (e) => {
    if (!e.lengthComputable) return;
    const pct = Math.min(99, Math.round((e.loaded / e.total) * 100));
    document.getElementById("uploadPctText").textContent = `${pct}%`;
    document.getElementById("uploadProgressFill").style.width = `${pct}%`;
    document.getElementById("uploadBytesText").textContent = `${fmtBytes(e.loaded)} / ${fmtBytes(e.total)}`;
  };

  xhr.onload = () => {
    ACTIVE_XHR = null;
    if (xhr.status >= 200 && xhr.status < 300) {
      const data = JSON.parse(xhr.responseText);
      UPLOADED_STREAM = data;
      document.getElementById("uploadPctText").textContent = "100%";
      document.getElementById("uploadProgressFill").style.width = "100%";
      setTimeout(() => { progBox.style.display = "none"; }, 500);

      readyBox.style.display = "block";
      const thumb = document.getElementById("uploadedThumb");
      if (data.preview_url) {
        thumb.src = `${data.preview_url}?t=${Date.now()}`;
        thumb.style.display = "block";
        setCalibrationPreview(data.preview_url);
      } else {
        thumb.style.display = "none";
      }
      const vi = data.video_info || {};
      document.getElementById("uploadedMetaInfo").textContent =
        `${vi.width || "?"}×${vi.height || "?"} · ${fmtDuration(vi.duration)} · ${fmtBytes(data.size_bytes)}`;
      document.getElementById("uploadedTitleInput").value = data.title || file.name;
      showToast("Stream erfolgreich hochgeladen! Du kannst jetzt den Autopilot starten.", "ok");
    } else {
      progBox.style.display = "none";
      let msg = "Upload fehlgeschlagen.";
      try { msg = JSON.parse(xhr.responseText).detail || msg; } catch {}
      showToast(msg, "err");
    }
  };

  xhr.onerror = () => {
    ACTIVE_XHR = null;
    progBox.style.display = "none";
    showToast("Netzwerkfehler beim Hochladen der Stream-Datei.", "err");
  };

  xhr.onabort = () => {
    ACTIVE_XHR = null;
    progBox.style.display = "none";
    showToast("Upload abgebrochen.");
  };

  xhr.send(file);
}

function cancelUpload() {
  if (ACTIVE_XHR) ACTIVE_XHR.abort();
}

/* ==================== TWITCH VOD PICKER ==================== */
async function loadChannelVods() {
  const ch = document.getElementById("twitchChannelInput").value.trim() || "ayzekat";
  const box = document.getElementById("vodPickerList");
  box.innerHTML = `<div style="font-size:12.5px;color:var(--muted);padding:8px;">Lade VODs für <b>${escHtml(ch)}</b>...</div>`;
  try {
    const res = await fetch(`/api/vods/${encodeURIComponent(ch)}`);
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "Fehler beim Laden.");
    const vods = data.vods || [];
    if (!vods.length) {
      box.innerHTML = `<div style="font-size:12.5px;color:var(--muted);padding:8px;">Keine öffentlichen VODs gefunden.</div>`;
      return;
    }
    box.innerHTML = vods
      .map(
        (v) => `
      <div class="vod-row" onclick="selectVodUrl('${escHtml(v.url)}')">
        <div style="min-width:0;">
          <div style="font-size:13px;font-weight:700;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${escHtml(v.title)}</div>
          <div class="mono" style="font-size:11.5px;color:var(--muted);">${escHtml(v.id)} · ${fmtDuration(v.duration)}</div>
        </div>
        <span class="chip purple">Auswählen</span>
      </div>`
      )
      .join("");
  } catch (err) {
    box.innerHTML = `<div style="font-size:12.5px;color:var(--red);padding:8px;">${escHtml(err.message)}</div>`;
  }
}

function selectVodUrl(url) {
  document.getElementById("twitchVodUrl").value = url;
  showToast("Twitch VOD übernommen!", "ok");
}

/* ==================== AUTOPILOT CONTROLS ==================== */
function toggleAutoPlatform(plat) {
  if (AUTO_PLATFORMS.has(plat)) AUTO_PLATFORMS.delete(plat);
  else AUTO_PLATFORMS.add(plat);
  syncPlatformToggleUI();
}

function syncPlatformToggleUI() {
  document.querySelectorAll(".plat-toggle").forEach((btn) => {
    btn.classList.toggle("selected", AUTO_PLATFORMS.has(btn.dataset.plat));
  });
}

function selectCaptionStyle(style) {
  SELECTED_STYLE = style;
  document.querySelectorAll("#captionStylePicker .style-pill").forEach((el) => {
    el.classList.toggle("selected", el.dataset.style === style);
  });
}

async function launchAutopilot() {
  const autopilot = document.getElementById("optAutopilot").checked;
  const max_clips = parseInt(document.getElementById("optMaxClips").value, 10) || 5;
  const privacy_status = document.getElementById("optPrivacy").value;
  const focus_topics = document.getElementById("optFocusTopics").value.trim();
  const layout_mode = document.getElementById("optLayoutMode").value;
  const retention_bar = document.getElementById("optRetentionBar").value === "true";
  const auto_platforms = Array.from(AUTO_PLATFORMS);
  const facecam = readFacecamFromInputs();
  const facecam_enabled = document.getElementById("setFacecamEnabled").checked && facecam.w >= 40;

  if (autopilot && auto_platforms.length > 0 && APP_STATE?.platforms) {
    const anyConn = auto_platforms.some((p) => APP_STATE.platforms[p]?.connected);
    if (!anyConn) {
      showToast("Hinweis: Noch kein Ziel-Konto verknüpft — Clips werden erstellt & im Studio bereitgestellt.", "info");
    }
  }

  let endpoint = "/api/scan";
  let payload = {
    max_clips,
    caption_style: SELECTED_STYLE,
    layout_mode,
    focus_topics,
    autopilot,
    auto_platforms,
    privacy_status,
    facecam,
    facecam_enabled,
    retention_bar,
  };

  if (SOURCE_MODE === "upload") {
    if (!UPLOADED_STREAM?.stream_id) {
      showToast("Bitte lade zuerst eine Stream-Video-Datei hoch (Drag & Drop links).", "err");
      return;
    }
    endpoint = "/api/process-upload";
    payload.stream_id = UPLOADED_STREAM.stream_id;
    payload.title = document.getElementById("uploadedTitleInput").value.trim() || UPLOADED_STREAM.title;
  } else {
    payload.vod_url = document.getElementById("twitchVodUrl").value.trim() || null;
    payload.channel = document.getElementById("twitchChannelInput").value.trim() || "ayzekat";
  }

  const res = await fetch(endpoint, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const data = await res.json();
  if (!res.ok || data.ok === false) {
    showToast(data.message || data.detail || "Start fehlgeschlagen.", "err");
    return;
  }
  showToast(data.message || "Autopilot läuft!", "ok");
  startPolling();
  await refreshAll(false);
}

/* ==================== STATUS POLLING & STEPPER ==================== */
function startPolling() {
  if (POLL_TIMER) clearInterval(POLL_TIMER);
  POLL_TIMER = setInterval(async () => {
    await refreshAll(false);
    if (!APP_STATE?.scan?.running) {
      clearInterval(POLL_TIMER);
      POLL_TIMER = null;
      if (APP_STATE?.scan?.stage === "done") {
        showToast(APP_STATE.scan.message || "Autopilot abgeschlossen!", "ok");
      } else if (APP_STATE?.scan?.error) {
        showToast(`Fehler: ${APP_STATE.scan.error}`, "err");
      }
    }
  }, 1800);
}

function updatePipelineStepper(scan) {
  const titleEl = document.getElementById("pipelineStatusTitle");
  const pctBadge = document.getElementById("pipelinePctBadge");
  const fill = document.getElementById("pipelineProgressFill");
  const logFeed = document.getElementById("pipelineLogFeed");
  const launchBtn = document.getElementById("launchPipelineBtn");

  const pct = Number(scan.percent) || 0;
  titleEl.textContent = scan.running ? `Läuft: ${scan.message}` : `Pipeline-Status: ${scan.message || "Bereit"}`;
  pctBadge.textContent = `${pct}%`;
  fill.style.width = `${pct}%`;
  launchBtn.disabled = Boolean(scan.running);

  const stageIdx = STAGE_ORDER.indexOf(scan.stage === "analyze" ? "transcribe" : scan.stage);
  document.querySelectorAll("#pipelineStepper .step-item").forEach((el, idx) => {
    el.classList.remove("active", "done");
    if (scan.stage === "done") {
      el.classList.add("done");
    } else if (scan.running && stageIdx >= 0) {
      if (idx < stageIdx) el.classList.add("done");
      else if (idx === stageIdx) el.classList.add("active");
    }
  });

  if (scan.logs && scan.logs.length) {
    logFeed.innerHTML = scan.logs
      .map((l) => `<div><span style="color:var(--cyan)">[${escHtml(l.ts)}]</span> ${escHtml(l.message)}</div>`)
      .join("");
    logFeed.scrollTop = logFeed.scrollHeight;
  }
}

/* ==================== ACCOUNTS & OAUTH ==================== */
function updateAccountsUI(platforms, ollamaReady) {
  const list = ["tiktok", "youtube", "instagram"];
  let connectedCount = 0;

  list.forEach((p) => {
    const info = platforms[p] || {};
    const ok = Boolean(info.connected);
    if (ok) connectedCount++;
    const cap = p.charAt(0).toUpperCase() + p.slice(1);

    const dot = document.getElementById(`dot${cap}`);
    const lbl = document.getElementById(`lbl${cap}`);
    if (dot) dot.className = `dot ${ok ? "ok" : info.api_ready ? "warn" : "off"}`;
    if (lbl) lbl.textContent = ok ? "Aktiv" : info.api_ready ? "Login offen" : "Offline";

    const autoSub = document.getElementById(`autoSub${cap}`);
    if (autoSub) {
      autoSub.textContent = ok ? "Verknüpft ✓" : "Nicht verbunden";
      autoSub.style.color = ok ? "var(--green)" : "var(--muted)";
    }

    const badge = document.getElementById(`badge${cap}`);
    if (badge) {
      badge.textContent = ok ? "Verbunden ✓" : info.label || "Nicht verbunden";
      badge.className = `chip ${ok ? "green" : info.api_ready ? "yellow" : ""}`;
    }
    const sub = document.getElementById(`sub${cap}`);
    if (sub && info.label) sub.textContent = info.label;
  });

  const up = platforms.upload_post || {};
  const badgeUp = document.getElementById("badgeUploadPost");
  if (badgeUp) {
    badgeUp.textContent = up.connected ? `Verbunden (${up.user}) ✓` : "Nicht verbunden";
    badgeUp.className = `chip ${up.connected ? "green" : ""}`;
  }

  document.getElementById("navAccountCount").textContent = `${connectedCount}/3`;
  document.getElementById("accountsSummaryChip").textContent = `${connectedCount} von 3 Plattformen aktiv`;

  const dotOl = document.getElementById("dotOllama");
  const lblOl = document.getElementById("lblOllama");
  if (dotOl) dotOl.className = `dot ${ollamaReady ? "ok" : "warn"}`;
  if (lblOl) lblOl.textContent = ollamaReady ? "Aktiv" : "Heuristik";

  const ytHint = document.getElementById("ytRedirectHint");
  if (ytHint) ytHint.textContent = `${window.location.origin}/api/oauth/youtube/callback`;
}

function loadJsonIntoTextarea(inputEl, targetId) {
  const file = inputEl.files?.[0];
  if (!file) return;
  const reader = new FileReader();
  reader.onload = () => {
    document.getElementById(targetId).value = String(reader.result || "");
    showToast(`${file.name} geladen — jetzt auf 'JSON speichern' klicken.`, "ok");
  };
  reader.readAsText(file);
}

async function saveAccountBlock(provider) {
  let payload = {};
  if (provider === "upload_post") {
    payload = {
      upload_post_api_key: document.getElementById("credUpKey").value.trim() || null,
      upload_post_user: document.getElementById("credUpUser").value.trim() || null,
    };
  } else if (provider === "youtube") {
    payload = {
      youtube_client_secret_json: document.getElementById("credYtSecret").value.trim() || null,
    };
  } else if (provider === "tiktok") {
    payload = {
      tiktok_access_token: document.getElementById("credTtToken").value.trim() || null,
      tiktok_client_key: document.getElementById("credTtClientKey").value.trim() || null,
      tiktok_client_secret: document.getElementById("credTtClientSecret").value.trim() || null,
    };
  } else if (provider === "instagram") {
    payload = {
      ig_user_id: document.getElementById("credIgUser").value.trim() || null,
      ig_access_token: document.getElementById("credIgToken").value.trim() || null,
      public_base_url: document.getElementById("credPubUrl").value.trim() || null,
    };
  }

  const res = await fetch("/api/credentials", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const data = await res.json();
  if (!res.ok) {
    showToast(data.detail || "Fehler beim Speichern.", "err");
    return;
  }
  showToast("Zugangsdaten sicher gespeichert!", "ok");
  await refreshAll(false);
}

async function testAccount(provider) {
  showToast(`Teste ${provider.toUpperCase()} Verbindung...`);
  const res = await fetch("/api/credentials/test", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ platform: provider }),
  });
  const data = await res.json();
  showToast(data.message || (data.ok ? "Verbindung erfolgreich!" : "Test fehlgeschlagen."), data.ok ? "ok" : "err");
}

async function disconnectAccount(provider) {
  const res = await fetch("/api/credentials/disconnect", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ platform: provider }),
  });
  if (res.ok) {
    showToast(`${provider.toUpperCase()} getrennt.`, "ok");
    await refreshAll(false);
  }
}

async function startOAuth(provider) {
  const res = await fetch(`/api/oauth/${provider}/start`);
  const data = await res.json();
  if (!res.ok || !data.auth_url) {
    showToast(data.detail || `OAuth für ${provider} nicht bereit.`, "err");
    return;
  }
  window.location.href = data.auth_url;
}

/* ==================== STUDIO & FACECAM SETTINGS ==================== */
function readFacecamFromInputs() {
  return {
    x: parseInt(document.getElementById("camX").value, 10) || 0,
    y: parseInt(document.getElementById("camY").value, 10) || 0,
    w: parseInt(document.getElementById("camW").value, 10) || 0,
    h: parseInt(document.getElementById("camH").value, 10) || 0,
  };
}

function updateCamOverlay() {
  const enabled = document.getElementById("setFacecamEnabled").checked;
  const cam = readFacecamFromInputs();
  const box = document.getElementById("facecamOverlayBox");
  const readout = document.getElementById("camCoordReadout");

  if (!enabled || cam.w < 40 || cam.h < 40) {
    box.style.display = "none";
    readout.textContent = "Vollbild 9:16 (keine Facecam)";
    return;
  }
  box.style.display = "flex";
  box.style.left = `${(cam.x / 1920) * 100}%`;
  box.style.top = `${(cam.y / 1080) * 100}%`;
  box.style.width = `${Math.min(100, (cam.w / 1920) * 100)}%`;
  box.style.height = `${Math.min(100, (cam.h / 1080) * 100)}%`;
  readout.textContent = `x=${cam.x} y=${cam.y} · ${cam.w}×${cam.h}`;
}

function applyCamPreset(presetKey) {
  const presets = APP_STATE?.presets?.facecam || {};
  const p = presets[presetKey];
  if (!p) return;
  if (presetKey === "fullscreen") {
    document.getElementById("setFacecamEnabled").checked = false;
    document.getElementById("camX").value = 0;
    document.getElementById("camY").value = 0;
    document.getElementById("camW").value = 0;
    document.getElementById("camH").value = 0;
  } else {
    document.getElementById("setFacecamEnabled").checked = true;
    document.getElementById("camX").value = p.x;
    document.getElementById("camY").value = p.y;
    document.getElementById("camW").value = p.w;
    document.getElementById("camH").value = p.h;
  }
  updateCamOverlay();
}

function setCalibrationPreview(url) {
  if (!url) return;
  const img = document.getElementById("calibrationPreviewImg");
  const ph = document.getElementById("calibrationPlaceholder");
  img.src = url;
  img.style.display = "block";
  ph.style.display = "none";
}

async function saveStudioSettings() {
  const payload = {
    channel: document.getElementById("setChannel").value.trim() || "ayzekat",
    creator_name: document.getElementById("setCreatorName").value.trim() || "AyzekAT",
    whisper_model: document.getElementById("setWhisperModel").value,
    facecam_enabled: document.getElementById("setFacecamEnabled").checked,
    facecam: readFacecamFromInputs(),
    autopilot_enabled: document.getElementById("optAutopilot").checked,
    auto_platforms: Array.from(AUTO_PLATFORMS),
    privacy_status: document.getElementById("optPrivacy").value,
    max_clips: parseInt(document.getElementById("optMaxClips").value, 10) || 5,
    caption_style: SELECTED_STYLE,
    layout_mode: document.getElementById("optLayoutMode").value,
    focus_topics: document.getElementById("optFocusTopics").value.trim(),
    retention_bar: document.getElementById("optRetentionBar").value === "true",
  };
  const res = await fetch("/api/settings", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (res.ok) {
    document.getElementById("sidebarCreator").textContent = `${payload.creator_name.toUpperCase()} // AUTOPILOT`;
    showToast("Studio- & Facecam-Einstellungen gespeichert!", "ok");
  }
}

function hydrateSettingsOnce(settings, manifests) {
  if (SETTINGS_HYDRATED || !settings) return;
  SETTINGS_HYDRATED = true;
  document.getElementById("optAutopilot").checked = Boolean(settings.autopilot_enabled);
  document.getElementById("optPrivacy").value = settings.privacy_status || "private";
  document.getElementById("optMaxClips").value = settings.max_clips || 5;
  document.getElementById("optMaxClipsVal").textContent = settings.max_clips || 5;
  document.getElementById("optFocusTopics").value = settings.focus_topics || "";
  document.getElementById("optLayoutMode").value = settings.layout_mode || "auto";
  document.getElementById("optRetentionBar").value = String(settings.retention_bar !== false);
  document.getElementById("twitchChannelInput").value = settings.channel || "ayzekat";
  document.getElementById("setChannel").value = settings.channel || "ayzekat";
  document.getElementById("setCreatorName").value = settings.creator_name || "AyzekAT";
  document.getElementById("setWhisperModel").value = settings.whisper_model || "small";
  document.getElementById("sidebarCreator").textContent = `${(settings.creator_name || "AyzekAT").toUpperCase()} // AUTOPILOT`;

  if (Array.isArray(settings.auto_platforms)) {
    AUTO_PLATFORMS = new Set(settings.auto_platforms);
    syncPlatformToggleUI();
  }
  selectCaptionStyle(settings.caption_style || "hormozi");

  const cam = settings.facecam || { x: 0, y: 0, w: 532, h: 299 };
  document.getElementById("setFacecamEnabled").checked = settings.facecam_enabled !== false;
  document.getElementById("camX").value = cam.x;
  document.getElementById("camY").value = cam.y;
  document.getElementById("camW").value = cam.w;
  document.getElementById("camH").value = cam.h;
  updateCamOverlay();
  updateLaunchButtonText();

  const firstPreview = (manifests || []).find((m) => m.preview_frame)?.preview_frame;
  if (firstPreview) setCalibrationPreview(firstPreview);
}

/* ==================== CLIPS STUDIO RENDER ==================== */
function setClipTab(clipId, tab) {
  ACTIVE_CLIP_TAB[clipId] = tab;
  ["tiktok", "youtube", "instagram"].forEach((t) => {
    const pane = document.getElementById(`pane_${t}_${clipId}`);
    const btn = document.getElementById(`tabbtn_${t}_${clipId}`);
    if (pane) pane.style.display = t === tab ? "block" : "none";
    if (btn) btn.classList.toggle("active", t === tab);
  });
}

function nudgeTrim(clipId, field, delta) {
  const el = document.getElementById(`${field}_${clipId}`);
  if (!el) return;
  const val = Math.max(0, (parseFloat(el.value) || 0) + delta);
  el.value = val.toFixed(1);
}

function copyField(id) {
  const el = document.getElementById(id);
  if (!el) return;
  navigator.clipboard.writeText(el.value);
  showToast("In die Zwischenablage kopiert!", "ok");
}

async function rerenderClip(vodId, clipId) {
  const payload = {
    start: parseFloat(document.getElementById(`start_${clipId}`).value),
    end: parseFloat(document.getElementById(`end_${clipId}`).value),
    hook_text: document.getElementById(`hook_${clipId}`).value,
    layout: document.getElementById(`layout_${clipId}`).value,
    caption_style: document.getElementById(`style_${clipId}`).value,
    tiktok_caption: document.getElementById(`tt_${clipId}`)?.value,
    youtube_title: document.getElementById(`yt_title_${clipId}`)?.value,
    youtube_description: document.getElementById(`yt_desc_${clipId}`)?.value,
    instagram_caption: document.getElementById(`ig_${clipId}`)?.value,
  };
  showToast("Rendere 9:16 Video mit neuen Einstellungen neu...");
  const res = await fetch(`/api/clips/${encodeURIComponent(vodId)}/${encodeURIComponent(clipId)}/rerender`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (res.ok) {
    showToast("Clip neu gerendert!", "ok");
    await refreshAll(true);
  } else {
    const d = await res.json().catch(() => ({}));
    showToast(d.detail || "Fehler beim Rendern.", "err");
  }
}

async function deleteClipAction(vodId, clipId) {
  if (!confirm("Diesen Clip wirklich löschen?")) return;
  const res = await fetch(`/api/clips/${encodeURIComponent(vodId)}/${encodeURIComponent(clipId)}`, { method: "DELETE" });
  if (res.ok) {
    showToast("Clip entfernt.", "ok");
    await refreshAll(true);
  }
}

async function uploadSingleClip(vodId, clipId, platform) {
  const privacy = document.getElementById("optPrivacy")?.value || "private";
  showToast(`Lade auf ${platform === "all" ? "alle 3 Plattformen" : platform.toUpperCase()} hoch...`);
  const res = await fetch(`/api/clips/${encodeURIComponent(vodId)}/${encodeURIComponent(clipId)}/upload`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ platform, privacy_status: privacy }),
  });
  const d = await res.json();
  if (d.ok) {
    showToast(d.message || "Upload erfolgreich!", "ok");
    await refreshAll(true);
  } else {
    showToast(d.error || "Upload fehlgeschlagen.", "err");
  }
}

async function batchUploadManifest(vodId) {
  const privacy = document.getElementById("optPrivacy")?.value || "private";
  const platforms = Array.from(AUTO_PLATFORMS);
  if (!platforms.length) {
    showToast("Bitte wähle im Autopilot mindestens eine Ziel-Plattform aus.", "err");
    return;
  }
  const res = await fetch(`/api/manifests/${encodeURIComponent(vodId)}/upload-all`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ platforms, privacy_status: privacy }),
  });
  const d = await res.json();
  if (d.ok) {
    showToast("Automatischer Batch-Upload gestartet!", "ok");
    switchView("autopilot");
    startPolling();
  } else {
    showToast(d.message || "Batch-Upload konnte nicht gestartet werden.", "err");
  }
}

function renderClipsStudio(manifests) {
  const totalStreams = manifests.length;
  let totalClips = 0;
  let topScore = 0;
  let uploadedOps = 0;

  manifests.forEach((m) => {
    (m.clips || []).forEach((c) => {
      totalClips++;
      if ((c.viral_score || 0) > topScore) topScore = c.viral_score;
      Object.values(c.upload_status || {}).forEach((st) => {
        if (st && st.ok) uploadedOps++;
      });
    });
  });

  document.getElementById("navClipCount").textContent = String(totalClips);
  document.getElementById("statStreams").textContent = String(totalStreams);
  document.getElementById("statClips").textContent = String(totalClips);
  document.getElementById("statTopScore").textContent = topScore ? `${topScore.toFixed(1)}` : "—";
  document.getElementById("statUploads").textContent = String(uploadedOps);

  const container = document.getElementById("clipsContainer");
  if (!manifests.length || totalClips === 0) {
    container.innerHTML = `
      <div class="card-panel" style="text-align:center;padding:48px 24px;">
        <h3 style="margin:0 0 8px;">Noch keine Clips gerendert</h3>
        <p style="color:var(--muted);margin:0 0 18px;">Lade im Autopilot deinen Stream hoch oder scanne ein Twitch VOD — in wenigen Minuten erscheinen hier deine fertigen 9:16 Viral-Clips.</p>
        <button class="btn btn-primary" onclick="switchView('autopilot')">Stream hochladen →</button>
      </div>`;
    return;
  }

  const tsBust = Date.now();
  container.innerHTML = manifests
    .map((m) => {
      const folder = m.folder_name || (String(m.vod_id).startsWith("u") ? m.vod_id : `v${m.vod_id}`);
      const isUpload = m.source_type === "upload";
      const cards = (m.clips || [])
        .map((c) => {
          const tab = ACTIVE_CLIP_TAB[c.clip_id] || "tiktok";
          const fname = (c.rendered_path || "").split("/").pop();
          const videoUrl = `/media/${encodeURIComponent(folder)}/clips/${encodeURIComponent(fname)}`;
          const thumbFname = (c.thumbnail_path || "").split("/").pop();
          const posterUrl = thumbFname ? `/media/${encodeURIComponent(folder)}/thumbs/${encodeURIComponent(thumbFname)}?t=${tsBust}` : "";
          const twitchLink = m.vod_url ? `${m.vod_url}?t=${fmtTwitchTs(c.start)}` : "";

          const statusPills = Object.entries(c.upload_status || {})
            .map(([pl, st]) => {
              if (!st) return "";
              if (st.ok) {
                const link = st.url ? ` <a href="${escHtml(st.url)}" target="_blank" style="color:inherit;text-decoration:underline;">Öffnen</a>` : "";
                return `<span class="chip green">${pl.toUpperCase()} ✓${link}</span>`;
              }
              return `<span class="chip red" title="${escHtml(st.error || "")}">${pl.toUpperCase()} Fehler</span>`;
            })
            .join("");

          return `
          <article class="clip-card">
            <div class="clip-video-wrap">
              <video controls preload="metadata" ${posterUrl ? `poster="${posterUrl}"` : ""} src="${videoUrl}?t=${tsBust}"></video>
              <div style="display:flex;justify-content:space-between;align-items:center;font-size:12px;color:var(--muted);">
                <span class="mono">⏱ ${(c.duration || 0).toFixed(1)}s</span>
                <a href="${videoUrl}" download="${escHtml(fname)}" style="color:var(--green);font-weight:700;text-decoration:none;">⬇ MP4</a>
                ${twitchLink ? `<a href="${escHtml(twitchLink)}" target="_blank" style="color:var(--cyan);text-decoration:none;">Twitch @ ${fmtTwitchTs(c.start)}</a>` : `<span class="mono">@ ${fmtTwitchTs(c.start)}</span>`}
              </div>
              <button class="btn btn-primary btn-sm" style="width:100%" onclick="uploadSingleClip('${escHtml(m.vod_id)}','${escHtml(c.clip_id)}','all')">
                Auf alle 3 Plattformen posten
              </button>
              <div class="upload-actions" style="margin-top:0;">
                <button class="btn btn-tiktok btn-sm" style="flex:1" onclick="uploadSingleClip('${escHtml(m.vod_id)}','${escHtml(c.clip_id)}','tiktok')">TikTok</button>
                <button class="btn btn-youtube btn-sm" style="flex:1" onclick="uploadSingleClip('${escHtml(m.vod_id)}','${escHtml(c.clip_id)}','youtube')">Shorts</button>
                <button class="btn btn-instagram btn-sm" style="flex:1" onclick="uploadSingleClip('${escHtml(m.vod_id)}','${escHtml(c.clip_id)}','instagram')">Reels</button>
              </div>
              ${statusPills ? `<div class="upload-status-strip">${statusPills}</div>` : ""}
            </div>

            <div>
              <div class="score-header">
                <span class="viral-pill">🔥 Viral Score ${c.viral_score}</span>
                <span class="chip purple">${escHtml(c.category || "Highlight")}</span>
                <span class="chip">${escHtml(c.layout || "gameplay")}</span>
                <button class="btn btn-danger btn-sm" style="margin-left:auto;padding:4px 9px;" onclick="deleteClipAction('${escHtml(m.vod_id)}','${escHtml(c.clip_id)}')">Löschen</button>
              </div>

              <div class="mini-bars">
                <div class="mini-bar-box">
                  <div class="mini-bar-top"><span>Story / Speech</span><span class="mono">${Math.round(c.speech_score || 0)}</span></div>
                  <div class="mini-bar-track"><div class="mini-bar-fill" style="width:${Math.min(100, c.speech_score || 0)}%;background:var(--purple);"></div></div>
                </div>
                <div class="mini-bar-box">
                  <div class="mini-bar-top"><span>Audio Energy</span><span class="mono">${Math.round(c.audio_score || 0)}</span></div>
                  <div class="mini-bar-track"><div class="mini-bar-fill" style="width:${Math.min(100, c.audio_score || 0)}%;background:var(--cyan);"></div></div>
                </div>
                <div class="mini-bar-box">
                  <div class="mini-bar-top"><span>Chat Hype</span><span class="mono">${Math.round(c.chat_score || 0)}</span></div>
                  <div class="mini-bar-track"><div class="mini-bar-fill" style="width:${Math.min(100, c.chat_score || 0)}%;background:var(--pink);"></div></div>
                </div>
              </div>

              <div class="field">
                <label>3s Hook Banner (im Video)</label>
                <input type="text" id="hook_${escHtml(c.clip_id)}" value="${escHtml(c.hook_text)}">
              </div>

              <div class="inline-2col">
                <div class="field">
                  <label>Layout</label>
                  <select id="layout_${escHtml(c.clip_id)}">
                    <option value="gameplay" ${c.layout === "gameplay" ? "selected" : ""}>Gameplay Split</option>
                    <option value="story_cam" ${c.layout === "story_cam" ? "selected" : ""}>Story-Cam Fokus</option>
                    <option value="fullscreen" ${c.layout === "fullscreen" ? "selected" : ""}>Vollbild 9:16</option>
                  </select>
                </div>
                <div class="field">
                  <label>Caption Style</label>
                  <select id="style_${escHtml(c.clip_id)}">
                    <option value="hormozi" ${(c.caption_style || "hormozi") === "hormozi" ? "selected" : ""}>Hormozi Gold</option>
                    <option value="neon" ${c.caption_style === "neon" ? "selected" : ""}>Cyber Neon</option>
                    <option value="fire" ${c.caption_style === "fire" ? "selected" : ""}>Viral Fire</option>
                  </select>
                </div>
              </div>

              <div class="field">
                <label>Trim (Sekunden) &amp; Neu-Rendern</label>
                <div class="trim-bar">
                  <button type="button" class="btn btn-secondary btn-sm" onclick="nudgeTrim('${escHtml(c.clip_id)}','start',-1)">-1s</button>
                  <input type="number" step="0.5" id="start_${escHtml(c.clip_id)}" value="${c.start}">
                  <span style="color:var(--muted);font-size:12px;">bis</span>
                  <input type="number" step="0.5" id="end_${escHtml(c.clip_id)}" value="${c.end}">
                  <button type="button" class="btn btn-secondary btn-sm" onclick="nudgeTrim('${escHtml(c.clip_id)}','end',1)">+1s</button>
                  <button type="button" class="btn btn-secondary btn-sm" style="margin-left:auto;" onclick="rerenderClip('${escHtml(m.vod_id)}','${escHtml(c.clip_id)}')">Speichern &amp; Rendern</button>
                </div>
              </div>

              <div class="transcript-box">${escHtml(c.transcript || "(Kein Transkript)")}</div>

              <div class="caption-tabs">
                <button type="button" id="tabbtn_tiktok_${escHtml(c.clip_id)}" class="caption-tab ${tab === "tiktok" ? "active" : ""}" onclick="setClipTab('${escHtml(c.clip_id)}','tiktok')">TikTok</button>
                <button type="button" id="tabbtn_youtube_${escHtml(c.clip_id)}" class="caption-tab ${tab === "youtube" ? "active" : ""}" onclick="setClipTab('${escHtml(c.clip_id)}','youtube')">YouTube Shorts</button>
                <button type="button" id="tabbtn_instagram_${escHtml(c.clip_id)}" class="caption-tab ${tab === "instagram" ? "active" : ""}" onclick="setClipTab('${escHtml(c.clip_id)}','instagram')">Instagram Reels</button>
              </div>

              <div id="pane_tiktok_${escHtml(c.clip_id)}" style="display:${tab === "tiktok" ? "block" : "none"}">
                <div class="field" style="margin-bottom:0;">
                  <label><span>TikTok Caption</span><a href="javascript:copyField('tt_${escHtml(c.clip_id)}')" style="color:var(--cyan);text-decoration:none;">Kopieren</a></label>
                  <textarea id="tt_${escHtml(c.clip_id)}" rows="2">${escHtml(c.tiktok_caption)}</textarea>
                </div>
              </div>

              <div id="pane_youtube_${escHtml(c.clip_id)}" style="display:${tab === "youtube" ? "block" : "none"}">
                <div class="field" style="margin-bottom:8px;">
                  <label>YouTube Shorts Titel</label>
                  <input type="text" id="yt_title_${escHtml(c.clip_id)}" value="${escHtml(c.youtube_title)}">
                </div>
                <div class="field" style="margin-bottom:0;">
                  <label><span>Beschreibung</span><a href="javascript:copyField('yt_desc_${escHtml(c.clip_id)}')" style="color:var(--cyan);text-decoration:none;">Kopieren</a></label>
                  <textarea id="yt_desc_${escHtml(c.clip_id)}" rows="2">${escHtml(c.youtube_description)}</textarea>
                </div>
              </div>

              <div id="pane_instagram_${escHtml(c.clip_id)}" style="display:${tab === "instagram" ? "block" : "none"}">
                <div class="field" style="margin-bottom:0;">
                  <label><span>Instagram Reels Caption</span><a href="javascript:copyField('ig_${escHtml(c.clip_id)}')" style="color:var(--cyan);text-decoration:none;">Kopieren</a></label>
                  <textarea id="ig_${escHtml(c.clip_id)}" rows="2">${escHtml(c.instagram_caption)}</textarea>
                </div>
              </div>
            </div>
          </article>`;
        })
        .join("");

      return `
        <div class="manifest-toolbar">
          <div>
            <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
              <strong style="font-size:17px;">${escHtml(m.title || "Stream")}</strong>
              <span class="chip ${isUpload ? "cyan" : "purple"}">${isUpload ? "Stream-Upload" : "Twitch VOD"}</span>
              <span class="mono" style="font-size:12px;color:var(--muted)">${escHtml(m.uploader || "")} · ${fmtDuration(m.duration)} · ${(m.clips || []).length} Clips</span>
            </div>
          </div>
          <button class="btn btn-primary btn-sm" onclick="batchUploadManifest('${escHtml(m.vod_id)}')">
            Alle ${(m.clips || []).length} Clips automatisch hochladen
          </button>
        </div>
        <div class="clips-grid">${cards}</div>`;
    })
    .join("");
}

/* ==================== MAIN REFRESH ==================== */
async function refreshAll(forceClipsRender = false) {
  try {
    const res = await fetch("/api/status");
    APP_STATE = await res.json();
    hydrateSettingsOnce(APP_STATE.settings, APP_STATE.manifests);
    updatePipelineStepper(APP_STATE.scan || {});
    updateAccountsUI(APP_STATE.platforms || {}, Boolean(APP_STATE.ollama_ready));

    // Only re-render clip cards when manifest content actually changed (preserves playing videos & edits!)
    const sig = JSON.stringify(
      (APP_STATE.manifests || []).map((m) => ({
        id: m.vod_id,
        clips: (m.clips || []).map((c) => [c.clip_id, c.start, c.end, c.hook_text, c.layout, c.caption_style, c.upload_status]),
      }))
    );
    if (forceClipsRender || sig !== LAST_MANIFEST_SIG) {
      LAST_MANIFEST_SIG = sig;
      renderClipsStudio(APP_STATE.manifests || []);
    }
    if (APP_STATE.scan?.running && !POLL_TIMER) startPolling();
  } catch (err) {
    console.error("Status error:", err);
  }
}

/* ==================== BOOT ==================== */
document.addEventListener("DOMContentLoaded", () => {
  setupDropzone();
  document.getElementById("optAutopilot").addEventListener("change", updateLaunchButtonText);

  const params = new URLSearchParams(window.location.search);
  const tab = params.get("tab");
  if (tab && ["autopilot", "clips", "accounts", "settings"].includes(tab)) {
    switchView(tab);
  }
  if (params.get("oauth_ok")) {
    showToast(`${params.get("oauth_ok").toUpperCase()} erfolgreich per OAuth verknüpft!`, "ok");
    window.history.replaceState({}, "", "/");
  }
  if (params.get("oauth_error")) {
    showToast(`OAuth Fehler: ${params.get("oauth_error")}`, "err");
    window.history.replaceState({}, "", "/");
  }

  refreshAll(true);
});
