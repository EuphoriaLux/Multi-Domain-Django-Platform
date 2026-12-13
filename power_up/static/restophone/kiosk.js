(function () {
  "use strict";

  const cfgEl = document.getElementById("restophone-config");
  if (!cfgEl) return;
  const CFG = JSON.parse(cfgEl.textContent);
  const STRINGS = CFG.strings || {};

  // Tablet copy comes from the venue (language + theme); fall back to the key.
  function T(key, vars) {
    let text = key in STRINGS ? STRINGS[key] : key;
    if (vars) {
      Object.keys(vars).forEach((name) => {
        text = text.split(`{${name}}`).join(String(vars[name]));
      });
    }
    return text;
  }

  const tableGrid = document.getElementById("tableGrid");
  const roomSummary = document.getElementById("roomSummary");
  const wsPill = document.getElementById("wsPill");
  const handsetPill = document.getElementById("handsetPill");
  const batteryPill = document.getElementById("batteryPill");
  const dndBtn = document.getElementById("dndBtn");
  const safetyBtn = document.getElementById("safetyBtn");
  const venueBanner = document.getElementById("venueBanner");
  const pausedBanner = document.getElementById("pausedBanner");
  const toastEl = document.getElementById("toast");

  const ringDialog = document.getElementById("ringDialog");
  const ringEyebrow = document.getElementById("ringEyebrow");
  const ringTitle = document.getElementById("ringTitle");
  const ringSub = document.getElementById("ringSub");
  const answerBtn = document.getElementById("answerBtn");
  const declineBtn = document.getElementById("declineBtn");

  const activeDialog = document.getElementById("activeDialog");
  const activeTitle = document.getElementById("activeTitle");
  const activeSub = document.getElementById("activeSub");
  const callTimerEl = document.getElementById("callTimer");
  const muteBtn = document.getElementById("muteBtn");
  const hangupBtn = document.getElementById("hangupBtn");

  const icebreakerDialog = document.getElementById("icebreakerDialog");
  const icebreakerTargetLabel = document.getElementById("icebreakerTargetLabel");
  const icebreakerChoices = document.getElementById("icebreakerChoices");
  const icebreakerCloseBtn = document.getElementById("icebreakerCloseBtn");

  const remoteAudio = document.getElementById("remoteAudio");

  let ws = null;
  let snapshot = CFG.initialSnapshot || { venue: {}, tables: [] };
  let phase = "idle"; // idle | outgoing | incoming | active
  let activeCallId = null;
  let callRole = null; // caller | callee | null
  let peerLabel = "";
  let icebreakerTargetId = null;

  const RING_TIMEOUT_MS = 35000;
  const IDLE_DIM_MS = 90000;

  let pc = null;
  let localStream = null;
  let pendingCandidates = [];
  let timerHandle = null;
  let ringTimeoutHandle = null;
  let idleDimHandle = null;
  let callStartedAt = 0;
  let toastHandle = null;
  let browserRingCtx = null;
  let isMuted = false;
  let pendingReload = false;
  let safetyConfirmHandle = null;
  let safetyCooldownHandle = null;
  let safetyConfirmArmed = false;

  function hasNativeBridge() {
    return typeof window.RestophoneDevice !== "undefined";
  }

  function applyNativeBrightness(percent) {
    if (!hasNativeBridge()) return;
    try {
      window.RestophoneDevice.setScreenBrightness(percent);
    } catch (_) {}
  }

  function scheduleIdleDim() {
    if (idleDimHandle) {
      clearTimeout(idleDimHandle);
      idleDimHandle = null;
    }
    if (!hasNativeBridge() || phase !== "idle") return;
    idleDimHandle = setTimeout(() => {
      if (phase === "idle") {
        applyNativeBrightness(55);
      }
    }, IDLE_DIM_MS);
  }

  function wakeScreen() {
    applyNativeBrightness(100);
    scheduleIdleDim();
  }

  function clearRingTimeout() {
    if (ringTimeoutHandle) {
      clearTimeout(ringTimeoutHandle);
      ringTimeoutHandle = null;
    }
  }

  function syncMuteUi() {
    if (!muteBtn) return;
    muteBtn.textContent = isMuted ? T("unmute_mic") : T("mute_mic");
    muteBtn.className = isMuted ? "amber" : "secondary";
    muteBtn.setAttribute("aria-pressed", isMuted ? "true" : "false");
  }

  function toggleMute() {
    isMuted = !isMuted;
    if (localStream) {
      localStream.getAudioTracks().forEach((track) => {
        track.enabled = !isMuted;
      });
    }
    syncMuteUi();
  }

  function openModal(dialog) {
    if (dialog && !dialog.open) {
      dialog.showModal();
    }
  }

  function closeModal(dialog) {
    if (dialog && dialog.open) {
      dialog.close();
    }
  }

  // Fallback light-dismiss for browsers lacking dialog[closedby="any"]
  if (!("closedBy" in HTMLDialogElement.prototype)) {
    const outside = (e, dialog) => {
      const r = dialog.getBoundingClientRect();
      return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
    };
    document.querySelectorAll('dialog[closedby="any"]').forEach((dialog) => {
      let pressedOutside = false;
      dialog.addEventListener("pointerdown", (e) => {
        pressedOutside = outside(e, dialog);
      });
      dialog.addEventListener("pointerup", (e) => {
        if (pressedOutside && outside(e, dialog)) dialog.close();
      });
    });
  }

  // Prevent stray Esc/Back from dismissing live call modals without choosing an action
  [ringDialog, activeDialog].forEach((dialog) => {
    if (dialog) {
      dialog.addEventListener("cancel", (ev) => ev.preventDefault());
    }
  });

  function showToast(msg, ms, actionLabel, onAction) {
    toastEl.innerHTML = "";
    const span = document.createElement("span");
    span.textContent = msg;
    toastEl.appendChild(span);

    if (actionLabel && typeof onAction === "function") {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "sm green";
      btn.textContent = actionLabel;
      btn.addEventListener("click", () => {
        toastEl.classList.remove("show");
        onAction();
      });
      toastEl.appendChild(btn);
    }

    toastEl.classList.add("show");
    clearTimeout(toastHandle);
    toastHandle = setTimeout(() => toastEl.classList.remove("show"), ms || 4500);
  }

  function sendWs(payload) {
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify(payload));
    }
  }

  function startBrowserFallbackBeep() {
    if (hasNativeBridge()) return;
    stopBrowserFallbackBeep();
    try {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      const ctx = new Ctx();
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.frequency.value = 880;
      gain.gain.value = 0.06;
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start();
      browserRingCtx = { ctx, osc };
    } catch (_) {}
  }

  function stopBrowserFallbackBeep() {
    if (!browserRingCtx) return;
    try { browserRingCtx.osc.stop(); } catch (_) {}
    try { browserRingCtx.ctx.close(); } catch (_) {}
    browserRingCtx = null;
  }

  function startRingUi(fromLabel, isIncoming) {
    clearRingTimeout();
    ringEyebrow.textContent = isIncoming ? T("incoming_call") : T("ringing");
    ringTitle.textContent = fromLabel;
    ringSub.textContent = isIncoming
      ? (hasNativeBridge()
        ? T("ring_sub_handset")
        : T("ring_sub_browser"))
      : T("waiting_for", { label: fromLabel });
    answerBtn.classList.toggle("hidden", !isIncoming);
    declineBtn.textContent = isIncoming ? T("not_now") : T("cancel_call");
    openModal(ringDialog);

    if (isIncoming) {
      if (hasNativeBridge()) {
        wakeScreen();
        try {
          window.RestophoneDevice.startRing();
        } catch (_) {}
      } else {
        startBrowserFallbackBeep();
      }
    } else {
      ringTimeoutHandle = setTimeout(() => {
        if (phase === "outgoing") {
          const targetLabel = peerLabel;
          hangupCall();
          showToast(T("no_answer", { label: targetLabel }));
        }
      }, RING_TIMEOUT_MS);
    }
  }

  function stopRingUi() {
    clearRingTimeout();
    closeModal(ringDialog);
    stopBrowserFallbackBeep();
    if (hasNativeBridge()) {
      try { window.RestophoneDevice.stopRing(); } catch (_) {}
    }
  }

  function startTimer() {
    stopTimer();
    callStartedAt = Date.now();
    callTimerEl.textContent = "00:00";
    timerHandle = setInterval(() => {
      const s = Math.floor((Date.now() - callStartedAt) / 1000);
      const mm = String(Math.floor(s / 60)).padStart(2, "0");
      const ss = String(s % 60).padStart(2, "0");
      callTimerEl.textContent = `${mm}:${ss}`;
    }, 500);
  }

  function stopTimer() {
    if (timerHandle) {
      clearInterval(timerHandle);
      timerHandle = null;
    }
  }

  function cleanupCall() {
    stopRingUi();
    stopTimer();
    closeModal(activeDialog);
    if (hasNativeBridge()) {
      try {
        window.RestophoneDevice.setCallActive(false);
      } catch (_) {}
    }
    if (pc) {
      try {
        pc.onicecandidate = null;
        pc.ontrack = null;
        pc.close();
      } catch (_) {}
      pc = null;
    }
    if (localStream) {
      localStream.getTracks().forEach((t) => t.stop());
      localStream = null;
    }
    remoteAudio.srcObject = null;
    pendingCandidates = [];
    phase = "idle";
    activeCallId = null;
    callRole = null;
    peerLabel = "";
    isMuted = false;
    syncMuteUi();
    scheduleIdleDim();
    if (pendingReload) {
      pendingReload = false;
      setTimeout(() => window.location.reload(), 300);
    }
  }

  async function fetchIceConfig() {
    try {
      const resp = await fetch(CFG.iceServersUrl, { cache: "no-store" });
      if (resp.ok) return await resp.json();
    } catch (_) {}
    return { iceServers: [], iceTransportPolicy: "all" };
  }

  async function ensurePeerConnection() {
    if (pc) return pc;
    if (hasNativeBridge()) {
      try {
        window.RestophoneDevice.stopRing();
        window.RestophoneDevice.setCallActive(true);
      } catch (_) {}
    }
    if (!localStream) {
      localStream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      });
    }
    localStream.getAudioTracks().forEach((track) => {
      track.enabled = !isMuted;
    });
    const iceConfig = await fetchIceConfig();
    pc = new RTCPeerConnection(iceConfig);
    localStream.getTracks().forEach((track) => pc.addTrack(track, localStream));

    pc.onicecandidate = (ev) => {
      if (ev.candidate && activeCallId) {
        sendWs({
          action: "signal",
          call_id: activeCallId,
          signal_type: "ice",
          payload: ev.candidate,
        });
      }
    };

    pc.ontrack = (ev) => {
      if (ev.streams && ev.streams[0]) {
        remoteAudio.srcObject = ev.streams[0];
        remoteAudio.play().catch(() => {});
      }
    };

    pc.onconnectionstatechange = () => {
      if (!pc) return;
      if (pc.connectionState === "connected") {
        activeSub.textContent = T("audio_live");
        startTimer();
      } else if (pc.connectionState === "failed") {
        showToast(T("audio_failed"));
        hangupCall();
      }
    };
    return pc;
  }

  async function flushIce() {
    if (!pc || !pc.remoteDescription) return;
    while (pendingCandidates.length > 0) {
      const cand = pendingCandidates.shift();
      try {
        await pc.addIceCandidate(cand);
      } catch (_) {}
    }
  }

  async function callTable(targetId) {
    if (phase !== "idle") return;
    try {
      if (!hasNativeBridge() && !localStream) {
        localStream = await navigator.mediaDevices.getUserMedia({
          audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
        });
      }
      sendWs({ action: "call", target_table_id: targetId });
    } catch (e) {
      showToast(T("mic_required"));
    }
  }

  async function answerCall() {
    if (phase !== "incoming" || !activeCallId) return;
    stopRingUi();
    wakeScreen();
    phase = "active";
    activeTitle.textContent = peerLabel;
    activeSub.textContent = T("connecting_audio");
    openModal(activeDialog);
    try {
      await ensurePeerConnection();
      sendWs({ action: "answer", call_id: activeCallId });
    } catch (e) {
      showToast(T("mic_error", { message: e.message }));
      hangupCall();
    }
  }

  function hangupCall() {
    const cid = activeCallId;
    const wasIncoming = phase === "incoming";
    cleanupCall();
    if (cid) {
      sendWs({ action: wasIncoming ? "decline" : "hangup", call_id: cid });
    }
  }

  function openIcebreakerPicker(targetId, targetLabel) {
    icebreakerTargetId = targetId;
    icebreakerTargetLabel.textContent = T("spark_to", { label: targetLabel });
    icebreakerChoices.innerHTML = "";
    (CFG.icebreakers || []).forEach((prompt, idx) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.textContent = prompt;
      btn.addEventListener("click", () => {
        sendWs({
          action: "icebreaker",
          target_table_id: icebreakerTargetId,
          prompt_index: idx,
        });
        closeModal(icebreakerDialog);
      });
      icebreakerChoices.appendChild(btn);
    });
    openModal(icebreakerDialog);
  }

  function createIconSvg(kind) {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "2.2");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("class", "btn-icon");
    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    if (kind === "phone") {
      path.setAttribute(
        "d",
        "M22 16.92v3a2 2 0 0 1-2.18 2 19.79 19.79 0 0 1-8.63-3.07 19.5 19.5 0 0 1-6-6 19.79 19.79 0 0 1-3.07-8.67A2 2 0 0 1 4.11 2h3a2 2 0 0 1 2 1.72 12.84 12.84 0 0 0 .7 2.81 2 2 0 0 1-.45 2.11L8.09 9.91a16 16 0 0 0 6 6l1.27-1.27a2 2 0 0 1 2.11-.45 12.84 12.84 0 0 0 2.81.7A2 2 0 0 1 22 16.92z"
      );
    } else {
      path.setAttribute(
        "d",
        "M21 11.5a8.38 8.38 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.38 8.38 0 0 1-3.8-.9L3 21l1.9-5.7a8.38 8.38 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.38 8.38 0 0 1 3.8-.9h.5a8.48 8.48 0 0 1 8 8v.5z"
      );
    }
    svg.appendChild(path);
    return svg;
  }

  function statusBadge(status) {
    const map = {
      available: { cls: "ok", label: T("status_available") },
      ringing: { cls: "warn", label: T("status_ringing") },
      in_call: { cls: "warn", label: T("status_in_call") },
      dnd: { cls: "warn", label: T("status_dnd") },
      blocked: { cls: "bad", label: T("status_blocked") },
      offline: { cls: "is-offline", label: T("status_offline") },
    };
    return map[status] || { cls: "bad", label: status };
  }

  function statusRank(status) {
    const order = {
      available: 0,
      ringing: 1,
      in_call: 2,
      dnd: 3,
      offline: 4,
      blocked: 5,
    };
    return status in order ? order[status] : 6;
  }

  function renderSnapshot() {
    const venue = snapshot.venue || {};
    const allTables = snapshot.tables || [];
    const otherTables = allTables
      .filter((t) => t.id !== CFG.tableId)
      .slice()
      .sort((a, b) => statusRank(a.status) - statusRank(b.status) || (a.number - b.number));

    const availableCount = otherTables.filter((t) => t.status === "available").length;
    if (venue.is_live === false) {
      roomSummary.textContent = T("room_paused");
    } else if (availableCount === 1) {
      roomSummary.textContent = T("room_one", { total: otherTables.length });
    } else {
      roomSummary.textContent = T("room_many", {
        count: availableCount,
        total: otherTables.length,
      });
    }

    pausedBanner.classList.toggle("hidden", venue.is_live !== false);
    if (venue.broadcast_message) {
      venueBanner.textContent = "📢 " + venue.broadcast_message;
      venueBanner.classList.remove("hidden");
    } else {
      venueBanner.classList.add("hidden");
    }

    const me = allTables.find((t) => t.id === CFG.tableId);
    if (me) {
      dndBtn.textContent = me.dnd_enabled ? T("quiet_on") : T("quiet_off");
      dndBtn.className = me.dnd_enabled ? "amber sm" : "secondary sm";
    }

    tableGrid.innerHTML = "";
    otherTables.forEach((t) => {
      const card = document.createElement("article");
      const isAvail = t.status === "available";
      const isMuted = t.status === "offline" || t.status === "blocked" || t.status === "dnd";
      card.className = "table-card" + (isAvail ? " is-available" : "") + (isMuted ? " is-muted-card" : "");

      const head = document.createElement("div");
      head.className = "table-card-head";

      const medallion = document.createElement("div");
      medallion.className = "table-medallion";
      medallion.setAttribute("aria-hidden", "true");
      medallion.textContent = String(t.number).padStart(2, "0");

      const titleWrap = document.createElement("div");
      titleWrap.className = "table-card-title-wrap";

      const title = document.createElement("div");
      title.className = "table-name";
      title.textContent = t.label;

      const badgeInfo = statusBadge(t.status);
      const badge = document.createElement("span");
      badge.className = `pill ${badgeInfo.cls}`;
      badge.textContent = badgeInfo.label;

      titleWrap.appendChild(title);
      titleWrap.appendChild(badge);
      head.appendChild(medallion);
      head.appendChild(titleWrap);
      card.appendChild(head);

      const actions = document.createElement("div");
      actions.className = "table-card-actions";

      const callBtn = document.createElement("button");
      callBtn.type = "button";
      callBtn.appendChild(createIconSvg("phone"));
      callBtn.appendChild(document.createTextNode(T("ring_table")));
      callBtn.disabled = venue.is_live === false || !isAvail || phase !== "idle";
      callBtn.addEventListener("click", () => callTable(t.id));

      const iceBtn = document.createElement("button");
      iceBtn.type = "button";
      iceBtn.className = "secondary";
      iceBtn.appendChild(createIconSvg("chat"));
      iceBtn.appendChild(document.createTextNode(T("flirt")));
      iceBtn.disabled = venue.is_live === false || isMuted;
      iceBtn.addEventListener("click", () => openIcebreakerPicker(t.id, t.label));

      actions.appendChild(callBtn);
      actions.appendChild(iceBtn);
      card.appendChild(actions);

      tableGrid.appendChild(card);
    });
  }

  async function handleWsMessage(msg) {
    if (msg.type === "venue_snapshot") {
      snapshot = msg.data;
      renderSnapshot();
      return;
    }
    if (msg.type === "call_error") {
      showToast(msg.message || T("call_failed"));
      if (phase === "outgoing") cleanupCall();
      return;
    }
    if (msg.type === "outgoing_ringing") {
      phase = "outgoing";
      activeCallId = msg.call_id;
      callRole = "caller";
      peerLabel = msg.to_table_label;
      startRingUi(peerLabel, false);
      renderSnapshot();
      return;
    }
    if (msg.type === "incoming_call") {
      phase = "incoming";
      activeCallId = msg.call_id;
      callRole = "callee";
      peerLabel = msg.from_table_label;
      startRingUi(peerLabel, true);
      renderSnapshot();
      return;
    }
    if (msg.type === "call_answered" && msg.call_id === activeCallId && callRole === "caller") {
      stopRingUi();
      phase = "active";
      activeTitle.textContent = peerLabel;
      activeSub.textContent = T("negotiating_audio");
      openModal(activeDialog);
      try {
        const peer = await ensurePeerConnection();
        const offer = await peer.createOffer();
        await peer.setLocalDescription(offer);
        sendWs({
          action: "signal",
          call_id: activeCallId,
          signal_type: "offer",
          payload: offer,
        });
      } catch (e) {
        showToast(T("offer_failed"));
        hangupCall();
      }
      return;
    }
    if (msg.type === "webrtc_signal" && msg.call_id === activeCallId) {
      if (msg.signal_type === "offer" && callRole === "callee") {
        const peer = await ensurePeerConnection();
        await peer.setRemoteDescription(new RTCSessionDescription(msg.payload));
        await flushIce();
        const answer = await peer.createAnswer();
        await peer.setLocalDescription(answer);
        sendWs({
          action: "signal",
          call_id: activeCallId,
          signal_type: "answer",
          payload: answer,
        });
      } else if (msg.signal_type === "answer" && callRole === "caller") {
        if (pc) {
          await pc.setRemoteDescription(new RTCSessionDescription(msg.payload));
          await flushIce();
        }
      } else if (msg.signal_type === "ice") {
        const cand = new RTCIceCandidate(msg.payload);
        if (pc && pc.remoteDescription) {
          await pc.addIceCandidate(cand);
        } else {
          pendingCandidates.push(cand);
        }
      }
      return;
    }
    if (msg.type === "call_ended" && (!activeCallId || msg.call_id === activeCallId)) {
      const wasIncoming = phase === "incoming";
      const endedCallerId = msg.caller_id;
      const endedCallerLabel = msg.caller_label || peerLabel;
      cleanupCall();
      if (msg.reason === "terminated_by_host") {
        showToast(T("ended_by_host"));
      } else if (msg.reason === "declined") {
        showToast(T("call_declined"));
      } else if (msg.reason === "missed" && wasIncoming && endedCallerId) {
        showToast(
          T("missed_call", { label: endedCallerLabel }),
          8000,
          T("call_back", { label: endedCallerLabel }),
          () => callTable(endedCallerId)
        );
      } else if (msg.reason === "missed") {
        showToast(T("no_answer", { label: endedCallerLabel }));
      } else {
        showToast(T("call_ended"));
      }
      renderSnapshot();
      return;
    }
    if (msg.type === "host_reload") {
      if (phase === "idle") {
        window.location.reload();
      } else {
        pendingReload = true;
      }
      return;
    }
    if (msg.type === "icebreaker_received") {
      const canCallBack = phase === "idle" && msg.from_table_id;
      showToast(
        `💬 ${msg.from_table_label}: "${msg.prompt}"`,
        8000,
        canCallBack ? T("call_back", { label: msg.from_table_label }) : null,
        canCallBack ? () => callTable(msg.from_table_id) : null
      );
      return;
    }
    if (msg.type === "icebreaker_sent") {
      showToast(T("icebreaker_sent", { label: msg.to_table_label }));
      return;
    }
    if (msg.type === "alert_confirmed") {
      showToast(T("host_notified"));
      return;
    }
    if (msg.type === "host_ring_test") {
      if (phase === "idle") {
        showToast(T("ring_check"));
        if (hasNativeBridge()) {
          window.RestophoneDevice.startRing();
          setTimeout(() => {
            if (phase === "idle") window.RestophoneDevice.stopRing();
          }, 3000);
        } else {
          startBrowserFallbackBeep();
          setTimeout(stopBrowserFallbackBeep, 1500);
        }
      }
    }
  }

  function sendHeartbeat() {
    const payload = { action: "heartbeat" };
    if (hasNativeBridge()) {
      try {
        const st = JSON.parse(window.RestophoneDevice.getStatusJson());
        payload.battery_pct = st.batteryPct;
        payload.is_charging = st.isCharging;
        payload.handset_connected = st.handsetConnected;
        payload.handset_name = st.handsetName;
        updateHandsetBadge(st.handsetConnected, st.handsetName);
        updateBatteryBadge(st.batteryPct, st.isCharging);
      } catch (_) {}
    } else {
      updateHandsetBadge(true, "Browser Mic");
    }
    sendWs(payload);
  }

  function updateBatteryBadge(pct, isCharging) {
    if (!batteryPill) return;
    if (pct === null || pct === undefined || Number.isNaN(Number(pct)) || Number(pct) < 0) {
      batteryPill.classList.add("hidden");
      return;
    }
    const val = Math.max(0, Math.min(100, Math.round(Number(pct))));
    batteryPill.classList.remove("hidden");
    if (isCharging) {
      batteryPill.className = "pill is-calm";
      batteryPill.textContent = `⚡ ${val}%`;
    } else if (val <= 15) {
      batteryPill.className = "pill bad";
      batteryPill.textContent = `🔋 ${val}%`;
    } else if (val <= 25) {
      batteryPill.className = "pill warn";
      batteryPill.textContent = `🔋 ${val}%`;
    } else {
      batteryPill.className = "pill is-calm";
      batteryPill.textContent = `🔋 ${val}%`;
    }
  }

  function initBatteryBadge() {
    if (hasNativeBridge()) {
      try {
        const st = JSON.parse(window.RestophoneDevice.getStatusJson());
        updateBatteryBadge(st.batteryPct, st.isCharging);
      } catch (_) {}
      return;
    }
    if (typeof navigator.getBattery === "function") {
      navigator.getBattery().then((bat) => {
        const sync = () => updateBatteryBadge(Math.round(bat.level * 100), bat.charging);
        sync();
        bat.addEventListener("levelchange", sync);
        bat.addEventListener("chargingchange", sync);
      }).catch(() => {});
    }
  }

  function updateHandsetBadge(connected, name) {
    if (connected) {
      handsetPill.className = "pill is-calm";
      handsetPill.textContent = T("handset_ready");
    } else {
      handsetPill.className = "pill bad";
      handsetPill.textContent = T("plug_handset");
    }
  }

  function connectWs() {
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const url = `${proto}//${window.location.host}${CFG.wsPath}`;
    ws = new WebSocket(url);

    ws.onopen = () => {
      wsPill.className = "pill is-calm";
      wsPill.textContent = T("room_live");
      sendHeartbeat();
    };

    ws.onmessage = (ev) => {
      try {
        handleWsMessage(JSON.parse(ev.data));
      } catch (_) {}
    };

    ws.onclose = () => {
      wsPill.className = "pill bad";
      wsPill.textContent = T("reconnecting");
      setTimeout(connectWs, 2500);
    };
  }

  window.onRestophoneEvent = function (type, payload) {
    if (type === "handset_changed") {
      updateHandsetBadge(payload && payload.connected, payload && payload.name);
      sendHeartbeat();
    } else if (type === "handset_button") {
      const btn = payload && payload.button;
      if (btn === "MEDIA_PLAY_PAUSE" || btn === "HEADSETHOOK" || btn === "CALL") {
        if (phase === "incoming") answerCall();
        else if (phase === "outgoing" || phase === "active") hangupCall();
      } else if (btn === "ENDCALL" && phase !== "idle") {
        hangupCall();
      }
    }
  };

  function resetSafetyButton() {
    safetyConfirmArmed = false;
    if (safetyConfirmHandle) {
      clearTimeout(safetyConfirmHandle);
      safetyConfirmHandle = null;
    }
    safetyBtn.disabled = false;
    safetyBtn.className = "secondary sm";
    safetyBtn.textContent = T("host_help");
  }

  dndBtn.addEventListener("click", () => sendWs({ action: "toggle_dnd" }));
  safetyBtn.addEventListener("click", () => {
    if (safetyBtn.disabled) return;
    if (!safetyConfirmArmed) {
      safetyConfirmArmed = true;
      safetyBtn.className = "amber sm";
      safetyBtn.textContent = T("host_help_confirm");
      safetyConfirmHandle = setTimeout(resetSafetyButton, 5000);
      return;
    }
    if (safetyConfirmHandle) {
      clearTimeout(safetyConfirmHandle);
      safetyConfirmHandle = null;
    }
    safetyConfirmArmed = false;
    sendWs({ action: "safety_alert", note: T("safety_note") });
    safetyBtn.disabled = true;
    safetyBtn.className = "secondary sm";
    safetyBtn.textContent = T("host_help_sent");
    if (safetyCooldownHandle) clearTimeout(safetyCooldownHandle);
    safetyCooldownHandle = setTimeout(() => {
      safetyCooldownHandle = null;
      resetSafetyButton();
    }, 15000);
  });
  answerBtn.addEventListener("click", answerCall);
  declineBtn.addEventListener("click", hangupCall);
  if (muteBtn) muteBtn.addEventListener("click", toggleMute);
  hangupBtn.addEventListener("click", hangupCall);
  icebreakerCloseBtn.addEventListener("click", () => closeModal(icebreakerDialog));

  if (hasNativeBridge()) {
    applyNativeBrightness(55);
    document.addEventListener("pointerdown", () => wakeScreen(), { passive: true });
  }
  syncMuteUi();
  initBatteryBadge();
  renderSnapshot();
  connectWs();
  setInterval(sendHeartbeat, 30000);
})();
