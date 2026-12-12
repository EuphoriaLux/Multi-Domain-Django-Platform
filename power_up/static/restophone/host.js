(function () {
  "use strict";

  const cfgEl = document.getElementById("restophone-host-config");
  if (!cfgEl) return;
  const CFG = JSON.parse(cfgEl.textContent);

  const wsBadge = document.getElementById("hostWsPill");
  const liveToggleBtn = document.getElementById("liveToggleBtn");
  const broadcastInput = document.getElementById("broadcastInput");
  const broadcastSaveBtn = document.getElementById("broadcastSaveBtn");
  const broadcastClearBtn = document.getElementById("broadcastClearBtn");
  const activeCallsList = document.getElementById("activeCallsList");
  const alertsList = document.getElementById("alertsList");
  const hostTableGrid = document.getElementById("hostTableGrid");

  let ws = null;
  let snapshot = CFG.initialSnapshot || { venue: {}, tables: [], active_calls: [], alerts: [] };

  function sendWs(payload) {
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify(payload));
    }
  }

  function render() {
    const venue = snapshot.venue || {};
    const tables = snapshot.tables || [];
    const calls = snapshot.active_calls || [];
    const alerts = snapshot.alerts || [];

    liveToggleBtn.textContent = venue.is_live ? "⏸ Pause All Calls" : "▶ Resume Calls";
    liveToggleBtn.className = venue.is_live ? "amber" : "green";
    if (document.activeElement !== broadcastInput) {
      broadcastInput.value = venue.broadcast_message || "";
    }

    // Active calls
    activeCallsList.innerHTML = "";
    if (!calls.length) {
      const empty = document.createElement("div");
      empty.className = "muted";
      empty.textContent = "No active or ringing calls.";
      activeCallsList.appendChild(empty);
    } else {
      calls.forEach((c) => {
        const row = document.createElement("div");
        row.className = "topbar";
        row.style.marginBottom = "8px";
        const label = document.createElement("div");
        label.innerHTML = "";
        label.textContent = `${c.caller_label} → ${c.callee_label} (${c.status})`;
        const endBtn = document.createElement("button");
        endBtn.type = "button";
        endBtn.className = "sm danger";
        endBtn.textContent = "End Call";
        endBtn.addEventListener("click", () => sendWs({ action: "terminate_call", call_id: c.id }));
        row.appendChild(label);
        row.appendChild(endBtn);
        activeCallsList.appendChild(row);
      });
    }

    // Alerts
    alertsList.innerHTML = "";
    if (!alerts.length) {
      const empty = document.createElement("div");
      empty.className = "muted";
      empty.textContent = "No open safety or help alerts.";
      alertsList.appendChild(empty);
    } else {
      alerts.forEach((a) => {
        const row = document.createElement("div");
        row.className = "topbar";
        row.style.marginBottom = "8px";
        const info = document.createElement("div");
        info.textContent = `${a.from_table_label}: ${a.note || "Needs assistance"}`;
        const resBtn = document.createElement("button");
        resBtn.type = "button";
        resBtn.className = "sm green";
        resBtn.textContent = "Resolve";
        resBtn.addEventListener("click", () => sendWs({ action: "resolve_alert", alert_id: a.id }));
        row.appendChild(info);
        row.appendChild(resBtn);
        alertsList.appendChild(row);
      });
    }

    // Fleet table cards
    hostTableGrid.innerHTML = "";
    tables.forEach((t) => {
      const card = document.createElement("div");
      card.className = "table-card";

      const title = document.createElement("div");
      title.className = "table-name";
      title.textContent = t.label;

      const status = document.createElement("span");
      status.className = "pill " + (t.status === "available" ? "ok" : (t.status === "blocked" || t.status === "offline" ? "bad" : "warn"));
      status.textContent = t.status;

      const telemetry = document.createElement("div");
      telemetry.className = "table-meta";
      const bat = t.battery_pct !== null && t.battery_pct !== undefined
        ? `${t.battery_pct}%${t.is_charging ? " ⚡" : ""}`
        : "—";
      const hs = t.handset_connected === true
        ? `☎ ${t.handset_name || "Connected"}`
        : (t.handset_connected === false ? "🔴 Handset Unplugged" : "Handset: ?");
      telemetry.textContent = `Battery: ${bat} · ${hs}`;

      const btnRow = document.createElement("div");
      btnRow.className = "btn-row";

      const ringBtn = document.createElement("button");
      ringBtn.type = "button";
      ringBtn.className = "sm secondary";
      ringBtn.textContent = "🔔 Test Ring";
      ringBtn.addEventListener("click", () => sendWs({ action: "ring_test", table_id: t.id }));

      const blockBtn = document.createElement("button");
      blockBtn.type = "button";
      blockBtn.className = t.is_blocked ? "sm green" : "sm danger";
      blockBtn.textContent = t.is_blocked ? "Unblock" : "Block";
      blockBtn.addEventListener("click", () => sendWs({ action: "toggle_block", table_id: t.id }));

      const openLink = document.createElement("a");
      openLink.className = "btn sm secondary";
      // Build the kiosk link from a fixed same-origin prefix and the encoded
      // device token, never from a URL taken from page or socket data.
      openLink.href = "/restophone/t/" + encodeURIComponent(String(t.device_token || "")) + "/";
      openLink.target = "_blank";
      openLink.textContent = "Open Table";

      btnRow.appendChild(ringBtn);
      btnRow.appendChild(blockBtn);
      btnRow.appendChild(openLink);

      card.appendChild(title);
      card.appendChild(status);
      card.appendChild(telemetry);
      card.appendChild(btnRow);
      hostTableGrid.appendChild(card);
    });
  }

  function connect() {
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    ws = new WebSocket(`${proto}//${window.location.host}${CFG.wsPath}`);
    ws.onopen = () => {
      wsBadge.className = "pill ok";
      wsBadge.textContent = "● Host Live";
    };
    ws.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        if (msg.type === "host_snapshot") {
          snapshot = msg.data;
          render();
        } else if (msg.type === "safety_alert" && msg.alert) {
          render();
        }
      } catch (_) {}
    };
    ws.onclose = () => {
      wsBadge.className = "pill bad";
      wsBadge.textContent = "○ Reconnecting...";
      setTimeout(connect, 2500);
    };
  }

  liveToggleBtn.addEventListener("click", () => sendWs({ action: "toggle_live" }));
  broadcastSaveBtn.addEventListener("click", () =>
    sendWs({ action: "set_broadcast", message: broadcastInput.value })
  );
  broadcastClearBtn.addEventListener("click", () => {
    broadcastInput.value = "";
    sendWs({ action: "set_broadcast", message: "" });
  });

  render();
  connect();
})();
