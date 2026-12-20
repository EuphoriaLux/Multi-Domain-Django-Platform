/**
 * Crush Cache — coach dashboard.
 *
 * Renders the Leaflet map with stations + live team markers, and follows
 * hunt events over the native WebSocket API (positions, leaderboard,
 * status). Rotations also refresh via HTTP every four seconds.
 */
document.addEventListener("DOMContentLoaded", function () {
    var root = document.getElementById("cache-coach-root");
    if (!root) return;

    var huntId = root.dataset.huntId;
    var rotations = root.dataset.rotations === "true";
    var stateUrl = root.dataset.stateUrl;
    // Translated feed strings ({team}/{order}/{points} placeholders) —
    // literals are English fallbacks only.
    var msgs = {
        finished: root.dataset.msgFinished || "{team} finished the hunt! 🏁",
        completed: root.dataset.msgCompleted || "{team} completed station {order} ({points} pts)",
        station: root.dataset.msgStation || "station {order}",
    };
    function fillMsg(template, values) {
        return template.replace(/\{(\w+)\}/g, function (m, key) {
            return key in values ? values[key] : m;
        });
    }
    var mapData;
    try {
        mapData = JSON.parse(root.dataset.mapData || "{}");
    } catch (e) {
        mapData = { stations: [], teams: [] };
    }

    var teamMarkers = {};
    var map = null;

    // --- Map ---
    if (document.getElementById("coach-map") && window.L) {
        var points = (mapData.stations || [])
            .filter(function (s) { return s.lat !== null; })
            .map(function (s) { return [s.lat, s.lng]; });

        map = L.map("coach-map", {
            attributionControl: false,
        });
        L.control.attribution({ prefix: false }).addTo(map);
        L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
            maxZoom: 19,
            attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
        }).addTo(map);

        if (points.length) {
            map.fitBounds(points, { padding: [30, 30], maxZoom: 16 });
        } else {
            map.setView([49.6116, 6.1319], 13); // Luxembourg City fallback
        }

        (mapData.stations || []).forEach(function (s) {
            if (s.lat === null) return;
            L.marker([s.lat, s.lng]).bindPopup(s.order + ". " + s.name).addTo(map);
            if (s.radius) {
                L.circle([s.lat, s.lng], {
                    radius: s.radius, color: "#8b5cf6", weight: 1, fillOpacity: 0.05,
                }).addTo(map);
            }
        });

        (mapData.teams || []).forEach(function (t) {
            if (t.lat === null || t.lat === undefined) return;
            upsertTeamMarker(t.id, t.name, t.color, t.lat, t.lng);
        });
    }

    function upsertTeamMarker(id, name, color, lat, lng) {
        if (!map) return;
        if (teamMarkers[id]) {
            teamMarkers[id].setLatLng([lat, lng]);
        } else {
            teamMarkers[id] = L.circleMarker([lat, lng], {
                radius: 9, color: "#fff", weight: 2, fillColor: color, fillOpacity: 1,
            }).bindTooltip(name, { permanent: false }).addTo(map);
        }
    }

    // Keep the map preview without a live socket or player polling.
    if (root.dataset.readOnly === "true" || root.dataset.status === "finished") return;

    // --- Progress feed ---
    var feed = document.getElementById("progress-feed");
    function addFeedLine(text) {
        if (!feed) return;
        var line = document.createElement("div");
        line.textContent = new Date().toLocaleTimeString() + " — " + text;
        feed.prepend(line);
        while (feed.children.length > 12) feed.removeChild(feed.lastChild);
    }

    // --- WebSocket ---
    var ws = null;
    var wsRetry = 1000;
    var retryTimer, wakeTimer, pollTimer, deadlineTimer;
    var wsHealthy = false;

    function disconnect() {
        clearTimeout(retryTimer);
        wsHealthy = false;
        if (ws) {
            var old = ws;
            ws = null;
            old.close();
        }
    }

    function retry() {
        retryTimer = setTimeout(connect, wsRetry + Math.random() * 500);
        wsRetry = Math.min(30000, wsRetry * 2);
    }

    function connect() {
        if (ws || document.hidden || !window.WebSocket) return;
        clearTimeout(retryTimer);
        var protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
        try {
            ws = new WebSocket(protocol + "//" + window.location.host + "/ws/cache/" + huntId + "/");
        } catch (e) {
            retry();
            return;
        }
        var current = ws;
        var opened;
        ws.onopen = function () {
            if (ws !== current) return;
            wsHealthy = true;
            opened = performance.now();
            if (wsRetry > 1000) requestRefresh();
        };
        ws.onmessage = function (event) {
            if (ws !== current) return;
            var msg;
            try { msg = JSON.parse(event.data); } catch (e) { return; }
            if (!msg) return;
            var data = msg.data || {};
            if (msg.type === "position" && data.team_id) {
                upsertTeamMarker(data.team_id, data.team_name, data.team_color, data.lat, data.lng);
            } else if (msg.type === "progress") {
                addFeedLine(fillMsg(
                    data.is_finished ? msgs.finished : msgs.completed,
                    { team: data.team_name, order: data.station_order, points: data.points }
                ));
            } else if (msg.type === "leaderboard" || msg.type === "status" ||
                       (rotations && msg.type === "rotation") ||
                       (msg.type === "state" && data.status && data.status !== root.dataset.status)) {
                // Only the coach HTTP snapshot supplies pairings and timers.
                requestRefresh();
            }
        };
        ws.onclose = function () {
            if (ws !== current) return;
            ws = null;
            wsHealthy = false;
            if (opened !== undefined && performance.now() - opened > 10000) wsRetry = 1000;
            retry();
        };
    }

    // --- Polling fallback + leaderboard refresh ---
    var rotation = document.getElementById("coach-rotation");
    var count = document.getElementById("rehearsal-count");
    var arrival = document.getElementById("rehearsal-arrive");
    var timer;
    var refreshing = null;
    var queued = false;
    function renderRotation(data, elapsed) {
        var title = document.getElementById("coach-rotation-title");
        var pairs = document.getElementById("coach-rotation-pairs");
        var clock = document.getElementById("coach-rotation-timer");
        var label = rotation.dataset[data.phase];
        if (arrival) {
            arrival.hidden = data.phase !== "navigate" || !data.station_id;
            document.getElementById("rehearsal-station-id").value = data.station_id || "";
        }
        clearInterval(timer);
        clearTimeout(deadlineTimer);
        clock.textContent = "";
        pairs.textContent = "";
        if (data.round) {
            label = rotation.dataset.round + " " + data.round + " / " + data.total_rounds + " · " + data.title;
            var groups = data.pairs.map(function (p) {
                return p[0] + "–" + p[1];
            });
            if (data.solo) groups.push(rotation.dataset.solo + " " + data.solo);
            pairs.textContent = groups.join("  ·  ");
            var deadline = performance.now() + data.remaining_ms - elapsed / 2;
            function tick() {
                var left = Math.max(0, Math.ceil((deadline - performance.now()) / 1000));
                clock.textContent = (data.phase === "change" ? rotation.dataset.change + " " : "") +
                    String(Math.floor(left / 60)).padStart(2, "0") + ":" + String(left % 60).padStart(2, "0");
                if (!left) {
                    clearInterval(timer);
                    deadlineTimer = setTimeout(refreshState, 250);
                }
            }
            timer = setInterval(tick, 250);
            tick();
        } else if (data.phase === "navigate") {
            label = rotation.dataset.arrivals + " " + data.arrived_teams + " / 2";
        }
        if (title.textContent !== label) title.textContent = label;
    }

    var attendance = document.getElementById("checked-in-count");
    function requestRefresh() {
        if (!wakeTimer && !document.hidden) wakeTimer = setTimeout(refreshState, 80);
    }

    function refreshState() {
        clearTimeout(wakeTimer);
        wakeTimer = null;
        if (document.hidden) return;
        if (refreshing) {
            queued = true;
            return;
        }
        queued = false;
        var started = performance.now();
        var controller = new AbortController();
        refreshing = controller;
        var timeout = setTimeout(function () { controller.abort(); }, 10000);
        fetch(stateUrl, {
            cache: "no-store", signal: controller.signal,
            headers: { "Accept": "application/json" },
        })
            .then(function (r) { return r.ok ? r.json() : null; })
            .then(function (data) {
                if (controller.signal.aborted || !data || !data.ok) return;
                if (data.status && data.status !== root.dataset.status) {
                    suspend();
                    window.location.reload();
                    return;
                }
                // Refresh the entire preview, including its confirmation token.
                // Never update a hidden start form without showing the new teams.
                if (attendance && Number.isInteger(data.checked_in_count) &&
                        Number(attendance.textContent) !== data.checked_in_count) {
                    suspend();
                    window.location.reload();
                    return;
                }
                if (rotation && data.rotation) renderRotation(data.rotation, performance.now() - started);
                if (count && Number.isInteger(data.rehearsal_count)) count.textContent = data.rehearsal_count;
                (data.positions || []).forEach(function (p) {
                    if (p.lat === null) return;
                    upsertTeamMarker(p.team_id, p.team_name, p.team_color, p.lat, p.lng);
                });
                renderLeaderboard(data.leaderboard || []);
            })
            .catch(function () {})
            .finally(function () {
                clearTimeout(timeout);
                if (refreshing !== controller) return;
                refreshing = null;
                if (queued) requestRefresh();
            });
    }

    function renderLeaderboard(entries) {
        var container = document.querySelector("#cache-leaderboard .space-y-2");
        if (!container) return;
        container.textContent = "";
        entries.forEach(function (e) {
            var row = document.createElement("div");
            row.className = "flex items-center justify-between rounded-lg border border-gray-200 dark:border-gray-700 px-4 py-2";

            var left = document.createElement("div");
            left.className = "flex items-center gap-3";

            var rank = document.createElement("span");
            rank.className = "w-6 text-center font-bold " + (e.rank === 1 ? "text-amber-500" : "text-gray-400");
            rank.textContent = e.rank === 1 ? "🏆" : e.rank;

            var dot = document.createElement("span");
            dot.className = "inline-block h-3 w-3 rounded-full";
            dot.style.background = e.team_color;

            var name = document.createElement("span");
            name.className = "font-medium";
            name.textContent = e.team_name;

            if (!rotations) left.appendChild(rank);
            left.appendChild(dot);
            left.appendChild(name);

            if (e.is_finished) {
                var flag = document.createElement("span");
                flag.className = "text-xs text-green-600 dark:text-green-400";
                flag.textContent = "🏁";
                left.appendChild(flag);
            } else if (e.station_order) {
                var st = document.createElement("span");
                st.className = "text-xs text-gray-400";
                st.textContent = fillMsg(msgs.station, { order: e.station_order });
                left.appendChild(st);
            }

            var pts = document.createElement("span");
            pts.className = "font-bold";
            pts.textContent = e.points;

            row.appendChild(left);
            if (!rotations) row.appendChild(pts);
            container.appendChild(row);
        });
    }

    function suspend() {
        disconnect();
        clearInterval(timer);
        clearInterval(pollTimer);
        clearTimeout(deadlineTimer);
        clearTimeout(wakeTimer);
        pollTimer = wakeTimer = null;
        if (refreshing) refreshing.abort();
        refreshing = null;
        queued = false;
    }
    function resume() {
        if (document.hidden) return;
        connect();
        if (!pollTimer) {
            pollTimer = setInterval(function () {
                if (!refreshing && !wakeTimer && (!wsHealthy || rotations)) refreshState();
            }, rotation || count ? 4000 : (attendance ? 10000 : 30000));
        }
        requestRefresh();
    }
    window.addEventListener("pagehide", suspend);
    window.addEventListener("pageshow", function (event) { if (event.persisted) resume(); });
    window.addEventListener("offline", disconnect);
    window.addEventListener("online", resume);
    document.addEventListener("visibilitychange", function () {
        if (document.hidden) suspend();
        else resume();
    });
    resume();
});
