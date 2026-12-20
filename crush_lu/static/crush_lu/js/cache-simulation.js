/* Fictional rehearsal using the live schedule. The optional WebSocket adapter
 * shares control changes between a coach's tabs. Offline files omit it. */
(function () {
    'use strict';
    const root = document.getElementById('cache-sim');
    if (!root) return;

    const data = JSON.parse(document.getElementById('sim-data').textContent);
    const el = key => document.getElementById('sim-' + key);
    const labels = root.dataset;
    const checks = [...root.querySelectorAll('[data-player]')];
    const presets = [...root.querySelectorAll('[data-size]')];
    const arrivals = [...root.querySelectorAll('[data-arrival]')];
    const nextLabel = el('next').textContent;
    const names = new Map(data.players.map(player => [player.id, player.name]));
    const seats = 'ABCDEFGH';
    const phone = document.getElementById('cache-rotations');
    const screen = key => document.getElementById('rotation-' + key);
    const person = el('person');
    const teamsByName = ['Sapin', 'Étoile'];
    const draws = new Map();
    let firstPreview = false;
    let solved = false;
    const speed = 30;
    const travelSeconds = 120; // Illustrative walk, with a separate arrival per team.
    let rounds, players, index, phase, seconds, lastTick, cardIndex;
    let playing = false;
    let publish = () => {};
    const requested = new URLSearchParams(location.search).get('player');

    // Only explicit actions travel over the socket. Each view keeps its own
    // player selection and cards. Ticking a clock never triggers a broadcast.
    function shared(action) {
        return (...args) => {
            action(...args);
            publish();
        };
    }

    function snapshot() {
        return {
            ids: checks.filter(box => box.checked).map(box => box.value).join(''),
            index, phase, playing, solved,
            arrived: arrivals.map(button => phase === 'travel' && button.disabled),
            seconds: phase === 'finale' ? 0 : Math.max(0, seconds),
        };
    }

    function restore(state, ageMs) {
        if (!data.plans[state.ids] || !data.schedules[state.ids.length]?.[state.index]) return;
        if (state.ids !== snapshot().ids) {
            checks.forEach(box => { box.checked = state.ids.includes(box.value); });
            resetTeams();
        }
        enter(state.phase, state.index);
        solved = state.solved;
        seconds = state.seconds;
        arrivals.forEach((button, i) => { button.disabled = state.arrived[i]; });
        el('arrived').textContent = state.arrived.filter(Boolean).length;
        setPlaying(state.playing);
        if (playing) tick(ageMs);
        showPlayer();
        showTime();
        el('solution').open = solved;
    }

    function player(seat) {
        return names.get(players[seats.indexOf(seat)]);
    }

    function myTeam() {
        return players.indexOf(person.value) < Math.ceil(players.length / 2) ? 0 : 1;
    }

    function myCard() {
        const round = rounds[index];
        const seat = seats[players.indexOf(person.value)];
        return round.solo === seat ? round.solo_card : round.card;
    }

    function showCard() {
        const card = myCard();
        const n = draws.get(person.value) || 0;
        screen('title').textContent = card.title;
        screen('instructions').textContent = card.instructions;
        screen('cards').hidden = !card.cards.length;
        screen('index').textContent = (n + 1) + ' / ' + card.cards.length;
        screen('card').textContent = card.cards[n] || '';
        screen('draw').hidden = card.cards.length < 2;
        screen('next').hidden = n === card.cards.length - 1;
        screen('first').hidden = !screen('next').hidden;
    }

    // Same panel and seat assignments as the walk, with a local clock and
    // fictional arrivals. Changing the viewer never advances the group.
    function showPlayer() {
        if (el('player').hidden) return;
        const round = rounds[index];
        const team = myTeam();
        const seat = seats[players.indexOf(person.value)];
        const onClock = phase === 'round' || phase === 'change';
        const solo = onClock && round.solo === seat;
        const pair = onClock && round.pairs.find(p => p.includes(seat));
        const partner = pair ? pair.replace(seat, '') : '';
        const state = phase === 'travel' ? (arrivals[team].disabled ? 'waiting' : 'navigate')
            : solved ? 'finished' : phase;
        phone.dataset.phase = state;
        phone.dataset.seat = seat;
        phone.dataset.round = onClock ? round.number : '';
        phone.dataset.partner = partner;
        phone.dataset.solo = String(solo);
        screen('team').textContent = teamsByName[team];
        screen('tree').setAttribute('display', team === 0 ? 'inline' : 'none');
        screen('star').setAttribute('display', team === 1 ? 'inline' : 'none');
        screen('seat').textContent = seat;
        screen('station').textContent = round.market;
        screen('place').textContent = round.place + ' · ' + round.name;
        screen('hint').textContent = round.hint;
        // The rotation stylesheet already places the pivot at the dial centre.
        screen('needle').setAttribute('transform', 'rotate(' + data.legs[round.market - 1].bearing + ')');
        screen('needle').setAttribute('opacity', '1');
        screen('arrivals').textContent = arrivals.filter(b => b.disabled).length;
        screen('clock').hidden = !onClock;
        screen('round').textContent = round.number;
        screen('total').textContent = rounds.length;
        screen('partner-seat').textContent = partner;
        screen('partner-name').textContent = partner ? player(partner) : '';
        screen('merge').hidden = round.number !== 4 || players.length === 6;
        if (phase === 'round') showCard();
        screen('clue').textContent = data.clues[team];
        el('clue').textContent = data.clues[1 - team];
        el('other-clue').open = false;
        screen('answer').value = '';
        screen('incorrect').hidden = true;
        screen('solved').hidden = !solved;
        screen('ended').hidden = true;
        phone.querySelectorAll('.rotation-trail span').forEach((item, i) => {
            item.classList.toggle('visited', i + 1 < round.market);
            item.classList.toggle('current', i + 1 === round.market);
        });
        phone.querySelectorAll('[data-show]').forEach(node => {
            node.hidden = !node.dataset.show.split(' ').includes(state) ||
                (node.hasAttribute('data-paired') && !partner) ||
                (node.hasAttribute('data-solo-only') && !solo);
        });
        el('step').disabled = el('fast').disabled = phase === 'finale';
        showTime();
    }

    function showView(asPlayer) {
        el('coach').hidden = el('intro').hidden = asPlayer;
        el('player').hidden = !asPlayer;
        el('player-view').setAttribute('aria-pressed', asPlayer);
        el('coach-view').setAttribute('aria-pressed', !asPlayer);
        if (asPlayer && firstPreview) {
            enter('travel', 0);
            publish();
        }
        else showPlayer();
    }

    function pairRow(pair) {
        const item = document.createElement('li');
        item.className = 'flex items-center justify-between gap-1 rounded-xl p-3 text-sm font-semibold ' +
            (pair.length === 2 ? 'bg-purple-50 dark:bg-purple-950' : 'bg-amber-50 dark:bg-amber-950');
        const playerLabel = seat => {
            const label = document.createElement('span');
            label.className = 'flex items-center gap-1.5';
            const badge = document.createElement('b');
            badge.className = 'inline-flex h-6 w-6 items-center justify-center rounded-full bg-purple-800 text-xs text-white';
            badge.textContent = seat;
            label.append(badge, player(seat));
            return label;
        };
        item.append(playerLabel(pair[0]), pair[1] ? '↔' : labels.solo);
        if (pair[1]) item.append(playerLabel(pair[1]));
        return item;
    }

    function showPrompt() {
        const cards = rounds[index].card.cards;
        el('cards').hidden = !cards.length;
        el('prompt').textContent = cards[cardIndex] || '';
        el('draw').hidden = cards.length < 2;
        el('index').textContent = (cardIndex + 1) + ' / ' + cards.length;
    }

    function showTime() {
        const left = Math.max(0, Math.ceil(seconds));
        el('time').textContent = phase === 'finale' ? '✓' :
            Math.floor(left / 60) + ':' + String(left % 60).padStart(2, '0');
        if (el('player').hidden) return;
        screen('timer').textContent = el('time').textContent.padStart(5, '0');
        if (phase === 'travel') {
            const leg = data.legs[rounds[index].market - 1];
            const progress = (travelSeconds - seconds) / travelSeconds;
            const remaining = Math.max(0, 1 - progress * (myTeam() === 0 ? 2 : 1));
            screen('distance').textContent = Math.max(1, Math.round(leg.distance_m * remaining)) + ' m';
        }
    }

    function setPlaying(value) {
        playing = value;
        lastTick = performance.now();
        if (playing) firstPreview = false;
        el('fast').textContent = el('play').textContent = playing ? labels.pause : labels.play;
    }

    function arrive(button) {
        button.disabled = true;
        const count = arrivals.filter(node => node.disabled).length;
        el('arrived').textContent = count;
        if (count === 2) enter('round', index);
        else showPlayer();
    }

    function enter(nextPhase, at) {
        firstPreview = false;
        solved = false;
        draws.clear();
        index = at;
        phase = nextPhase;
        lastTick = performance.now();
        const round = rounds[index];
        const walking = phase === 'travel';
        const done = phase === 'finale';
        const changing = phase === 'change';
        const active = phase === 'round' || changing;
        root.dataset.phase = phase;
        root.dataset.number = round.number;
        el('place').textContent = round.place;
        el('market').textContent = round.market;
        el('name').textContent = round.name;
        el('phase').textContent = walking ? labels.travel : done ? labels.finale :
            (changing ? labels.changes : labels.round) + ' ' + round.number + ' / ' + rounds.length;
        for (const nav of [el('jumps'), el('player-jumps')]) {
            for (const [i, jump] of [...nav.children].entries()) {
                jump.setAttribute('aria-current', !done && i === index ? 'step' : 'false');
            }
        }
        el('active').hidden = !active;
        el('arrive').hidden = !walking;
        el('finish').hidden = !done;
        el('challenge').hidden = changing;
        el('change').hidden = !changing;
        el('solution').open = false;
        el('next').disabled = done;
        el('next').textContent = index === rounds.length - 1 && phase === 'round' ?
            labels.finale : nextLabel;
        el('play').disabled = done;
        if (done) {
            setPlaying(false);
        } else if (walking) {
            el('hint').textContent = round.hint;
            el('arrived').textContent = '0';
            arrivals.forEach(button => { button.disabled = false; });
            seconds = travelSeconds;
        } else {
            seconds = changing ? data.change_seconds : data.round_seconds;
            el('pairs').replaceChildren(...round.pairs.map(pairRow));
            el('solo').hidden = !round.solo;
            if (round.solo) {
                el('pairs').append(pairRow(round.solo));
                el('solo-name').textContent = player(round.solo) + ' · ' + round.solo_card.title;
                el('solo-prompt').textContent = round.solo_card.cards[0];
            }
            el('title').textContent = round.card.title;
            el('instructions').textContent = round.card.instructions;
            cardIndex = 0;
            showPrompt();
        }
        if (el('player').hidden) showTime();
        else showPlayer();
    }

    function advance() {
        if (phase !== 'round') enter('round', index);
        else if (index + 1 === rounds.length) enter('finale', index);
        else if (rounds[index].market !== rounds[index + 1].market) enter('travel', index + 1);
        else enter('change', index + 1);
    }

    function resetTeams() {
        const ids = checks.filter(box => box.checked).map(box => box.value).join('');
        const teams = data.plans[ids];
        players = teams.flat();
        const previous = person.value;
        person.replaceChildren(...players.map((id, i) =>
            new Option(seats[i] + ' · ' + names.get(id) + ' · ' + teamsByName[teams[0].includes(id) ? 0 : 1], id)
        ));
        if (players.includes(previous)) person.value = previous;
        const open = el('open-player');
        if (open) open.href = '?player=' + players[0];
        rounds = data.schedules[ids.length];
        setPlaying(false);
        checks.forEach(box => { box.disabled = ids.length === 6 && box.checked; });
        presets.forEach(button => button.setAttribute('aria-pressed', Number(button.dataset.size) === ids.length));
        el('count').textContent = ids.length;
        el('meetings').textContent = rounds.reduce((sum, round) => sum + round.pairs.length, 0);
        const teamNames = team => team.map(id => seats[players.indexOf(id)] + ' · ' + names.get(id)).join('  /  ');
        el('sapin').textContent = teamNames(teams[0]);
        el('etoile').textContent = teamNames(teams[1]);
        function roundButton(round, i) {
            const button = document.createElement('button');
            button.type = 'button';
            button.className = 'min-h-11 flex-1 rounded-lg bg-white/10 font-bold hover:bg-white/20 aria-[current=step]:bg-white aria-[current=step]:text-purple-950';
            button.textContent = round.number;
            button.title = labels.round + ' ' + round.number + ' · ' + round.place + ' · ' + round.card.title;
            button.setAttribute('aria-label', button.title);
            button.addEventListener('click', shared(() => {
                setPlaying(false);
                enter('round', i);
            }));
            return button;
        }
        el('jumps').replaceChildren(...rounds.map(roundButton));
        el('player-jumps').replaceChildren(...rounds.map((round, i) => {
            const button = roundButton(round, i);
            button.className = 'min-h-11 flex-1 rounded-lg bg-purple-50 font-bold text-purple-950 aria-[current=step]:bg-purple-800 aria-[current=step]:text-white';
            return button;
        }));
        enter('round', 0);
    }

    checks.forEach(box => box.addEventListener('change', shared(resetTeams)));
    presets.forEach(button => button.addEventListener('click', shared(() => {
        checks.forEach((box, i) => { box.checked = i < Number(button.dataset.size); });
        resetTeams();
    })));
    arrivals.forEach(button => button.addEventListener('click', shared(() => arrive(button))));
    el('draw').addEventListener('click', () => {
        cardIndex = (cardIndex + 1) % rounds[index].card.cards.length;
        showPrompt();
    });
    el('play').addEventListener('click', shared(() => setPlaying(!playing)));
    el('next').addEventListener('click', shared(() => {
        const next = index + (phase === 'round' ? 1 : 0);
        if (next === rounds.length) enter('finale', index);
        else enter('round', next);
    }));
    function restart() {
        setPlaying(false);
        enter('travel', 0);
        publish();
    }
    el('reset').addEventListener('click', restart);
    el('again').addEventListener('click', restart);
    el('rewind').addEventListener('click', restart);
    el('player-view').addEventListener('click', () => showView(true));
    el('coach-view').addEventListener('click', () => showView(false));
    person.addEventListener('change', showPlayer);
    el('fast').addEventListener('click', shared(() => setPlaying(!playing)));
    el('step').addEventListener('click', shared(() => {
        setPlaying(false);
        if (phase === 'travel' && !arrivals[myTeam()].disabled) arrive(arrivals[myTeam()]);
        else advance();
    }));
    screen('start').addEventListener('click', shared(() => arrive(arrivals[myTeam()])));
    el('other-arrival').addEventListener('click', shared(() => arrive(arrivals[1 - myTeam()])));
    screen('draw').addEventListener('click', () => {
        const n = draws.get(person.value) || 0;
        draws.set(person.value, (n + 1) % myCard().cards.length);
        showCard();
    });
    screen('answer').addEventListener('input', () => { screen('incorrect').hidden = true; });
    screen('form').addEventListener('submit', event => {
        event.preventDefault();
        if (phase !== 'finale') return;
        if (!data.answers.includes(screen('answer').value.trim().toLowerCase())) {
            screen('incorrect').hidden = false;
            return;
        }
        solved = true;
        showPlayer();
        el('solution').open = true;
        publish();
    });

    resetTeams();
    if (players.includes(requested)) {
        person.value = requested;
        showView(true);
    }
    firstPreview = !requested;
    el('seek').open = window.matchMedia('(min-width: 1024px)').matches;
    if (root.dataset.initialView === 'player') showView(true);
    if (root.connectRehearsal) publish = root.connectRehearsal(restore, snapshot);
    document.addEventListener('visibilitychange', () => {
        if (!root.connectRehearsal && document.hidden) setPlaying(false);
        if (root.connectRehearsal && !document.hidden && playing) tick(performance.now() - lastTick);
    });
    function tick(elapsedMs) {
        lastTick = performance.now();
        seconds -= elapsedMs * speed / 1000;
        // A tab may have slept through several rounds. The stored start time
        // also lets a new viewer join while accelerated playback is running.
        while (playing && seconds <= 0) {
            const overrun = -seconds;
            advance();
            seconds -= overrun;
        }
        if (phase === 'travel' && seconds <= travelSeconds / 2 && arrivals.every(b => !b.disabled)) {
            arrive(arrivals[0]);
        }
        showTime();
    }
    window.setInterval(() => {
        if (playing) tick(performance.now() - lastTick);
    }, 100);
}());
