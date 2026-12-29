/* Players share one round. A tap asks the server to start it or to walk on;
 * a screen never decides by itself, nor whether a team has reached a market. */
(() => {
    "use strict";

    const root = document.getElementById("cache-rotations");
    const el = key => document.getElementById("rotation-" + key);
    const set = (key, value) => {
        const node = el(key);
        const text = String(value ?? "");
        if (node.textContent !== text) node.textContent = text;
    };
    const goOn = root.querySelectorAll("[data-go-on]");
    const steps = [el("submit"), ...goOn];
    const csrf = el("form").elements.csrfmiddlewaretoken.value;
    const POLL_MS = 4000;
    let state = null;
    let deadline = null;
    let cardIndex = 0;
    let pollTimer, clockTimer, inFlight;
    let refreshRequested = false;
    let stopped = false;
    // What the player has just sent: an answer, or a tap that moves the group on.
    let pending = null;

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
        if (stopped || document.hidden) return;
        if (inFlight) {
            refreshRequested = true;
            return;
        }
        clearTimeout(pollTimer);
        refreshRequested = false;
        const controller = new AbortController();
        inFlight = controller;
        const sent = pending;
        pending = null;
        const started = performance.now();
        let wait = POLL_MS;
        try {
            const body = new URLSearchParams(sent || {});
            const data = await post(root.dataset.syncUrl, body, controller);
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
                el("retry").hidden = false;
                if (sent?.answer) el("unsent").hidden = false;
                if (error.status === 429) wait = 15000;
            }
        } finally {
            inFlight = null;
            if (sent) steps.forEach(button => { button.disabled = false; });
            if (!stopped && !document.hidden) {
                pollTimer = setTimeout(sync, refreshRequested ? 0 : wait);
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
        pending = { answer };
        sync();
    });
    el("answer").addEventListener("input", () => {
        el("incorrect").hidden = el("unsent").hidden = true;
    });

    // Every phone offers the step, the first tap counts. It names the round or
    // market on this screen, so a late one can't start the round after it.
    goOn.forEach(button => {
        button.addEventListener("click", () => {
            const step = button.dataset.goOn;
            button.disabled = true;
            pending = { [step]: step === "start_round" ? state.round : state.station_id };
            sync();
        });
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
        stopGps();
    }
    window.addEventListener("pagehide", suspend);
    window.addEventListener("pageshow", event => { if (event.persisted) sync(); });
    window.addEventListener("online", sync);
    window.addEventListener("focus", sync);
    document.addEventListener("visibilitychange", () => {
        if (document.hidden) suspend();
        else sync();
    });
    sync();
})();
