/* Only loaded on the coach rehearsal page. No event ID, GPS or real players. */
(() => {
    'use strict';
    const root = document.getElementById('cache-sim');
    const status = document.getElementById('sim-connection');
    if (!root || !status) return;

    root.connectRehearsal = (apply, snapshot) => {
        let socket, retry, watchdog;
        let ready = false;
        let dirty = false;
        let active = true;
        let backoff = 1000;

        function report(connected) {
            ready = connected;
            status.dataset.status = connected ? 'connected' : 'offline';
            status.textContent = connected ? status.dataset.connected : status.dataset.offline;
        }

        function publish() {
            if (!ready || socket?.readyState !== WebSocket.OPEN) {
                dirty = true;
                return;
            }
            socket.send(JSON.stringify({type: 'update', state: snapshot()}));
            dirty = false;
        }

        function reconnect() {
            report(false);
            clearTimeout(watchdog);
            clearTimeout(retry);
            if (active && navigator.onLine) {
                retry = setTimeout(connect, backoff + Math.random() * 400);
                backoff = Math.min(30000, backoff * 2);
            }
        }

        function connect() {
            if (!active || socket) return;
            clearTimeout(retry);
            const scheme = location.protocol === 'https:' ? 'wss:' : 'ws:';
            try {
                socket = new WebSocket(scheme + '//' + location.host + '/ws/cache/simulation/');
            } catch {
                reconnect();
                return;
            }
            const current = socket;
            watchdog = setTimeout(() => current.close(), 10000);
            current.onmessage = event => {
                if (socket !== current) return;
                let message;
                try { message = JSON.parse(event.data); } catch { return; }
                if (message?.type !== 'ready' && message?.type !== 'state') return;
                clearTimeout(watchdog);
                backoff = 1000;
                report(true);
                if (message.state) {
                    // After a reconnect, the shared clock wins over any stale tab.
                    dirty = false;
                    apply(message.state, Math.max(0, message.server_ms - message.state.updated_ms));
                } else if (dirty) publish();
            };
            current.onclose = () => {
                if (socket !== current) return;
                socket = null;
                reconnect();
            };
        }

        function disconnect() {
            const previous = socket;
            socket = null;
            previous?.close();
            clearTimeout(watchdog);
            clearTimeout(retry);
            report(false);
        }

        window.addEventListener('offline', disconnect);
        window.addEventListener('online', connect);
        window.addEventListener('pagehide', () => { active = false; disconnect(); });
        window.addEventListener('pageshow', () => { active = true; connect(); });
        connect();
        return publish;
    };
})();
