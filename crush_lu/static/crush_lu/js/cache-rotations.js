/* Players share the server clock. A screen can draw another question,
 * never advance a round or decide whether a team has reached a market. */
(() => {
    "use strict";

    const POLL_MS = 4000;
    // pagehide may precede visibilitychange, including in the back-forward cache.
    let paused = document.hidden;

    // The socket only invalidates a snapshot. All private state, including
    // the decision to enter the game, comes from the signed-in HTTP views.
    function watchHunt(huntId, expectedStatus, refresh, pause) {
        let socket, retryTimer, wakeTimer;
        let backoff = 1000;
        let reconnecting = false;
        function wake() {
            if (paused || document.hidden || wakeTimer) return;
            // Arrival, status and rotation can describe a single commit.
            wakeTimer = setTimeout(() => {
                wakeTimer = null;
                refresh();
            }, 80);
        }
        function disconnect() {
            clearTimeout(retryTimer);
            if (socket) {
                const old = socket;
                socket = null;
                old.close();
            }
        }
        function retry() {
            reconnecting = true;
            retryTimer = setTimeout(connect, backoff + Math.random() * 500);
            backoff = Math.min(30000, backoff * 2);
        }
        function connect() {
            if (!huntId || paused || document.hidden || socket || !window.WebSocket) return;
            clearTimeout(retryTimer);
            const protocol = location.protocol === "https:" ? "wss:" : "ws:";
            try {
                socket = new WebSocket(protocol + "//" + location.host + "/ws/cache/" + huntId + "/");
            } catch {
                retry();
                return;
            }
            const current = socket;
            let opened;
            current.onopen = () => {
                if (socket !== current) return;
                opened = performance.now();
                if (reconnecting) wake();
                reconnecting = false;
            };
            current.onmessage = event => {
                if (socket !== current) return;
                let msg;
                try { msg = JSON.parse(event.data); } catch { return; }
                if (msg?.type === "rotation" || msg?.type === "status" ||
                    (msg?.type === "state" && msg.data?.status && msg.data.status !== expectedStatus)) wake();
            };
            current.onclose = () => {
                if (socket !== current) return;
                socket = null;
                if (opened !== undefined && performance.now() - opened > 10000) backoff = 1000;
                retry();
            };
        }
        function resume() {
            if (document.hidden) return;
            paused = false;
            connect();
            wake();
        }
        function suspend() {
            paused = true;
            disconnect();
            clearTimeout(wakeTimer);
            wakeTimer = null;
            pause();
        }
        const visibility = () => document.hidden ? suspend() : resume();
        const restore = event => { if (event.persisted) resume(); };
        window.addEventListener("pagehide", suspend);
        window.addEventListener("pageshow", restore);
        window.addEventListener("online", resume);
        window.addEventListener("offline", disconnect);
        window.addEventListener("focus", wake);
        document.addEventListener("visibilitychange", visibility);
        connect();
        return () => {
            window.removeEventListener("pagehide", suspend);
            window.removeEventListener("pageshow", restore);
            window.removeEventListener("online", resume);
            window.removeEventListener("offline", disconnect);
            window.removeEventListener("focus", wake);
            document.removeEventListener("visibilitychange", visibility);
            suspend();
        };
    }

    const lobby = document.getElementById("cache-rotation-lobby");
    if (lobby) {
        const { huntId, stateUrl, lobbyUrl, playUrl } = lobby.dataset;
        let timer, pending, queued;
        const stop = watchHunt(huntId, "draft", waitForStart, () => {
            clearTimeout(timer);
            pending?.abort();
        });
        async function waitForStart() {
            if (paused || document.hidden) return;
            if (pending) {
                queued = true;
                return;
            }
            clearTimeout(timer);
            queued = false;
            const controller = new AbortController();
            pending = controller;
            const timeout = setTimeout(() => controller.abort(), 6500);
            try {
                const response = await fetch(stateUrl, { cache: "no-store", signal: controller.signal });
                if (paused) return;
                if (response.status === 404 && document.getElementById("cache-closed")) {
                    stop();
                    document.getElementById("cache-waiting").hidden = true;
                    document.getElementById("cache-waiting-hint").hidden = true;
                    document.getElementById("cache-closed").hidden = false;
                    return;
                }
                if (response.ok) {
                    const state = await response.json();
                    if (!paused && state.ok && (state.status !== "draft" || state.assigned !== Boolean(huntId))) {
                        stop();
                        location.replace(state.assigned && state.status !== "draft" ? playUrl : lobbyUrl);
                        return;
                    }
                }
            } catch { /* The next poll retries a dropped connection. */ }
            finally {
                clearTimeout(timeout);
                pending = null;
            }
            if (!paused && !document.hidden) timer = setTimeout(waitForStart, queued ? 80 : POLL_MS);
        }
        timer = setTimeout(waitForStart, 2000);
        return;
    }

    const root = document.getElementById("cache-rotations");
    if (!root) return;
    const el = key => document.getElementById("rotation-" + key);
    const set = (key, value) => {
        const node = el(key);
        const text = String(value ?? "");
        if (node.textContent !== text) node.textContent = text;
    };
    const csrf = el("form").elements.csrfmiddlewaretoken.value;
    let state = null;
    let deadline = null;
    let cardIndex = 0;
    let pollTimer, clockTimer, inFlight;
    let refreshRequested = false;
    let stopped = false;
    let pendingAnswer = null;
    let retryAfter = 0;

    // Keep requests bounded across mobile network handovers, including a
    // response that delivers its headers but stalls before the JSON body.
    async function post(url, body, controller) {
        const timeout = setTimeout(() => controller.abort(), 6500);
        const headers = { "Accept": "application/json", "X-CSRFToken": csrf };
        if (typeof body === "string") headers["Content-Type"] = "application/json";
        try {
            const response = await fetch(url, {
                method: "POST", credentials: "same-origin", cache: "no-store",
                headers, body, signal: controller.signal,
            });
            if (response.redirected || !response.ok) {
                const error = new Error("Request rejected");
                error.status = response.redirected ? 401 : response.status;
                throw error;
            }
            const result = await response.json();
            if (!result.ok) throw new Error("No update");
            return result;
        } finally {
            clearTimeout(timeout);
        }
    }

    function drawCard() {
        const cards = state.challenge?.cards || [];
        el("cards").hidden = !cards.length;
        el("draw").hidden = cards.length < 2;
        if (cardIndex >= cards.length) cardIndex = 0;
        set("index", (cardIndex + 1) + " / " + cards.length);
        set("card", cards[cardIndex]);
        el("next").hidden = cardIndex === cards.length - 1;
        el("first").hidden = !el("next").hidden;
    }

    el("draw").addEventListener("click", () => {
        cardIndex++;
        drawCard();
    });

    function tick() {
        if (deadline === null) return;
        const seconds = Math.max(0, Math.ceil((deadline - performance.now()) / 1000));
        const two = n => String(n).padStart(2, "0");
        set("timer", two(Math.floor(seconds / 60)) + ":" + two(seconds % 60));
    }

    function render(data, rtt) {
        const changed = state?.phase !== data.phase || state?.round !== data.round ||
            state?.station_id !== data.station_id;
        if (changed) {
            stopGps();
            cardIndex = 0;
            el("answer").value = "";
            el("incorrect").hidden = el("unsent").hidden = true;
        }
        state = data;
        root.dataset.phase = data.phase;
        root.dataset.round = data.round ?? "";
        root.dataset.seat = data.seat || "";
        root.dataset.partner = data.partner?.seat || "";
        root.dataset.solo = String(Boolean(data.solo));
        set("seat", data.seat);
        set("partner-seat", data.partner?.seat);
        set("partner-name", data.partner?.name);
        set("station", data.station);
        set("place", data.station_name);
        set("hint", data.hint);
        set("arrivals", data.arrived_teams);
        set("round", data.round);
        set("total", data.total_rounds);
        el("merge").hidden = data.round !== 4 || data.player_count === 6;
        set("title", data.challenge?.title);
        set("instructions", data.challenge?.instructions);
        set("clue", data.clue);
        drawCard();
        if (data.incorrect) el("incorrect").hidden = false;
        el("solved").hidden = !data.solved;
        el("ended").hidden = !!data.solved;
        root.querySelectorAll(".rotation-trail span").forEach((item, index) => {
            item.classList.toggle("visited", index + 1 < data.station);
            item.classList.toggle("current", index + 1 === data.station);
        });
        root.querySelectorAll("[data-show]").forEach(node => {
            const visible = node.dataset.show.split(" ").includes(data.phase) &&
                (!node.hasAttribute("data-paired") || Boolean(data.partner)) &&
                (!node.hasAttribute("data-solo-only") || Boolean(data.solo));
            if (node.hidden === visible) node.hidden = !visible;
        });

        // Estimate the response transit time. The phone's calendar/timezone
        // does not matter, and each server update corrects the estimate.
        deadline = Number.isFinite(data.ends_ms)
            ? performance.now() + data.ends_ms - data.server_ms - rtt / 2
            : null;
        el("clock").hidden = deadline === null;
        clearInterval(clockTimer);
        if (deadline !== null) {
            tick();
            clockTimer = setInterval(tick, 250);
        }
        if (changed && root.getBoundingClientRect().top < 0) root.scrollIntoView();
        if (data.phase === "finished") stopped = true;
    }

    async function sync() {
        if (stopped || paused || document.hidden) return;
        if (inFlight) {
            refreshRequested = true;
            return;
        }
        clearTimeout(pollTimer);
        if (retryAfter > performance.now()) {
            pollTimer = setTimeout(sync, retryAfter - performance.now());
            return;
        }
        refreshRequested = false;
        const controller = new AbortController();
        inFlight = controller;
        const answer = pendingAnswer;
        pendingAnswer = null;
        const started = performance.now();
        let wait = POLL_MS;
        try {
            const body = new URLSearchParams(answer === null ? {} : { answer });
            const data = await post(root.dataset.syncUrl, body, controller);
            if (controller.signal.aborted) return;
            el("retry").hidden = true;
            render(data, performance.now() - started);
            if (deadline !== null) {
                // A short floor avoids a tight retry loop if the estimated
                // deadline lands just before the real server transition.
                wait = Math.max(250, Math.min(wait, deadline - performance.now()));
            }
        } catch (error) {
            stopGps();
            if ([401, 403, 404].includes(error.status)) {
                stopped = true;
                clearInterval(clockTimer);
                el("panel").hidden = true;
                el("denied").hidden = false;
                el("retry").hidden = true;
                root.dataset.phase = "denied";
            } else {
                el("retry").hidden = paused;
                if (answer !== null) el("unsent").hidden = false;
                if (error.status === 429) retryAfter = performance.now() + 15000;
            }
        } finally {
            inFlight = null;
            if (answer !== null) el("submit").disabled = false;
            if (stopped) stopUpdates();
            else if (!paused && !document.hidden) {
                pollTimer = setTimeout(sync, Math.max(retryAfter - performance.now(), refreshRequested ? 80 : wait));
            }
        }
    }

    el("form").addEventListener("submit", event => {
        event.preventDefault();
        if (state?.phase !== "finale" || el("submit").disabled) return;
        const answer = el("answer").value.trim();
        if (!answer) return;
        el("incorrect").hidden = el("unsent").hidden = true;
        el("submit").disabled = true;
        pendingAnswer = answer;
        sync();
    });
    el("answer").addEventListener("input", () => {
        el("incorrect").hidden = el("unsent").hidden = true;
    });

    // GPS is opt-in for each leg. Old watch callbacks and late HTTP replies
    // are scoped to that leg, even after stopping and restarting on the same page.
    let gps = null;

    function gpsMessage(message) {
        root.querySelectorAll("[data-gps]").forEach(node => {
            node.hidden = node.dataset.gps !== message;
        });
    }

    function stopGps(message = "") {
        const session = gps;
        gps = null;
        if (session) {
            session.request?.abort();
            clearInterval(session.watchdog);
            if (session.watch !== null) navigator.geolocation.clearWatch(session.watch);
            window.removeEventListener("deviceorientationabsolute", onOrientation);
            window.removeEventListener("deviceorientation", onOrientation);
            window.__crushHeadingUpdate = null;
        }
        el("start").hidden = false;
        el("stop").hidden = el("north").hidden = true;
        el("needle").setAttribute("opacity", "0");
        el("ring").style.transform = "";
        set("distance", "");
        set("accuracy", "");
        gpsMessage(message);
    }

    function rotate(key, target) {
        // Follow the shorter arc, including 359° → 0°.
        const current = gps[key] || 0;
        gps[key] = current + ((target - current) % 360 + 540) % 360 - 180;
        el(key).style.transform = "rotate(" + gps[key] + "deg)";
    }

    function paintCompass() {
        if (!gps || gps.bearing === null) return;
        const northUp = performance.now() - gps.lastHeading > 5000;
        const heading = northUp ? 0 : gps.heading;
        rotate("ring", -heading);
        rotate("needle", gps.bearing - heading);
        el("needle").setAttribute("opacity", "1");
        el("north").hidden = !northUp;
    }

    function onHeading(degrees) {
        if (!gps || !Number.isFinite(degrees) || degrees < 0) return;
        const angle = window.screen.orientation?.angle ?? window.orientation ?? 0;
        gps.heading = degrees + angle;
        gps.lastHeading = performance.now();
        paintCompass();
    }

    function onOrientation(event) {
        if (Number.isFinite(event.webkitCompassHeading) && event.webkitCompassHeading >= 0) {
            onHeading(event.webkitCompassHeading);
        } else if ((event.absolute || event.type === "deviceorientationabsolute") &&
            Number.isFinite(event.alpha) && !(event.beta > 70 && event.beta < 110)) {
            // A relative alpha has an arbitrary zero. Use GPS course or a
            // north-up dial when the browser only supplies relative samples.
            onHeading(360 - event.alpha);
        }
    }

    async function sendFix(session, position) {
        if (session !== gps || document.hidden) return;
        const now = performance.now();
        session.lastFix = now;
        const { latitude, longitude, accuracy, heading, speed } = position.coords;
        if (![latitude, longitude, accuracy].every(Number.isFinite)) return;
        if (now - session.lastHeading > 3000 && speed > 1 && Number.isFinite(heading)) {
            session.heading = heading;
            session.lastHeading = now;
            paintCompass();
        }
        if (session.request || now < session.nextPost) return;
        session.nextPost = now + 3000;
        session.request = new AbortController();
        try {
            const data = await post(root.dataset.positionUrl, JSON.stringify({
                lat: latitude, lng: longitude, accuracy, station_id: session.stationId,
            }), session.request);
            if (session !== gps) return;
            if (data.arrived || data.unlocked) {
                stopGps();
                sync();
                return;
            }
            set("accuracy", root.dataset.gpsAccuracy.replace("{n}", Math.round(accuracy)));
            gpsMessage(data.accepted === false ? "weak" : "");
            session.bearing = Number.isFinite(data.bearing) ? data.bearing : null;
            set("distance", Number.isFinite(data.distance_m) ? Math.round(data.distance_m) + " m" : "");
            if (session.bearing === null) {
                el("needle").setAttribute("opacity", "0");
                el("north").hidden = true;
            } else {
                paintCompass();
            }
        } catch (error) {
            if (session !== gps) return;
            if ([401, 403, 404, 409].includes(error.status)) {
                stopGps();
                sync();
            } else {
                if (error.status === 429) session.nextPost = performance.now() + 15000;
                gpsMessage("retry");
            }
        } finally {
            session.request = null;
        }
    }

    function watch(session) {
        session.lastFix = performance.now();
        if (session.watch !== null) navigator.geolocation.clearWatch(session.watch);
        try {
            session.watch = navigator.geolocation.watchPosition(
                fix => sendFix(session, fix),
                error => {
                    if (gps !== session) return;
                    if (error.code === 1) stopGps("denied");
                    else gpsMessage("retry");
                },
                { enableHighAccuracy: true, maximumAge: 3000, timeout: 15000 },
            );
        } catch {
            stopGps("unavailable");
        }
    }

    el("start").addEventListener("click", async () => {
        if (gps || stopped || state?.phase !== "navigate" || document.hidden) return;
        if (!navigator.geolocation) {
            gpsMessage("unavailable");
            return;
        }
        const session = {
            stationId: state.station_id, watch: null, bearing: null,
            nextPost: 0, lastHeading: -Infinity,
        };
        gps = session;
        gpsMessage("waiting");
        el("start").hidden = true;
        el("stop").hidden = false;
        // On Safari the permission request must start inside the button tap.
        // GPS still works if compass permission is unavailable or refused.
        window.__crushHeadingUpdate = onHeading;
        session.watchdog = setInterval(() => {
            if (performance.now() - session.lastFix > 25000) {
                gpsMessage("retry");
                watch(session);
            }
            paintCompass();
        }, 3000);
        watch(session);
        try {
            if (window.DeviceOrientationEvent?.requestPermission &&
                await window.DeviceOrientationEvent.requestPermission() !== "granted") return;
            if (session !== gps) return;
            window.addEventListener("deviceorientationabsolute", onOrientation);
            window.addEventListener("deviceorientation", onOrientation);
        } catch {
            // Without a compass the dial is north-up until a GPS course is available.
        }
    });

    el("stop").addEventListener("click", () => stopGps());
    function suspend() {
        clearTimeout(pollTimer);
        clearInterval(clockTimer);
        inFlight?.abort();
        stopGps();
    }
    const stopUpdates = watchHunt(root.dataset.huntId, "live", sync, suspend);
    sync();
})();
