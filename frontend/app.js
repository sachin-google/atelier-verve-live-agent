/**
 * Atelier Verve — Live Avatar & ADK Multi-Agent Personal Stylist Frontend.
 *
 * Connects to:
 *  - /ws/live   : ADK Runner.run_live() (gemini-3.8-live, public v1, binary fMP4)
 *  - /api/chat  : ADK Runner.run_async() (text mode + native ToolConfirmation)
 *  - /api/approvals/{id}/decide : Persisted HITL gate for live avatar sessions
 */

const GUEST_STORAGE_KEY = "atelier_verve_guest_id";
const ACTIVE_CLIENT_KEY = "atelier_verve_client_id";

function getOrCreateGuestId() {
  let id = localStorage.getItem(GUEST_STORAGE_KEY);
  if (!id || !/^[a-z0-9][a-z0-9_-]{1,47}$/.test(id)) {
    const bytes = new Uint8Array(4);
    crypto.getRandomValues(bytes);
    const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
    id = `guest-${hex}`;
    localStorage.setItem(GUEST_STORAGE_KEY, id);
  }
  return id;
}

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function getInStockSizes(garment) {
  const inv = garment?.inventory || {};
  return Object.entries(inv)
    .filter(([, qty]) => qty > 0)
    .map(([size]) => size);
}

const State = {
  config: null,
  catalog: [],
  guestId: getOrCreateGuestId(),
  clientId: "",
  sessionId: null,
  connected: false,
  connecting: false,
  ws: null,
  avatarMode: "builtin", // "builtin" | "preset:julian_stylist" | "upload:<id>"
  builtinAvatar: "Ben",
  customAvatarMediaId: null,
  customVoiceMediaId: null,
  activeCategory: "all",
  highlightedIds: new Set(["blazer-01", "knit-02", "trouser-03"]),
  curatedLook: null,
  bag: null,
  orders: [],
  memories: [],
  seedPreferences: [],
  loyaltyProfile: null,
  memoryBackend: "sqlite",
  latestTraceId: "",
  // HITL queue
  approvalQueue: [],
  activeApproval: null,
  // MediaSource fMP4
  mediaSource: null,
  sourceBuffer: null,
  videoQueue: [],
  fmp4PendingBytes: new Uint8Array(0),
  msInitialized: false,
  videoChunksReceived: 0,
  // Audio / webcam
  audioOutCtx: null,
  audioOutWorklet: null,
  micActive: false,
  audioInCtx: null,
  audioInStream: null,
  audioInProcessor: null,
  audioInBuffer: [],
  audioInTimer: null,
  camActive: false,
  camStream: null,
  camTimer: null,
  // Voice recorder
  isRecordingVoice: false,
  voiceRecorder: null,
  voiceChunks: [],
  voiceStartMs: 0,
};

// ---------------------------------------------------------------------------
// Initialization
// ---------------------------------------------------------------------------

window.addEventListener("DOMContentLoaded", async () => {
  bindEvents();
  await loadConfig();
  await loadCatalog();
  await refreshClientState();
});

async function apiFetch(url, options = {}) {
  const res = await fetch(url, { credentials: "same-origin", ...options });
  if (res.status === 401) {
    window.location.replace("/login");
    throw new Error("Session expired. Redirecting to sign in.");
  }
  return res;
}

async function loadConfig() {
  try {
    const res = await apiFetch("/api/config");
    if (!res.ok) return;
    const cfg = await res.json();
    State.config = cfg;
    State.builtinAvatar = cfg.default_avatar || "Ben";

    // Client profile selector
    const savedClient = localStorage.getItem(ACTIVE_CLIENT_KEY);
    State.clientId = savedClient || State.guestId;
    populateClientProfiles(cfg.demo_profiles || []);

    // Live regions
    const locSel = document.getElementById("locationSelect");
    if (locSel && Array.isArray(cfg.live_locations)) {
      locSel.replaceChildren();
      for (const loc of cfg.live_locations) {
        const opt = document.createElement("option");
        opt.value = loc;
        opt.textContent = loc;
        opt.selected = loc === cfg.default_live_location;
        locSel.appendChild(opt);
      }
    }

    // Built-in avatars
    const avSel = document.getElementById("builtinAvatarSelect");
    if (avSel && Array.isArray(cfg.builtin_avatars)) {
      avSel.replaceChildren();
      for (const name of cfg.builtin_avatars) {
        const opt = document.createElement("option");
        opt.value = name;
        opt.textContent = name === cfg.default_avatar ? `${name} (Default)` : name;
        opt.selected = name === State.builtinAvatar;
        avSel.appendChild(opt);
      }
    }

    // Voices
    const voiceSel = document.getElementById("voiceSelect");
    if (voiceSel && Array.isArray(cfg.builtin_voices)) {
      voiceSel.replaceChildren();
      for (const name of cfg.builtin_voices) {
        const opt = document.createElement("option");
        opt.value = `builtin:${name}`;
        opt.textContent = name === cfg.default_voice ? `${name} (Default)` : name;
        opt.selected = name === cfg.default_voice;
        voiceSel.appendChild(opt);
      }
    }

    // Gate custom upload controls by server flag
    if (!cfg.enable_custom_media_upload) {
      for (const id of ["uploadAvatarPresetBtn", "directUploadVoiceBtn", "openVoiceModalBtn"]) {
        const el = document.getElementById(id);
        if (el) el.style.display = "none";
      }
    }

    if (!cfg.auth_required) {
      const logoutBtn = document.getElementById("logoutBtn");
      if (logoutBtn) logoutBtn.style.display = "none";
    }

    updateAvatarBadge();
  } catch (err) {
    console.warn("Failed to load config:", err);
  }
}

function populateClientProfiles(demoProfiles) {
  const sel = document.getElementById("clientProfileSelect");
  if (!sel) return;
  sel.replaceChildren();

  const options = [
    { id: State.guestId, label: `My Guest (${State.guestId})` },
    ...demoProfiles.map((p) => ({ id: p.client_id, label: p.display_label })),
  ];
  if (State.clientId && !options.some((o) => o.id === State.clientId)) {
    options.push({ id: State.clientId, label: `Custom (${State.clientId})` });
  }
  for (const item of options) {
    const opt = document.createElement("option");
    opt.value = item.id;
    opt.textContent = item.label;
    opt.selected = item.id === State.clientId;
    sel.appendChild(opt);
  }
  const customOpt = document.createElement("option");
  customOpt.value = "__custom__";
  customOpt.textContent = "Custom handle...";
  sel.appendChild(customOpt);
}

async function loadCatalog() {
  const res = await apiFetch("/api/catalog");
  if (!res.ok) return;
  const data = await res.json();
  State.catalog = data.items || [];
  if (!State.curatedLook && State.catalog.length >= 3) {
    const items = ["blazer-01", "knit-02", "trouser-03"]
      .map((id) => State.catalog.find((g) => g.id === id))
      .filter(Boolean);
    State.curatedLook = {
      look_title: "The Signature Atelier Edit",
      occasion: "Smart-Casual Evening",
      styling_note:
        "Unstructured Midnight Navy Cashmere Blazer layered over our 18-gauge Alabaster Silk-Cashmere Crewneck and Warm Sand Taupe single-pleat trousers.",
      items,
    };
    renderCuratedLook();
  }
  renderCatalog();
}

async function refreshClientState() {
  if (!State.clientId) return;
  try {
    const res = await apiFetch(`/api/state?client_id=${encodeURIComponent(State.clientId)}`);
    if (!res.ok) return;
    const data = await res.json();
    State.bag = data.bag;
    State.orders = data.orders || [];
    State.memories = data.memories || [];
    State.seedPreferences = data.seed_preferences || [];
    State.loyaltyProfile = data.loyalty_profile || null;
    State.memoryBackend = data.memory_backend || "sqlite";
    renderBag();
    renderMemoryAndOrders();

    for (const pending of data.pending_approvals || []) {
      enqueueApproval({ kind: "live_approval", ...pending });
    }
  } catch (err) {
    console.warn("Failed to refresh client state:", err);
  }
}

async function startNewSession() {
  if (State.connected) stopLiveSession();
  const res = await apiFetch("/api/sessions", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ client_id: State.clientId }),
  });
  if (!res.ok) return;
  const data = await res.json();
  setSessionId(data.session_id);
  const feed = document.getElementById("transcriptFeed");
  if (feed) feed.replaceChildren();
  appendBubble(
    "model",
    `Started a fresh session for ${State.clientId}. Your saved style preferences, bag, and past orders remain available across sessions.`
  );
  updateActivity("NEW SESSION", `Session ${data.session_id.slice(0, 12)} ready (memory preserved).`);
}

function setSessionId(sid) {
  State.sessionId = sid;
  const badge = document.getElementById("sessionIdBadge");
  if (badge) badge.textContent = sid ? `session: ${sid.slice(0, 10)}` : "session: new";
}

function setTraceId(traceId) {
  if (!traceId) return;
  State.latestTraceId = traceId;
  const chip = document.getElementById("latestTraceChip");
  if (chip) chip.textContent = `trace: ${traceId.slice(0, 12)}`;
}

// ---------------------------------------------------------------------------
// MediaSource fMP4 Player (atomic ftyp+moov & moof+mdat framing)
// ---------------------------------------------------------------------------

function initAvatarMediaSource() {
  const videoEl = document.getElementById("avatarVideoPlayer");
  if (!videoEl) return;

  State.videoQueue = [];
  State.fmp4PendingBytes = new Uint8Array(0);
  State.msInitialized = false;
  State.sourceBuffer = null;

  videoEl.playsInline = true;
  videoEl.autoplay = true;
  videoEl.onloadeddata = () => {
    videoEl.classList.add("active");
    videoEl.play().catch(() => {});
  };
  videoEl.onplaying = () => videoEl.classList.add("active");

  const MediaSourceClass = window.ManagedMediaSource || window.MediaSource;
  const codec = 'video/mp4; codecs="avc1.42c020, mp4a.40.2"';
  if (!MediaSourceClass || !MediaSourceClass.isTypeSupported(codec)) {
    console.warn("MediaSource codec unsupported:", codec);
    return;
  }

  State.mediaSource = new MediaSourceClass();
  videoEl.src = URL.createObjectURL(State.mediaSource);
  State.mediaSource.addEventListener("sourceopen", () => {
    try {
      State.sourceBuffer = State.mediaSource.addSourceBuffer(codec);
      try {
        State.sourceBuffer.mode = "sequence";
      } catch (_) {}
      State.sourceBuffer.addEventListener("updateend", () => {
        syncVideoToLiveEdge(videoEl);
        drainVideoQueue();
      });
      State.msInitialized = true;
      drainVideoQueue();
    } catch (err) {
      console.error("SourceBuffer init error:", err);
    }
  });
}

function syncVideoToLiveEdge(videoEl) {
  if (!videoEl?.buffered || videoEl.buffered.length === 0) return;
  try {
    const idx = videoEl.buffered.length - 1;
    const start = videoEl.buffered.start(idx);
    const end = videoEl.buffered.end(idx);
    const lag = end - videoEl.currentTime;
    if (videoEl.readyState >= 2 && !videoEl.classList.contains("active")) {
      videoEl.classList.add("active");
    }
    if (videoEl.currentTime < start) {
      videoEl.currentTime = start;
    } else if (lag > 0.9) {
      videoEl.currentTime = Math.max(start, end - 0.15);
    }
    if (lag > 0.35 && lag <= 0.9) {
      if (videoEl.playbackRate !== 1.08) videoEl.playbackRate = 1.08;
    } else if (videoEl.playbackRate !== 1.0) {
      videoEl.playbackRate = 1.0;
    }
    if (videoEl.paused && end > start + 0.05) {
      videoEl.play().catch(() => {});
    }
  } catch (_) {}
}

function concatUint8Arrays(arrays) {
  const total = arrays.reduce((sum, a) => sum + a.byteLength, 0);
  const out = new Uint8Array(total);
  let offset = 0;
  for (const arr of arrays) {
    out.set(arr, offset);
    offset += arr.byteLength;
  }
  return out;
}

function extractCompleteFmp4Boxes(incomingBytes) {
  const isFtypHeader =
    incomingBytes.byteLength >= 8 &&
    incomingBytes[4] === 0x66 &&
    incomingBytes[5] === 0x74 &&
    incomingBytes[6] === 0x79 &&
    incomingBytes[7] === 0x70;

  if (isFtypHeader && State.fmp4PendingBytes.byteLength > 0) {
    // Discard any truncated moof+mdat left by an interrupted turn or reconnect.
    State.fmp4PendingBytes = new Uint8Array(0);
  }

  const combined =
    State.fmp4PendingBytes.byteLength > 0
      ? concatUint8Arrays([State.fmp4PendingBytes, incomingBytes])
      : incomingBytes;

  const dv = new DataView(combined.buffer, combined.byteOffset, combined.byteLength);
  let offset = 0;
  const len = combined.byteLength;

  while (offset + 8 <= len) {
    const boxSize = dv.getUint32(offset, false);
    if (boxSize < 8) {
      State.fmp4PendingBytes = new Uint8Array(0);
      return null;
    }
    const b0 = combined[offset + 4];
    const b1 = combined[offset + 5];
    const b2 = combined[offset + 6];
    const b3 = combined[offset + 7];
    const isMoof = b0 === 0x6d && b1 === 0x6f && b2 === 0x6f && b3 === 0x66;
    const isFtyp = b0 === 0x66 && b1 === 0x74 && b2 === 0x79 && b3 === 0x70;

    if (isFtyp || isMoof) {
      if (offset + boxSize + 8 > len) break;
      const nextSize = dv.getUint32(offset + boxSize, false);
      if (nextSize < 8 || offset + boxSize + nextSize > len) break;
      offset += boxSize + nextSize;
    } else {
      if (offset + boxSize > len) break;
      offset += boxSize;
    }
  }

  if (offset > 0) {
    const ready = combined.slice(0, offset);
    State.fmp4PendingBytes = combined.slice(offset);
    return ready;
  }
  State.fmp4PendingBytes = combined;
  return null;
}

function appendVideoChunkBytes(bytes) {
  State.videoChunksReceived += 1;
  const counter = document.getElementById("videoChunksCounter");
  if (counter) counter.textContent = `${State.videoChunksReceived} chunks`;

  const fragment = extractCompleteFmp4Boxes(bytes);
  if (fragment && fragment.byteLength > 0) {
    State.videoQueue.push(fragment);
    drainVideoQueue();
  }
}

function drainVideoQueue() {
  if (!State.msInitialized || !State.sourceBuffer || State.sourceBuffer.updating) return;
  if (State.videoQueue.length === 0) return;
  const merged =
    State.videoQueue.length === 1
      ? State.videoQueue.shift()
      : concatUint8Arrays(State.videoQueue.splice(0, State.videoQueue.length));
  try {
    State.sourceBuffer.appendBuffer(merged);
  } catch (err) {
    console.warn("SourceBuffer append warning:", err);
  }
}

async function playPcmAudioBase64(b64) {
  try {
    if (!State.audioOutCtx) {
      State.audioOutCtx = new (window.AudioContext || window.webkitAudioContext)({
        sampleRate: 24000,
      });
      await State.audioOutCtx.audioWorklet.addModule("/frontend/pcm-processor.js");
      State.audioOutWorklet = new AudioWorkletNode(State.audioOutCtx, "pcm-processor");
      State.audioOutWorklet.connect(State.audioOutCtx.destination);
    }
    if (State.audioOutCtx.state === "suspended") await State.audioOutCtx.resume();
    const bin = atob(b64);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    const int16 = new Int16Array(bytes.buffer);
    const float32 = new Float32Array(int16.length);
    for (let i = 0; i < int16.length; i++) float32[i] = int16[i] / 32768;
    State.audioOutWorklet.port.postMessage(float32);
  } catch (err) {
    console.warn("PCM playback error:", err);
  }
}

// ---------------------------------------------------------------------------
// Live Avatar WebSocket (/ws/live)
// ---------------------------------------------------------------------------

function resolvedAvatarModeParam() {
  if (State.avatarMode === "preset:julian_stylist") return "preset:julian_stylist";
  if (State.avatarMode === "upload" && State.customAvatarMediaId) {
    return `upload:${State.customAvatarMediaId}`;
  }
  return `builtin:${State.builtinAvatar}`;
}

function startLiveSession() {
  if (State.connected || State.connecting) {
    stopLiveSession();
    return;
  }

  State.videoChunksReceived = 0;
  const counter = document.getElementById("videoChunksCounter");
  if (counter) counter.textContent = "0 chunks";
  initAvatarMediaSource();
  setConnectionState("connecting");

  const location = document.getElementById("locationSelect")?.value || "us-central1";
  const voiceMode = document.getElementById("voiceSelect")?.value || "builtin:Puck";
  const params = new URLSearchParams({
    client_id: State.clientId,
    location,
    avatar_mode: resolvedAvatarModeParam(),
    fallback_avatar: State.builtinAvatar,
    voice_mode: voiceMode,
  });
  if (State.sessionId) params.set("session_id", State.sessionId);

  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  const ws = new WebSocket(`${proto}//${window.location.host}/ws/live?${params.toString()}`);
  ws.binaryType = "arraybuffer";
  State.ws = ws;

  ws.onmessage = (event) => {
    if (event.data instanceof ArrayBuffer) {
      appendVideoChunkBytes(new Uint8Array(event.data));
      return;
    }
    try {
      handleLiveJsonMessage(JSON.parse(event.data));
    } catch (err) {
      console.warn("Invalid WS JSON:", err);
    }
  };

  ws.onerror = () => {
    updateActivity("LIVE ERROR", "WebSocket error while connecting to Live Avatar.");
  };

  ws.onclose = (ev) => {
    if (State.ws === ws) {
      const wasActive = State.connected || State.connecting;
      stopLiveSession(true);
      if (wasActive && ev.code !== 1000) {
        updateActivity("LIVE ENDED", ev.reason || `Connection closed (code ${ev.code}).`);
      }
    }
  };
}

function stopLiveSession(fromClose = false) {
  stopMicrophone();
  stopWebcam();
  const ws = State.ws;
  State.ws = null;
  if (ws && !fromClose) {
    try {
      if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: "stop" }));
      ws.close(1000, "Client stopped");
    } catch (_) {}
  }
  const videoEl = document.getElementById("avatarVideoPlayer");
  if (videoEl) {
    videoEl.classList.remove("active");
    videoEl.pause();
  }
  setConnectionState("idle");
}

function handleLiveJsonMessage(msg) {
  switch (msg.type) {
    case "ready":
      setSessionId(msg.session_id);
      setTraceId(msg.trace_id);
      setConnectionState("connected");
      updateActivity(
        "LIVE STREAMING",
        `Connected to ${msg.model} (${msg.location}, ${msg.api_version}) • ${msg.avatar}`
      );
      break;
    case "input_transcription":
      if (msg.text) {
        if (msg.finished) {
          activeInputText = "";
          setCaption(`You: "${msg.text}"`);
          appendBubble("user", msg.text);
        } else {
          activeInputText += msg.text;
          setCaption(`You: "${activeInputText}"`);
        }
      }
      break;
    case "output_transcription":
      if (msg.text) {
        const displayText = updateStreamingModelBubble(msg.text, Boolean(msg.finished));
        setCaption(displayText);
      }
      break;
    case "audio":
      if (msg.data) playPcmAudioBase64(msg.data);
      break;
    case "interrupted":
      State.fmp4PendingBytes = new Uint8Array(0);
      activeModelBubble = null;
      if (State.audioOutWorklet) State.audioOutWorklet.port.postMessage("CLEAR");
      break;
    case "stream_reset":
      initAvatarMediaSource();
      break;
    case "turn_complete":
      activeModelBubble = null;
      setTimeout(refreshClientState, 1800);
      break;
    case "ui_event":
      applyUiEvent(msg);
      break;
    case "notice":
      updateActivity("NOTICE", msg.message);
      appendBubble("tool", msg.message);
      break;
    case "error":
      updateActivity("LIVE ERROR", msg.message);
      appendBubble("tool", msg.message);
      break;
    default:
      break;
  }
}

// ---------------------------------------------------------------------------
// Text Chat (/api/chat) & Dual-Mode Message Dispatch
// ---------------------------------------------------------------------------

async function sendUserMessage(rawText) {
  const text = (rawText || "").trim();
  if (!text) return;

  appendBubble("user", text);

  if (State.connected && State.ws?.readyState === WebSocket.OPEN) {
    State.ws.send(JSON.stringify({ type: "text", text }));
    return;
  }

  const sendBtn = document.getElementById("sendChatBtn");
  if (sendBtn) {
    sendBtn.disabled = true;
    sendBtn.textContent = "...";
  }
  updateActivity("THINKING", "Julian is coordinating ADK specialists...");

  try {
    const res = await apiFetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        client_id: State.clientId,
        session_id: State.sessionId,
        message: text,
      }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || data.error || "Chat request failed.");

    setSessionId(data.session_id);
    setTraceId(data.trace_id);
    for (const ev of data.ui_events || []) applyUiEvent(ev);
    if (data.bag) {
      State.bag = data.bag;
      renderBag();
    }
    if (data.reply) {
      appendBubble("model", data.reply);
      setCaption(data.reply.slice(0, 220));
    }
    for (const conf of data.pending_confirmations || []) {
      enqueueApproval(conf);
    }
    updateActivity("READY", `Completed in ${data.duration_ms} ms (ADK text mode).`);
    // Refresh shortly after so async background memory writes appear in the drawer.
    setTimeout(refreshClientState, 1800);
  } catch (err) {
    updateActivity("ERROR", err.message);
    appendBubble("tool", `Error: ${err.message}`);
  } finally {
    if (sendBtn) {
      sendBtn.disabled = false;
      sendBtn.textContent = "Send";
    }
  }
}

function applyUiEvent(envelope) {
  const { event, data } = envelope || {};
  if (!event || !data) return;

  if (event === "catalog_highlighted") {
    State.highlightedIds = new Set(data.product_ids || []);
    if (data.category) {
      State.activeCategory = data.category;
      syncCategoryPills();
    }
    renderCatalog();
  } else if (event === "product_spotlight") {
    State.highlightedIds.add(data.id);
    renderCatalog();
    openSpotlightModal(data);
  } else if (event === "lookbook_published") {
    State.curatedLook = data;
    State.highlightedIds = new Set((data.items || []).map((i) => i.id));
    renderCuratedLook();
    renderCatalog();
  } else if (event === "bag_updated") {
    State.bag = data;
    renderBag();
  } else if (event === "order_confirmed") {
    State.orders = [data, ...State.orders.filter((o) => o.order_id !== data.order_id)];
    renderMemoryAndOrders();
    appendBubble(
      "tool",
      `Order confirmed: ${data.order_id} ($${Number(data.total_usd).toLocaleString()} USD, synthetic).`
    );
  } else if (event === "approval_required") {
    enqueueApproval({ kind: "live_approval", ...data });
  } else if (event === "tool_activity") {
    if (data.phase === "intent") {
      updateActivity(`TOOL: ${data.tool_name}`, `${data.agent_name} invoking ${data.tool_name}`);
      appendBubble("tool", `[intent] ${data.agent_name} -> ${data.tool_name}`);
    } else if (data.phase === "outcome") {
      updateActivity(
        `DONE: ${data.tool_name}`,
        `${data.status} (${data.duration_ms} ms) — ${data.summary || ""}`
      );
      appendBubble(
        "tool",
        `[outcome] ${data.tool_name}: ${data.status} (${data.duration_ms} ms)`
      );
    }
  }
}

// ---------------------------------------------------------------------------
// Human-in-the-Loop (HITL) Approval Modal
// ---------------------------------------------------------------------------

function approvalKey(item) {
  return item.kind === "adk_confirmation"
    ? `adk:${item.function_call_id}`
    : `live:${item.approval_id}`;
}

function enqueueApproval(item) {
  const key = approvalKey(item);
  if (State.activeApproval && approvalKey(State.activeApproval) === key) return;
  if (State.approvalQueue.some((a) => approvalKey(a) === key)) return;
  State.approvalQueue.push(item);
  if (!State.activeApproval) showNextApproval();
}

function showNextApproval() {
  const modal = document.getElementById("hitlApprovalModal");
  const next = State.approvalQueue.shift() || null;
  State.activeApproval = next;
  if (!next || !modal) {
    modal?.classList.remove("open");
    return;
  }
  const titleMap = {
    submit_checkout_order: "Confirm Synthetic Checkout Order",
    clear_entire_shopping_bag: "Confirm Clearing Shopping Bag",
    apply_vip_loyalty_discount: "Approve High-Value VIP Discount",
  };
  document.getElementById("hitlModalTitle").textContent =
    titleMap[next.action_type] || `Confirm ${next.action_type}`;
  document.getElementById("hitlSummaryText").textContent = next.summary || "";
  document.getElementById("hitlPayloadJson").textContent = JSON.stringify(
    next.payload || {},
    null,
    2
  );
  document.getElementById("hitlNoteInput").value = "";
  modal.classList.add("open");
  updateActivity("HITL PAUSED", `Awaiting your approval for ${next.action_type}.`);
}

async function submitApprovalDecision(approved) {
  const item = State.activeApproval;
  if (!item) return;
  const note = document.getElementById("hitlNoteInput")?.value.trim() || "";
  const approveBtn = document.getElementById("hitlApproveBtn");
  const rejectBtn = document.getElementById("hitlRejectBtn");
  approveBtn.disabled = true;
  rejectBtn.disabled = true;

  try {
    if (item.kind === "adk_confirmation") {
      const res = await apiFetch("/api/chat/confirm", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          client_id: State.clientId,
          session_id: State.sessionId,
          invocation_id: item.invocation_id,
          function_call_id: item.function_call_id,
          approved,
          note,
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Confirmation failed.");
      setTraceId(data.trace_id);
      for (const ev of data.ui_events || []) applyUiEvent(ev);
      if (data.bag) {
        State.bag = data.bag;
        renderBag();
      }
      if (data.orders) {
        State.orders = data.orders;
        renderMemoryAndOrders();
      }
      appendBubble(
        "tool",
        `[HITL] ${approved ? "Approved" : "Rejected"} ${item.action_type}`
      );
      if (data.reply) appendBubble("model", data.reply);
      for (const conf of data.pending_confirmations || []) enqueueApproval(conf);
    } else {
      const res = await apiFetch(
        `/api/approvals/${encodeURIComponent(item.approval_id)}/decide`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ client_id: State.clientId, approved, note }),
        }
      );
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Approval decision failed.");
      if (data.bag) {
        State.bag = data.bag;
        renderBag();
      }
      if (data.orders) {
        State.orders = data.orders;
        renderMemoryAndOrders();
      }
      const msg = data.approval?.result?.message || (approved ? "Approved." : "Rejected.");
      appendBubble("tool", `[HITL] ${msg}`);
      updateActivity(approved ? "HITL APPROVED" : "HITL REJECTED", msg);
    }
  } catch (err) {
    appendBubble("tool", `HITL error: ${err.message}`);
    updateActivity("HITL ERROR", err.message);
  } finally {
    approveBtn.disabled = false;
    rejectBtn.disabled = false;
    showNextApproval();
  }
}

// ---------------------------------------------------------------------------
// Microphone (16 kHz PCM) & Webcam (1 FPS JPEG)
// ---------------------------------------------------------------------------

function int16ArrayToBase64(chunks) {
  const totalSamples = chunks.reduce((s, c) => s + c.length, 0);
  const merged = new Int16Array(totalSamples);
  let offset = 0;
  for (const c of chunks) {
    merged.set(c, offset);
    offset += c.length;
  }
  const bytes = new Uint8Array(merged.buffer);
  let bin = "";
  for (let i = 0; i < bytes.length; i += 0x8000) {
    bin += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  }
  return btoa(bin);
}

async function toggleMicrophone() {
  if (State.micActive) {
    stopMicrophone();
    return;
  }
  if (!State.connected && !State.connecting) startLiveSession();
  try {
    State.audioInCtx = new (window.AudioContext || window.webkitAudioContext)({
      sampleRate: 16000,
    });
    State.audioInStream = await navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, sampleRate: 16000, echoCancellation: true, noiseSuppression: true },
    });
    const src = State.audioInCtx.createMediaStreamSource(State.audioInStream);
    await State.audioInCtx.audioWorklet.addModule("/frontend/input-processor.js");
    State.audioInProcessor = new AudioWorkletNode(State.audioInCtx, "input-processor");
    State.audioInBuffer = [];
    State.audioInProcessor.port.onmessage = (e) => {
      if (e.data) State.audioInBuffer.push(e.data);
    };
    src.connect(State.audioInProcessor);

    State.audioInTimer = setInterval(() => {
      if (!State.audioInBuffer.length) return;
      const batch = State.audioInBuffer.splice(0, State.audioInBuffer.length);
      if (State.connected && State.ws?.readyState === WebSocket.OPEN) {
        State.ws.send(JSON.stringify({ type: "audio", data: int16ArrayToBase64(batch) }));
      }
    }, 100);

    State.micActive = true;
    const btn = document.getElementById("toggleMicBtn");
    if (btn) {
      btn.classList.add("active");
      btn.textContent = "Mic On";
    }
  } catch (err) {
    updateActivity("MIC ERROR", err.message);
  }
}

function stopMicrophone() {
  if (State.audioInTimer) {
    clearInterval(State.audioInTimer);
    State.audioInTimer = null;
  }
  if (State.micActive && State.connected && State.ws?.readyState === WebSocket.OPEN) {
    try {
      State.ws.send(JSON.stringify({ type: "audio_end" }));
    } catch (_) {}
  }
  State.audioInStream?.getTracks().forEach((t) => t.stop());
  State.audioInStream = null;
  State.audioInCtx?.close().catch(() => {});
  State.audioInCtx = null;
  State.audioInBuffer = [];
  State.micActive = false;
  const btn = document.getElementById("toggleMicBtn");
  if (btn) {
    btn.classList.remove("active");
    btn.textContent = "Mic Off";
  }
}

async function toggleWebcam() {
  if (State.camActive) {
    stopWebcam();
    return;
  }
  try {
    State.camStream = await navigator.mediaDevices.getUserMedia({
      video: { width: 640, height: 480 },
    });
    const box = document.getElementById("webcamPipBox");
    const vid = document.getElementById("webcamPreviewVideo");
    const canvas = document.getElementById("webcamCaptureCanvas");
    if (vid) vid.srcObject = State.camStream;
    box?.classList.add("active");
    State.camTimer = setInterval(() => {
      if (!vid?.videoWidth || !canvas) return;
      canvas.width = vid.videoWidth;
      canvas.height = vid.videoHeight;
      canvas.getContext("2d").drawImage(vid, 0, 0);
      const b64 = canvas.toDataURL("image/jpeg", 0.78).split(",")[1];
      if (State.connected && State.ws?.readyState === WebSocket.OPEN) {
        State.ws.send(JSON.stringify({ type: "image", data: b64 }));
      }
    }, 1000);
    State.camActive = true;
    const btn = document.getElementById("toggleCamBtn");
    if (btn) {
      btn.classList.add("active");
      btn.textContent = "Cam On";
    }
  } catch (err) {
    updateActivity("CAM ERROR", err.message);
  }
}

function stopWebcam() {
  if (State.camTimer) {
    clearInterval(State.camTimer);
    State.camTimer = null;
  }
  State.camStream?.getTracks().forEach((t) => t.stop());
  State.camStream = null;
  document.getElementById("webcamPipBox")?.classList.remove("active");
  State.camActive = false;
  const btn = document.getElementById("toggleCamBtn");
  if (btn) {
    btn.classList.remove("active");
    btn.textContent = "Outfit Cam";
  }
}

// ---------------------------------------------------------------------------
// Session-Scoped Custom Avatar & Voice Uploads
// ---------------------------------------------------------------------------

function readFileAsDataUrl(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onloadend = () => resolve(reader.result);
    reader.onerror = reject;
    reader.readAsDataURL(file);
  });
}

async function uploadCustomAvatar(file) {
  try {
    updateActivity("AVATAR PREP", "Normalizing portrait to 704x1280 RGB PNG (session-only)...");
    const dataUrl = await readFileAsDataUrl(file);
    const res = await apiFetch("/api/media/avatar", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ image_base64: dataUrl, landscape: false }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "Avatar upload failed.");
    State.customAvatarMediaId = data.media_id;
    State.avatarMode = "upload";
    const preview = document.getElementById("avatarReferencePreview");
    if (preview) preview.src = data.preview_data_url;
    syncAvatarPresetButtons();
    updateAvatarBadge(`Custom ${data.width}x${data.height} (${data.size_kb} KB)`);
    updateActivity("AVATAR READY", "Session-only custom avatar ready (not saved to disk).");
  } catch (err) {
    updateActivity("AVATAR ERROR", err.message);
  }
}

async function uploadCustomVoice(file) {
  const statusEl = document.getElementById("voiceStatusText");
  try {
    if (statusEl) statusEl.textContent = "Normalizing to 24 kHz mono PCM WAV...";
    const dataUrl = await readFileAsDataUrl(file);
    const res = await apiFetch("/api/media/voice", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ audio_base64: dataUrl, filename: file.name }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "Voice upload failed.");
    State.customVoiceMediaId = data.media_id;

    const sel = document.getElementById("voiceSelect");
    let opt = sel.querySelector('option[data-custom="1"]');
    if (!opt) {
      opt = document.createElement("option");
      opt.dataset.custom = "1";
      sel.prepend(opt);
    }
    opt.value = `upload:${data.media_id}`;
    opt.textContent = `Custom Voice (${data.duration_sec}s, session-only)`;
    opt.selected = true;

    const box = document.getElementById("customVoicePreviewBox");
    const badge = document.getElementById("customVoiceBadgeText");
    const audio = document.getElementById("customVoiceAudioPreview");
    if (box) box.style.display = "flex";
    if (badge) badge.textContent = `Session-only voice: ${data.filename} (${data.duration_sec}s)`;
    if (audio) audio.src = data.preview_data_url;
    if (statusEl) statusEl.textContent = `Ready (${data.duration_sec}s, ${data.size_kb} KB).`;
    updateActivity("VOICE READY", `Session-only custom voice loaded (${data.duration_sec}s).`);
  } catch (err) {
    if (statusEl) statusEl.textContent = `Error: ${err.message}`;
    updateActivity("VOICE ERROR", err.message);
  }
}

async function toggleVoiceRecording() {
  const btn = document.getElementById("startVoiceRecordBtn");
  const statusEl = document.getElementById("voiceStatusText");
  if (State.isRecordingVoice) {
    const elapsed = (Date.now() - State.voiceStartMs) / 1000;
    if (elapsed < 6) {
      if (statusEl) statusEl.textContent = `Keep reading (at least 6–10s; now ${elapsed.toFixed(1)}s).`;
      return;
    }
    State.voiceRecorder?.stop();
    State.isRecordingVoice = false;
    return;
  }
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    const mime = MediaRecorder.isTypeSupported("audio/webm") ? "audio/webm" : "";
    State.voiceChunks = [];
    State.voiceRecorder = mime ? new MediaRecorder(stream, { mimeType: mime }) : new MediaRecorder(stream);
    State.voiceRecorder.ondataavailable = (e) => {
      if (e.data?.size > 0) State.voiceChunks.push(e.data);
    };
    State.voiceRecorder.onstop = async () => {
      stream.getTracks().forEach((t) => t.stop());
      const blob = new Blob(State.voiceChunks, { type: mime || "audio/webm" });
      await uploadCustomVoice(new File([blob], "session_voice.webm", { type: blob.type }));
      if (btn) btn.textContent = "Re-Record 15s Sample";
    };
    State.voiceRecorder.start();
    State.voiceStartMs = Date.now();
    State.isRecordingVoice = true;
    if (btn) btn.textContent = "Stop Recording";
    if (statusEl) statusEl.textContent = "Recording... read the passage aloud for 10–15 seconds.";
  } catch (err) {
    if (statusEl) statusEl.textContent = `Mic error: ${err.message}`;
  }
}

// ---------------------------------------------------------------------------
// Direct Bag Helpers & Rendering
// ---------------------------------------------------------------------------

async function addToBagDirect(productId, size) {
  const res = await apiFetch("/api/bag/add", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      client_id: State.clientId,
      session_id: State.sessionId || "ui-direct",
      product_id: productId,
      size,
      quantity: 1,
    }),
  });
  const data = await res.json();
  if (!res.ok) {
    updateActivity("BAG ERROR", data.message || "Could not add item.");
    return;
  }
  State.bag = data.bag;
  renderBag();
  updateActivity("BAG UPDATED", data.message);
}

async function removeFromBagDirect(productId, size) {
  const res = await apiFetch("/api/bag/remove", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      client_id: State.clientId,
      session_id: State.sessionId || "ui-direct",
      product_id: productId,
      size,
    }),
  });
  const data = await res.json();
  if (res.ok && data.bag) {
    State.bag = data.bag;
    renderBag();
  }
}

function renderCatalog() {
  const grid = document.getElementById("catalogGrid");
  if (!grid) return;
  grid.replaceChildren();

  const items =
    State.activeCategory === "all"
      ? State.catalog
      : State.catalog.filter((g) => g.category === State.activeCategory);

  for (const g of items) {
    const isPick = State.highlightedIds.has(g.id);
    const inStock = getInStockSizes(g);
    const defaultSize = inStock.includes("M") ? "M" : inStock[0] || "";
    const card = document.createElement("article");
    card.className = `product-card${isPick ? " stylist-pick" : ""}`;
    card.innerHTML = `
      <span class="stylist-pick-ribbon">&#10022; Julian's Pick</span>
      <div class="product-img-wrap">
        <img src="${escapeHtml(g.image)}" alt="${escapeHtml(g.name)}" loading="lazy" />
      </div>
      <div class="product-card-body">
        <span class="product-category-tag">${escapeHtml(g.category)} &bull; ${escapeHtml(g.color)}</span>
        <h4 class="product-title">${escapeHtml(g.name)}</h4>
        <p class="product-fabric">${escapeHtml(g.fabric)}</p>
        <div class="product-card-footer">
          <span class="product-price">$${Number(g.price_usd).toLocaleString()}</span>
          <div style="display:flex; gap:6px;">
            <button class="btn btn-outline" data-inspect="${escapeHtml(g.id)}" style="padding:5px 9px; font-size:11.5px;" type="button">Details</button>
            <button class="btn btn-primary" data-add="${escapeHtml(g.id)}" data-size="${escapeHtml(defaultSize)}" style="padding:5px 9px; font-size:11.5px;" type="button" ${defaultSize ? "" : "disabled"}>+ Bag</button>
          </div>
        </div>
      </div>
    `;
    grid.appendChild(card);
  }

  grid.querySelectorAll("[data-inspect]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const g = State.catalog.find((item) => item.id === btn.dataset.inspect);
      if (g) openSpotlightModal(g);
    });
  });
  grid.querySelectorAll("[data-add]").forEach((btn) => {
    btn.addEventListener("click", () => addToBagDirect(btn.dataset.add, btn.dataset.size));
  });
}

function renderCuratedLook() {
  const card = document.getElementById("curatedOutfitCard");
  if (!card || !State.curatedLook) return;
  card.classList.add("visible");
  document.getElementById("curatedLookTitle").textContent = State.curatedLook.look_title;
  document.getElementById("curatedLookOccasion").textContent =
    State.curatedLook.occasion || "Curated Edit";
  document.getElementById("curatedLookNote").textContent = State.curatedLook.styling_note;

  const row = document.getElementById("curatedLookItemsRow");
  row.replaceChildren();
  for (const item of State.curatedLook.items || []) {
    const div = document.createElement("div");
    div.className = "outfit-mini-item";
    div.innerHTML = `
      <img src="${escapeHtml(item.image)}" alt="${escapeHtml(item.name)}" />
      <div>
        <div style="font-size:12px; font-weight:700;">${escapeHtml(item.name)}</div>
        <div style="font-size:11px; color:var(--text-secondary);">${escapeHtml(item.color)} &bull; $${Number(item.price_usd).toLocaleString()}</div>
      </div>
    `;
    row.appendChild(div);
  }
}

function renderBag() {
  const bag = State.bag || {
    items: [],
    item_count: 0,
    subtotal_usd: 0,
    discount_code: null,
    discount_percent: 0,
    discount_amount_usd: 0,
    total_usd: 0,
  };
  const list = document.getElementById("shoppingBagList");
  if (!list) return;
  list.replaceChildren();

  if (!bag.items.length) {
    const empty = document.createElement("div");
    empty.style.cssText = "font-size:12px; color:var(--text-muted); text-align:center; padding:14px 0;";
    empty.textContent = "Your bag is empty. Ask Julian to curate an outfit or add a piece.";
    list.appendChild(empty);
  } else {
    for (const item of bag.items) {
      const row = document.createElement("div");
      row.className = "bag-item-row";
      row.innerHTML = `
        <img src="${escapeHtml(item.image)}" alt="${escapeHtml(item.name)}" />
        <div class="bag-item-info">
          <h4>${escapeHtml(item.name)}</h4>
          <p>Size ${escapeHtml(item.size)} &bull; Qty ${item.quantity} &bull; $${Number(item.line_total_usd).toLocaleString()}</p>
        </div>
        <button class="btn btn-ghost" data-rm="${escapeHtml(item.product_id)}" data-size="${escapeHtml(item.size)}" style="padding:4px 8px; font-size:11px;" type="button" aria-label="Remove item">&times;</button>
      `;
      list.appendChild(row);
    }
    list.querySelectorAll("[data-rm]").forEach((btn) => {
      btn.addEventListener("click", () => removeFromBagDirect(btn.dataset.rm, btn.dataset.size));
    });
  }

  document.getElementById("bagCountBadge").textContent =
    `${bag.item_count} item${bag.item_count === 1 ? "" : "s"}`;
  document.getElementById("bagSubtotalValue").textContent =
    `$${Number(bag.subtotal_usd).toLocaleString()}`;
  const discRow = document.getElementById("bagDiscountRow");
  discRow.style.display = bag.discount_percent > 0 ? "flex" : "none";
  if (bag.discount_percent > 0) {
    document.getElementById("bagDiscountLabel").textContent =
      `${bag.discount_code} (-${bag.discount_percent}%)`;
    document.getElementById("bagDiscountValue").textContent =
      `-$${Number(bag.discount_amount_usd).toLocaleString()}`;
  }
  document.getElementById("bagTotalValue").textContent =
    `$${Number(bag.total_usd).toLocaleString()}`;
  const checkoutBtn = document.getElementById("requestCheckoutBtn");
  if (checkoutBtn) checkoutBtn.disabled = bag.item_count === 0;
}

function renderMemoryAndOrders() {
  const strip = document.getElementById("loyaltyStrip");
  if (strip && State.loyaltyProfile) {
    const p = State.loyaltyProfile;
    strip.innerHTML = `
      <span><strong>${escapeHtml(p.loyalty_tier)}</strong> &bull; ${Number(p.points_balance).toLocaleString()} pts</span>
      <code>${escapeHtml(p.standard_promo_code)} (${p.standard_discount_percent}%)</code>
    `;
  }

  const memList = document.getElementById("memoryList");
  if (memList) {
    memList.replaceChildren();
    const combined = [
      ...State.memories.map((m) => ({
        text: m.content,
        tag: m.category,
        meta: m.redaction_method,
      })),
      ...State.seedPreferences.map((text) => ({
        text,
        tag: "demo-seed",
        meta: "synthetic",
      })),
    ];
    if (!combined.length) {
      const empty = document.createElement("div");
      empty.className = "memory-item";
      empty.style.color = "var(--text-muted)";
      empty.textContent = "No saved preferences yet. Share your size, preferred colors, or budget in chat.";
      memList.appendChild(empty);
    } else {
      for (const m of combined) {
        const el = document.createElement("div");
        el.className = "memory-item";
        el.innerHTML = `
          <div>${escapeHtml(m.text)}</div>
          <div class="memory-meta"><span>${escapeHtml(m.tag)}</span><span>${escapeHtml(m.meta)}</span></div>
        `;
        memList.appendChild(el);
      }
    }
  }

  const ordList = document.getElementById("ordersList");
  if (ordList) {
    ordList.replaceChildren();
    if (!State.orders.length) {
      const empty = document.createElement("div");
      empty.className = "order-item";
      empty.style.color = "var(--text-muted)";
      empty.textContent = "No confirmed synthetic orders yet.";
      ordList.appendChild(empty);
    } else {
      for (const o of State.orders) {
        const el = document.createElement("div");
        el.className = "order-item";
        el.innerHTML = `
          <div><strong>${escapeHtml(o.order_id)}</strong> &bull; $${Number(o.total_usd).toLocaleString()} USD (${o.items.length} line${o.items.length === 1 ? "" : "s"})</div>
          <div class="order-meta"><span>${escapeHtml(o.delivery_method)}</span><span>${escapeHtml(o.status)}</span></div>
        `;
        ordList.appendChild(el);
      }
    }
  }
}

function openSpotlightModal(garment) {
  const modal = document.getElementById("productSpotlightModal");
  if (!modal) return;
  document.getElementById("spotlightImg").src = garment.image;
  document.getElementById("spotlightCategory").textContent =
    `${garment.category.toUpperCase()} • ${garment.color} • ${garment.id}`;
  document.getElementById("spotlightTitle").textContent = garment.name;
  document.getElementById("spotlightPrice").textContent =
    `$${Number(garment.price_usd).toLocaleString()}`;
  document.getElementById("spotlightFabric").textContent = `${garment.fabric} (${garment.fit})`;
  document.getElementById("spotlightCare").textContent = garment.care || "";
  document.getElementById("spotlightStock").textContent = garment.availability_note;
  document.getElementById("spotlightNote").textContent = garment.styling_note;

  const sizeSel = document.getElementById("spotlightSizeSelect");
  sizeSel.replaceChildren();
  for (const [size, qty] of Object.entries(garment.inventory || {})) {
    const opt = document.createElement("option");
    opt.value = size;
    opt.disabled = qty <= 0;
    opt.textContent = qty > 0 ? `${size} (${qty} left)` : `${size} (Out of stock)`;
    sizeSel.appendChild(opt);
  }
  const firstAvailable = getInStockSizes(garment)[0];
  if (firstAvailable) sizeSel.value = firstAvailable;

  document.getElementById("spotlightAddBagBtn").onclick = async () => {
    if (!sizeSel.value) return;
    await addToBagDirect(garment.id, sizeSel.value);
    modal.classList.remove("open");
  };
  modal.classList.add("open");
}

function updateActivity(tag, msg) {
  const t = document.getElementById("stylistActivityTag");
  const m = document.getElementById("stylistActivityMsg");
  if (t) t.textContent = tag;
  if (m) m.textContent = msg;
}

function setCaption(text) {
  const el = document.getElementById("liveAvatarCaption");
  if (el) el.textContent = text;
}

let activeInputText = "";
let activeModelBubble = null;
function updateStreamingModelBubble(text, finished) {
  const feed = document.getElementById("transcriptFeed");
  if (!feed) return text;
  if (!activeModelBubble) {
    activeModelBubble = document.createElement("div");
    activeModelBubble.className = "msg-bubble model";
    feed.appendChild(activeModelBubble);
  }
  // Gemini 3.8 Live emits incremental deltas while finished=false and the full
  // utterance once finished=true.
  if (finished) {
    activeModelBubble.textContent = text;
    activeModelBubble = null;
    feed.scrollTop = feed.scrollHeight;
    return text;
  }
  activeModelBubble.textContent = (activeModelBubble.textContent || "") + text;
  feed.scrollTop = feed.scrollHeight;
  return activeModelBubble.textContent;
}

function appendBubble(role, text) {
  activeModelBubble = null;
  const feed = document.getElementById("transcriptFeed");
  if (!feed) return;
  const div = document.createElement("div");
  div.className = `msg-bubble ${role}`;
  div.textContent = text;
  feed.appendChild(div);
  feed.scrollTop = feed.scrollHeight;
}

function setConnectionState(state) {
  State.connected = state === "connected";
  State.connecting = state === "connecting";
  const badge = document.getElementById("connectionStatusBadge");
  const text = document.getElementById("connectionStatusText");
  const startBtn = document.getElementById("startSessionBtn");
  const stageBtn = document.getElementById("stageStartStopBtn");
  const modeLabel = document.getElementById("composerModeLabel");

  badge?.classList.toggle("connected", State.connected);
  badge?.classList.toggle("connecting", State.connecting);
  if (State.connected) {
    if (text) text.textContent = "Live Avatar Connected";
    if (startBtn) startBtn.textContent = "Stop Live Avatar";
    if (stageBtn) stageBtn.textContent = "Stop Live";
    if (modeLabel) modeLabel.innerHTML = "Sending via Live Avatar (<code>/ws/live</code>)";
  } else if (State.connecting) {
    if (text) text.textContent = "Connecting...";
    if (startBtn) startBtn.textContent = "Cancel";
    if (stageBtn) stageBtn.textContent = "Cancel";
  } else {
    if (text) text.textContent = "Text Mode Ready";
    if (startBtn) startBtn.textContent = "Start Live Avatar";
    if (stageBtn) stageBtn.textContent = "Start Live";
    if (modeLabel) modeLabel.innerHTML = "Sending via ADK Text Mode (<code>/api/chat</code>)";
  }
}

function syncCategoryPills() {
  document.querySelectorAll(".category-pill").forEach((pill) => {
    pill.classList.toggle("active", pill.dataset.category === State.activeCategory);
  });
}

function syncAvatarPresetButtons() {
  document.querySelectorAll(".preset-thumb-btn").forEach((btn) => {
    btn.classList.toggle("selected", btn.dataset.avatarMode === State.avatarMode);
  });
}

function updateAvatarBadge(override) {
  const badge = document.getElementById("avatarSpecBadge");
  const meta = document.getElementById("builtinThumbMeta");
  if (meta) meta.textContent = `${State.builtinAvatar} (Default)`;
  if (!badge) return;
  if (override) {
    badge.textContent = override;
  } else if (State.avatarMode === "preset:julian_stylist") {
    badge.textContent = "Julian 704x1280 PNG";
  } else {
    badge.textContent = `Built-in: ${State.builtinAvatar}`;
  }
}

function toggleFullscreen() {
  const stage = document.getElementById("avatarStageViewport");
  if (!stage) return;
  const active = stage.classList.toggle("is-fullscreen");
  document.body.classList.toggle("avatar-fullscreen-lock", active);
  if (active && stage.requestFullscreen) {
    stage.requestFullscreen().catch(() => {});
  } else if (!active && document.fullscreenElement) {
    document.exitFullscreen().catch(() => {});
  }
  const label = active ? "Exit Full" : "Full Screen";
  for (const id of ["toggleFullscreenBtn", "stageFullscreenTopBtn", "studioFullscreenHeaderBtn"]) {
    const el = document.getElementById(id);
    if (el) el.textContent = label;
  }
}

// ---------------------------------------------------------------------------
// Event Binding
// ---------------------------------------------------------------------------

function bindEvents() {
  document.getElementById("startSessionBtn")?.addEventListener("click", startLiveSession);
  document.getElementById("stageStartStopBtn")?.addEventListener("click", startLiveSession);
  document.getElementById("toggleMicBtn")?.addEventListener("click", toggleMicrophone);
  document.getElementById("toggleCamBtn")?.addEventListener("click", toggleWebcam);
  document.getElementById("newSessionBtn")?.addEventListener("click", startNewSession);
  document.getElementById("refreshStateBtn")?.addEventListener("click", refreshClientState);

  for (const id of ["toggleFullscreenBtn", "stageFullscreenTopBtn", "studioFullscreenHeaderBtn"]) {
    document.getElementById(id)?.addEventListener("click", toggleFullscreen);
  }
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      const stage = document.getElementById("avatarStageViewport");
      if (stage?.classList.contains("is-fullscreen")) toggleFullscreen();
    }
  });

  document.getElementById("toggleMobileConfigBtn")?.addEventListener("click", () => {
    document.getElementById("vertexConfigBar")?.classList.toggle("mobile-open");
  });

  document.getElementById("logoutBtn")?.addEventListener("click", async () => {
    try {
      if (State.connected) stopLiveSession();
      await fetch("/api/auth/logout", { method: "POST", credentials: "same-origin" });
    } catch (_) {}
    window.location.replace("/login");
  });

  document.getElementById("clientProfileSelect")?.addEventListener("change", async (e) => {
    let chosen = e.target.value;
    if (chosen === "__custom__") {
      const entered = window.prompt(
        "Enter a short synthetic client handle (letters, numbers, hyphens; no real PII):",
        "client-jordan"
      );
      const cleaned = (entered || "").trim().toLowerCase();
      if (!/^[a-z0-9][a-z0-9_-]{1,47}$/.test(cleaned)) {
        e.target.value = State.clientId;
        return;
      }
      chosen = cleaned;
    }
    if (State.connected) stopLiveSession();
    State.clientId = chosen;
    localStorage.setItem(ACTIVE_CLIENT_KEY, chosen);
    setSessionId(null);
    populateClientProfiles(State.config?.demo_profiles || []);
    await refreshClientState();
    appendBubble("tool", `Switched active client profile to '${chosen}'.`);
  });

  document.querySelectorAll(".preset-thumb-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const mode = btn.dataset.avatarMode;
      if (mode === "upload") {
        document.getElementById("customAvatarFileInput")?.click();
        return;
      }
      State.avatarMode = mode;
      const preview = document.getElementById("avatarReferencePreview");
      if (preview) preview.src = "/frontend/assets/julian_stylist.png";
      syncAvatarPresetButtons();
      updateAvatarBadge();
    });
  });

  document.getElementById("builtinAvatarSelect")?.addEventListener("change", (e) => {
    State.builtinAvatar = e.target.value;
    updateAvatarBadge();
  });

  document.getElementById("customAvatarFileInput")?.addEventListener("change", (e) => {
    const file = e.target.files?.[0];
    if (file) uploadCustomAvatar(file);
  });

  document.getElementById("directUploadVoiceBtn")?.addEventListener("click", () => {
    document.getElementById("directVoiceFileInput")?.click();
  });
  document.getElementById("directVoiceFileInput")?.addEventListener("change", (e) => {
    const file = e.target.files?.[0];
    if (file) uploadCustomVoice(file);
  });

  document.getElementById("openVoiceModalBtn")?.addEventListener("click", () => {
    document.getElementById("voiceModal")?.classList.add("open");
  });
  document.getElementById("closeVoiceModalBtn")?.addEventListener("click", () => {
    document.getElementById("voiceModal")?.classList.remove("open");
  });
  document.getElementById("startVoiceRecordBtn")?.addEventListener("click", toggleVoiceRecording);

  document.querySelectorAll(".category-pill").forEach((pill) => {
    pill.addEventListener("click", () => {
      State.activeCategory = pill.dataset.category;
      syncCategoryPills();
      renderCatalog();
    });
  });

  document.querySelectorAll(".prompt-chip").forEach((chip) => {
    chip.addEventListener("click", () => sendUserMessage(chip.dataset.prompt));
  });

  const chatInput = document.getElementById("chatTextInput");
  const handleSend = () => {
    const val = chatInput?.value || "";
    if (!val.trim()) return;
    chatInput.value = "";
    sendUserMessage(val);
  };
  document.getElementById("sendChatBtn")?.addEventListener("click", handleSend);
  chatInput?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") handleSend();
  });

  document.getElementById("addFullCuratedLookBtn")?.addEventListener("click", async () => {
    for (const item of State.curatedLook?.items || []) {
      const sizes = getInStockSizes(item);
      const size = sizes.includes("M") ? "M" : sizes[0];
      if (size) await addToBagDirect(item.id, size);
    }
  });

  document.getElementById("requestCheckoutBtn")?.addEventListener("click", () => {
    sendUserMessage("Please submit my checkout order with standard courier delivery.");
  });

  document.querySelectorAll(".drawer-tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const tab = btn.dataset.tab;
      document.querySelectorAll(".drawer-tab-btn").forEach((b) => {
        b.classList.toggle("active", b === btn);
      });
      document.getElementById("tabDialoguePanel").style.display =
        tab === "dialogue" ? "block" : "none";
      document.getElementById("tabMemoryPanel").style.display =
        tab === "memory" ? "block" : "none";
      if (tab === "memory") refreshClientState();
    });
  });

  document.getElementById("hitlApproveBtn")?.addEventListener("click", () => {
    submitApprovalDecision(true);
  });
  document.getElementById("hitlRejectBtn")?.addEventListener("click", () => {
    submitApprovalDecision(false);
  });

  document.getElementById("closeProductSpotlightBtn")?.addEventListener("click", () => {
    document.getElementById("productSpotlightModal")?.classList.remove("open");
  });

  document.getElementById("openInspectorBtn")?.addEventListener("click", () => {
    const payload = {
      session_id: State.sessionId,
      client_id: State.clientId,
      latest_trace_id: State.latestTraceId || null,
      live_api_endpoint_template: State.config?.live_api_endpoint_template,
      model_routing: State.config?.model_routing,
      backends: State.config?.backends,
      hitl_policy: State.config?.hitl_policy,
    };
    document.getElementById("inspectorJson").textContent = JSON.stringify(payload, null, 2);
    document.getElementById("inspectorModal")?.classList.add("open");
  });
  document.getElementById("closeInspectorBtn")?.addEventListener("click", () => {
    document.getElementById("inspectorModal")?.classList.remove("open");
  });
}
