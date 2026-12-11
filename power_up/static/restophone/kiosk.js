(function () {
  "use strict";

  const cfgEl = document.getElementById("restophone-config");
  if (!cfgEl) return;
  const CFG = JSON.parse(cfgEl.textContent);

  const tableGrid = document.getElementById("tableGrid");
  const wsPill = document.getElementById("wsPill");
  const handsetPill = document.getElementById("handsetPill");
  const dndBtn = document.getElementById("dndBtn");
  const safetyBtn = document.getElementById("safetyBtn");
  const venueBanner = document.getElementById("venueBanner");
  const pausedBanner = document.getElementById("pausedBanner");
  const toastEl = document.getElementById("toast");

  const ringOverlay = document.getElementById("ringOverlay");
  const ringTitle = document.getElementById("ringTitle");
  const ringSub = document.getElementById("ringSub");
  const answerBtn = document.getElementById("answerBtn");
  const declineBtn = document.getElementById("declineBtn");

  const activeOverlay = document.getElementById("activeOverlay");
  const activeTitle = document.getElementById("activeTitle");
  const activeSub = document.getElementById("activeSub");
  const callTimerEl = document.getElementById("callTimer");
  const hangupBtn = document.getElementById("hangupBtn");

  const icebreakerOverlay = document.getElementById("icebreakerOverlay");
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

  let pc = null;
  let localStream = null;
  let pendingCandidates = [];
  let timerHandle = null;
  let callStartedAt = 0;
  let toastHandle = null;
  let browserRingCtx = null;

  function hasNativeBridge() {
    return typeof window.RestophoneDevice !== "undefined";
  }

  function showToast(msg, ms) {
    toastEl.textContent = msg;
    toastEl.classList.add("show");
    clearTimeout(toastHandle);
    toastHandle = setTimeout(() => toastEl.classList.remove("show"), ms || 4000);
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
    ringTitle.textContent = isIncoming
      ? `📞 ${fromLabel} is calling!`
      : `📞 Calling ${fromLabel}...`;
    ringSub.textContent = isIncoming
      ? (hasNativeBridge() ? "Press the red handset button or tap Answer" : "Tap Answer to connect")
      : "Waiting for them to pick up...";
    answerBtn.classList.toggle("hidden", !isIncoming);
    declineBtn.textContent = isIncoming ? "❌ Decline" : "Cancel Call";
    ringOverlay.classList.add("active");
    ringOverlay.classList.toggle("ringing", isIncoming);

    if (isIncoming) {
      if (hasNativeBridge()) {
        try {
          window.RestophoneDevice.setScreenBrightness(100);
          window.RestophoneDevice.startRing();
        } catch (_) {}
      } else {
        startBrowserFallbackBeep();
      }
    }
  }

  function stopRingUi() {
    ringOverlay.classList.remove("active", "ringing");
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
    activeOverlay.classList.remove("active");
    if (hasNativeBridge()) {
      try {
        window.RestophoneDevice.setCallActive(false);
        window.RestophoneDevice.setScreenBrightness(55);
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
        activeSub.textContent = "Live audio connected — speak into the handset";
        startTimer();
      } else if (pc.connectionState === "failed") {
        showToast("Audio connection failed — ending call");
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
      if (!localStream) {
        localStream = await navigator.mediaDevices.getUserMedia({
          audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
        });
      }
      sendWs({ action: "call", target_table_id: targetId });
    } catch (e) {
      showToast("Microphone permission required to place calls");
    }
  }

  async function answerCall() {
    if (phase !== "incoming" || !activeCallId) return;
    stopRingUi();
    phase = "active";
    activeTitle.textContent = `Connected — ${peerLabel}`;
    activeSub.textContent = "Connecting audio...";
    activeOverlay.classList.add("active");
    try {
      await ensurePeerConnection();
      sendWs({ action: "answer", call_id: activeCallId });
    } catch (e) {
      showToast("Microphone error: " + e.message);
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
    icebreakerTargetLabel.textContent = `Send an icebreaker to ${targetLabel}`;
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
        icebreakerOverlay.classList.remove("active");
      });
      icebreakerChoices.appendChild(btn);
    });
    icebreakerOverlay.classList.add("active");
  }

  function statusBadge(status) {
    const map = {
      available: { cls: "ok", label: "Available" },
      ringing: { cls: "warn", label: "Ringing" },
      in_call: { cls: "warn", label: "On a call" },
      dnd: { cls: "warn", label: "Do Not Disturb" },
      blocked: { cls: "bad", label: "Unavailable" },
      offline: { cls: "bad", label: "Offline" },
    };
    return map[status] || { cls: "bad", label: status };
  }

  function renderSnapshot() {
    const venue = snapshot.venue || {};
    const tables = snapshot.tables || [];

    pausedBanner.classList.toggle("hidden", venue.is_live !== false);
    if (venue.broadcast_message) {
      venueBanner.textContent = "📢 " + venue.broadcast_message;
      venueBanner.classList.remove("hidden");
    } else {
      venueBanner.classList.add("hidden");
    }

    const me = tables.find((t) => t.id === CFG.tableId);
    if (me) {
      dndBtn.textContent = me.dnd_enabled ? "🔕 DND: ON" : "🔔 DND: OFF";
      dndBtn.className = me.dnd_enabled ? "amber sm" : "secondary sm";
    }

    tableGrid.innerHTML = "";
    tables.forEach((t) => {
      const isSelf = t.id === CFG.tableId;
      const card = document.createElement("div");
      card.className = "table-card" + (isSelf ? " is-self" : "");

      const title = document.createElement("div");
      title.className = "table-name";
      title.textContent = isSelf ? `${t.label} (You)` : t.label;

      const badgeInfo = statusBadge(t.status);
      const badge = document.createElement("span");
      badge.className = `pill ${badgeInfo.cls}`;
      badge.textContent = badgeInfo.label;

      card.appendChild(title);
      card.appendChild(badge);

      if (!isSelf) {
        const actions = document.createElement("div");
        actions.className = "btn-row";

        const callBtn = document.createElement("button");
        callBtn.type = "button";
        callBtn.className = "sm green";
        callBtn.textContent = "📞 Call";
        callBtn.disabled = venue.is_live === false || t.status !== "available" || phase !== "idle";
        callBtn.addEventListener("click", () => callTable(t.id));

        const iceBtn = document.createElement("button");
        iceBtn.type = "button";
        iceBtn.className = "sm secondary";
        iceBtn.textContent = "💬 Flirt";
        iceBtn.disabled = venue.is_live === false || t.status === "offline" || t.status === "dnd" || t.status === "blocked";
        iceBtn.addEventListener("click", () => openIcebreakerPicker(t.id, t.label));

        actions.appendChild(callBtn);
        actions.appendChild(iceBtn);
        card.appendChild(actions);
      }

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
      showToast(msg.message || "Call failed");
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
      activeTitle.textContent = `Connected — ${peerLabel}`;
      activeSub.textContent = "Negotiating audio...";
      activeOverlay.classList.add("active");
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
        showToast("WebRTC offer failed");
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
      cleanupCall();
      if (msg.reason === "terminated_by_host") {
        showToast("Call ended by host");
      } else if (msg.reason === "declined") {
        showToast("Call declined");
      } else {
        showToast("Call ended");
      }
      renderSnapshot();
      return;
    }
    if (msg.type === "icebreaker_received") {
      showToast(`💬 ${msg.from_table_label}: "${msg.prompt}"`, 6500);
      return;
    }
    if (msg.type === "icebreaker_sent") {
      showToast(`Sent icebreaker to ${msg.to_table_label}`);
      return;
    }
    if (msg.type === "alert_confirmed") {
      showToast("Host notified — someone will come check in");
      return;
    }
    if (msg.type === "host_ring_test") {
      if (phase === "idle") {
        showToast("🔔 Host triggered a ring check!");
        if (hasNativeBridge()) {
          window.RestophoneDevice.startRing();
          setTimeout(() => {
            if (phase === "idle") window.RestophoneDevice.stopRing();
          }, 2800);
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
      } catch (_) {}
    } else {
      updateHandsetBadge(true, "Browser Mic");
    }
    sendWs(payload);
  }

  function updateHandsetBadge(connected, name) {
    if (connected) {
      handsetPill.className = "pill ok";
      handsetPill.textContent = "☎ " + (name || "Handset Ready");
    } else {
      handsetPill.className = "pill bad";
      handsetPill.textContent = "☎ Handset Unplugged";
    }
  }

  function connectWs() {
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const url = `${proto}//${window.location.host}${CFG.wsPath}`;
    ws = new WebSocket(url);

    ws.onopen = () => {
      wsPill.className = "pill ok";
      wsPill.textContent = "● Online";
      sendHeartbeat();
    };

    ws.onmessage = (ev) => {
      try {
        handleWsMessage(JSON.parse(ev.data));
      } catch (_) {}
    };

    ws.onclose = () => {
      wsPill.className = "pill bad";
      wsPill.textContent = "○ Reconnecting...";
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

  dndBtn.addEventListener("click", () => sendWs({ action: "toggle_dnd" }));
  safetyBtn.addEventListener("click", () =>
    sendWs({ action: "safety_alert", note: "Guest requested host assistance" })
  );
  answerBtn.addEventListener("click", answerCall);
  declineBtn.addEventListener("click", hangupCall);
  hangupBtn.addEventListener("click", hangupCall);
  icebreakerCloseBtn.addEventListener("click", () => icebreakerOverlay.classList.remove("active"));

  renderSnapshot();
  connectWs();
  setInterval(sendHeartbeat, 30000);
})();
