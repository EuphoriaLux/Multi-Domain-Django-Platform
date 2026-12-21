/* Solo rehearsal only. Keep each location fix on the phone and discard it
 * after computing the distance and bearing. The caller only learns arrival. */
(() => {
    'use strict';

    // Match crush_lu.geo and the arrival rule in views_crush_cache.cache_position_api.
    const radians = Math.PI / 180;
    const earthRadius = 6371008.8;
    const maxAccuracy = 200;
    const toleranceCap = 50;

    function direction(latitude, longitude, station) {
        const from = latitude * radians;
        const to = station.lat * radians;
        const delta = (station.lng - longitude) * radians;
        const a = Math.sin((to - from) / 2) ** 2 +
            Math.cos(from) * Math.cos(to) * Math.sin(delta / 2) ** 2;
        const distance = 2 * earthRadius * Math.asin(Math.sqrt(Math.min(1, a)));
        const bearing = Math.atan2(
            Math.sin(delta) * Math.cos(to),
            Math.cos(from) * Math.sin(to) - Math.sin(from) * Math.cos(to) * Math.cos(delta)
        ) / radians;
        return {distance, bearing};
    }

    window.createCacheSoloGPS = function (onArrive) {
        const root = document.getElementById('cache-rotations');
        const el = key => document.getElementById('rotation-' + key);
        let destination = null;
        let active = null;

        function message(key) {
            root.querySelectorAll('[data-gps]').forEach(node => {
                node.hidden = node.dataset.gps !== key;
            });
        }

        function clearDial() {
            el('needle').setAttribute('opacity', '0');
            el('north').hidden = true;
            el('ring').style.transform = '';
            el('needle').style.transform = '';
            el('distance').textContent = '';
        }

        // Pausing always requires another user tap to turn GPS back on.
        function pause(reason = '') {
            const session = active;
            active = null;
            if (session) {
                clearInterval(session.watchdog);
                if (session.watch !== null) navigator.geolocation.clearWatch(session.watch);
                window.removeEventListener('deviceorientationabsolute', orientation);
                window.removeEventListener('deviceorientation', orientation);
                if (window.__crushHeadingUpdate === heading) window.__crushHeadingUpdate = null;
            }
            el('start').hidden = false;
            el('stop').hidden = true;
            el('accuracy').textContent = '';
            clearDial();
            message(reason);
        }

        function rotate(key, degrees) {
            const previous = active[key] || 0;
            active[key] = previous + ((degrees - previous) % 360 + 540) % 360 - 180;
            el(key).style.transform = 'rotate(' + active[key] + 'deg)';
        }

        function paint() {
            if (!active || active.bearing === null) return;
            const northUp = performance.now() - active.lastHeading > 5000;
            const angle = northUp ? 0 : active.heading;
            rotate('ring', -angle);
            rotate('needle', active.bearing - angle);
            el('needle').setAttribute('opacity', '1');
            el('north').hidden = !northUp;
        }

        function heading(degrees) {
            if (!active || !Number.isFinite(degrees) || degrees < 0) return;
            active.heading = degrees + (window.screen.orientation?.angle ?? window.orientation ?? 0);
            active.lastHeading = performance.now();
            paint();
        }

        function orientation(event) {
            if (Number.isFinite(event.webkitCompassHeading) && event.webkitCompassHeading >= 0) {
                heading(event.webkitCompassHeading);
            } else if ((event.absolute || event.type === 'deviceorientationabsolute') &&
                Number.isFinite(event.alpha) && !(event.beta > 70 && event.beta < 110)) {
                heading(360 - event.alpha);
            }
        }

        async function enableCompass(session) {
            try {
                // Safari requires requesting orientation during the original tap.
                if (window.DeviceOrientationEvent?.requestPermission &&
                    await window.DeviceOrientationEvent.requestPermission() !== 'granted') return;
                if (active !== session) return;
                window.addEventListener('deviceorientationabsolute', orientation);
                window.addEventListener('deviceorientation', orientation);
            } catch {
                // GPS still works with a north-up dial when the compass is unavailable.
            }
        }

        function fix(coords) {
            const {latitude, longitude, accuracy, heading: course, speed} = coords;
            if (![latitude, longitude, accuracy].every(Number.isFinite) ||
                Math.abs(latitude) > 90 || Math.abs(longitude) > 180 || accuracy < 0) return;
            const now = performance.now();
            active.lastFix = now;
            el('accuracy').textContent = root.dataset.gpsAccuracy.replace('{n}', Math.round(accuracy));
            if (accuracy > maxAccuracy) {
                active.bearing = null;
                clearDial();
                message('weak');
                return;
            }
            const {distance, bearing} = direction(latitude, longitude, destination);
            if (distance <= destination.radius + Math.min(accuracy, toleranceCap)) {
                destination = null;
                pause();
                onArrive();
                return;
            }
            if (now - active.lastHeading > 3000 && speed > 1 && Number.isFinite(course) && course >= 0) {
                active.heading = course;
                active.lastHeading = now;
            }
            active.bearing = bearing;
            el('distance').textContent = Math.round(distance) + ' m';
            message('');
            paint();
        }

        function watch(session) {
            // Invalidate queued replies from an old watch, including a stalled
            // watch replaced while navigating to the same market.
            const sequence = ++session.sequence;
            const current = () => active === session && session.sequence === sequence && !document.hidden;
            session.lastFix = performance.now();
            if (session.watch !== null) navigator.geolocation.clearWatch(session.watch);
            try {
                session.watch = navigator.geolocation.watchPosition(
                    position => { if (current()) fix(position.coords); },
                    error => {
                        if (!current()) return;
                        if (error.code === 1) pause('denied');
                        else message('retry');
                    },
                    {enableHighAccuracy: true, maximumAge: 0, timeout: 15000}
                );
            } catch {
                pause('unavailable');
            }
        }

        el('start').addEventListener('click', () => {
            if (active || !destination || document.hidden) return;
            if (!navigator.geolocation) {
                message('unavailable');
                return;
            }
            const session = {watch: null, sequence: 0, bearing: null, lastHeading: -Infinity};
            active = session;
            el('start').hidden = true;
            el('stop').hidden = false;
            message('waiting');
            window.__crushHeadingUpdate = heading;
            enableCompass(session);
            session.watchdog = setInterval(() => {
                if (active !== session || document.hidden) return;
                if (performance.now() - session.lastFix > 25000) {
                    session.bearing = null;
                    clearDial();
                    message('retry');
                    watch(session);
                }
                paint();
            }, 3000);
            watch(session);
        });
        el('stop').addEventListener('click', () => pause());
        document.addEventListener('visibilitychange', () => { if (document.hidden) pause(); });
        window.addEventListener('pagehide', () => pause());

        return {
            target(station) {
                pause();
                destination = station;
            },
            stop() {
                destination = null;
                pause();
            },
        };
    };
})();
