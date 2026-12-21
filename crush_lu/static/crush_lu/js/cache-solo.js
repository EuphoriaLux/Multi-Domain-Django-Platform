/* One coach, seven virtual partners. Walking takes real time and only the
 * conversation clock is accelerated. No event, GPS feed or shared socket. */
(() => {
    'use strict';
    const root = document.getElementById('cache-rotations');
    const data = JSON.parse(document.getElementById('sim-data').textContent);
    const el = key => document.getElementById('rotation-' + key);
    const pause = document.getElementById('solo-pause');
    const next = document.getElementById('solo-next');
    const gps = window.createCacheSoloGPS(arrive);
    const speed = 30;
    const duration = {
        round: data.round_seconds * 1000 / speed,
        change: data.change_seconds * 1000 / speed,
    };
    let index, phase, paused, remaining, lastTick, cardIndex;

    // Keep progress only in this tab, without any coordinates or answers.
    function save() {
        try {
            sessionStorage.setItem(data.storage_key, JSON.stringify({
                index, phase, remaining, paused, cardIndex,
            }));
        } catch { /* Private browsing can disable storage. */ }
    }

    function draw() {
        const cards = data.rounds[index].card.cards;
        el('cards').hidden = !cards.length;
        el('card').textContent = cards[cardIndex] || '';
        el('index').textContent = (cardIndex + 1) + ' / ' + cards.length;
        el('draw').hidden = cards.length < 2;
        el('next').hidden = cardIndex === cards.length - 1;
        el('first').hidden = !el('next').hidden;
    }

    function clock() {
        const seconds = Math.ceil(remaining * speed / 1000);
        const time = String(Math.floor(seconds / 60)).padStart(2, '0') + ':' +
            String(seconds % 60).padStart(2, '0');
        if (el('timer').textContent !== time) el('timer').textContent = time;
        pause.textContent = paused ? pause.dataset.resume : pause.dataset.pause;
    }

    function enter(state, at, saved = {}) {
        gps.stop();
        phase = state;
        index = at;
        const round = data.rounds[index];
        const target = data.targets[round.market - 1];
        const timed = phase === 'round' || phase === 'change';
        paused = timed && saved.paused === true;
        remaining = timed ? duration[phase] : 0;
        if (Number.isFinite(saved.remaining) && saved.remaining > 0) {
            remaining = Math.min(remaining, saved.remaining);
        }
        lastTick = performance.now();
        cardIndex = Number.isInteger(saved.cardIndex) && round.card.cards[saved.cardIndex]
            ? saved.cardIndex : 0;
        root.dataset.phase = phase;
        root.dataset.round = timed ? round.number : '';
        root.dataset.partner = timed ? round.partner : '';
        root.querySelectorAll('[data-show]').forEach(node => {
            node.hidden = node.hasAttribute('data-solo-only') ||
                !node.dataset.show.split(' ').includes(phase);
        });
        root.querySelectorAll('.rotation-trail span').forEach((item, i) => {
            item.classList.toggle('visited', i + 1 < round.market);
            item.classList.toggle('current', i + 1 === round.market);
        });
        el('station').textContent = round.market;
        el('place').textContent = round.place + ' · ' + round.name;
        el('hint').textContent = round.hint;
        el('round').textContent = round.number;
        el('partner-seat').textContent = round.partner;
        el('partner-name').textContent = round.partner_name;
        el('clock').hidden = pause.hidden = next.hidden = !timed;
        el('solved').hidden = phase !== 'finished';
        el('answer').value = '';
        el('incorrect').hidden = true;
        document.getElementById('sim-other-clue').open = false;
        if (phase === 'navigate') {
            document.getElementById('solo-radius').textContent = target.radius + ' m';
            gps.target(target);
        }
        if (phase === 'round') {
            el('title').textContent = round.card.title;
            el('instructions').textContent = round.card.instructions;
            draw();
        }
        if (timed) clock();
        save();
    }

    function arrive() {
        if (phase === 'navigate') enter('round', index);
    }

    function advance() {
        if (phase === 'change') {
            enter('round', index);
        } else if (phase === 'round') {
            const following = data.rounds[index + 1];
            if (!following) enter('finale', index);
            else enter(following.market === data.rounds[index].market ? 'change' : 'navigate', index + 1);
        }
    }

    function tick() {
        if (!remaining || paused || document.hidden) return;
        const now = performance.now();
        remaining -= now - lastTick;
        lastTick = now;
        if (remaining <= 0) advance();
        else clock();
    }

    function resume() {
        let saved;
        try { saved = JSON.parse(sessionStorage.getItem(data.storage_key)); } catch { /* Start fresh. */ }
        if (Number.isInteger(saved?.index) && data.rounds[saved.index] &&
            ['navigate', 'round', 'change', 'finale', 'finished'].includes(saved.phase)) {
            enter(saved.phase, saved.index, saved);
        } else enter('navigate', 0);
    }

    root.dataset.seat = el('seat').textContent = 'A';
    el('team').textContent = 'Sapin';
    el('star').setAttribute('display', 'none');
    el('total').textContent = data.rounds.length;
    el('ended').hidden = true;
    el('clue').textContent = data.clues[0];
    document.getElementById('sim-clue').textContent = data.clues[1];
    document.getElementById('solo-manual').addEventListener('click', arrive);
    for (const id of ['solo-reset', 'sim-again']) {
        document.getElementById(id).addEventListener('click', () => enter('navigate', 0));
    }
    next.addEventListener('click', advance);
    pause.addEventListener('click', () => {
        paused = !paused;
        lastTick = performance.now();
        clock();
        save();
    });
    el('draw').addEventListener('click', () => {
        cardIndex = (cardIndex + 1) % data.rounds[index].card.cards.length;
        draw();
        save();
    });
    el('answer').addEventListener('input', () => { el('incorrect').hidden = true; });
    el('form').addEventListener('submit', event => {
        event.preventDefault();
        if (phase !== 'finale') return;
        if (data.answers.includes(el('answer').value.trim().toLowerCase())) enter('finished', index);
        else el('incorrect').hidden = false;
    });
    document.addEventListener('visibilitychange', () => {
        if (document.hidden) save();
        else lastTick = performance.now();
    });
    window.addEventListener('pagehide', save);
    resume();
    window.setInterval(tick, 100);
})();
