(() => {
    "use strict";
    const root = document.querySelector("#app"),
        book = JSON.parse(document.querySelector("#story").textContent);
    const offline = location.protocol === "file:" || book.offline;
    let lang = 0,
        state = book.state,
        index = 0,
        step = 0,
        busy = false,
        timers = [];
    if (offline)
        try {
            state = JSON.parse(localStorage.getItem(book.cacheKey)) || state;
        } catch {}
    try {
        lang = Number(sessionStorage.getItem("keepsake.lang")) || 0;
        if (![0, 1, 2, 3].includes(lang)) lang = 0;
    } catch {}
    const t = (a) => (Array.isArray(a) ? a[lang] : a.split("|")[lang]);
    const esc = (v) =>
        String(v).replace(
            /[&<>"']/g,
            (x) =>
                ({
                    "&": "&amp;",
                    "<": "&lt;",
                    ">": "&gt;",
                    '"': "&quot;",
                    "'": "&#39;",
                })[x],
        );
    const txt = (a) => esc(t(a)).replaceAll("{name}", () => esc(state.nickname || "✦"));
    const ch = () => book.chapters[index],
        done = () => state.chapter || 0;
    const solved = (i) => state.steps?.[i] || 0;
    const has = (i, s) => book.assets.some(([a, b]) => i === a && s === b);
    const media = (i, s) => "media/" + i + "/" + s + "/";
    const photo = (i, s) =>
        '<img class="photo" alt="' +
        t("Memory|Erinnerung|Souvenir|Erënnerung") +
        " " +
        (i + 1) +
        '" src="' +
        media(i, s) +
        '">';
    const photos = (i) =>
        [0, 1, 2]
            .filter((s) => has(i, s))
            .map((s) => photo(i, s))
            .join("");
    const heading = (v) => '<h1 tabindex="-1">' + v + "</h1>";
    const btn = (a, b, c = "") =>
        '<button type="button" class="' +
        c +
        '" data-action="' +
        a +
        '">' +
        b +
        "</button>";
    const primary = (a, b) => btn(a, b, "primary");
    const next = () => t("Continue|Weiter|Continuer|Weider") + " →";
    const again = () => t("Try again|Nochmal|Réessayer|Nach eng Kéier");
    const names = ["English", "Deutsch", "Français", "Lëtzebuergesch"];
    const delay = (fn, ms) => timers.push(setTimeout(fn, ms));
    let actions = {},
        screen;
    function show(html, handlers = {}, here) {
        timers.forEach(clearTimeout);
        timers = [];
        document.getElementById("notice")?.remove();
        screen = here;
        actions = { map: map, home: cover, book: album, ...handlers };
        document.documentElement.lang = ["en", "de", "fr", "lb"][lang];
        root.innerHTML =
            "<nav>" +
            btn("map", "✦ " + t("Map|Karte|Carte|Kaart")) +
            "<small>" +
            (book.preview ? "Preview · " : "") +
            Math.min(done(), 13) +
            ' / 13</small><select aria-label="Language">' +
            names
                .map(
                    (l, i) =>
                        '<option value="' +
                        i +
                        '" ' +
                        (lang === i ? "selected" : "") +
                        ">" +
                        l +
                        "</option>",
                )
                .join("") +
            "</select></nav>" +
            html;
        root.querySelector("select").onchange = (e) => {
            if (!busy) {
                lang = +e.target.value;
                try {
                    sessionStorage.setItem("keepsake.lang", lang);
                } catch {}
                screen();
            }
        };
        root.querySelector("h1")?.focus({ preventScroll: true });
        window.scrollTo(0, 0);
    }
    function notice(message) {
        document.getElementById("notice")?.remove();
        const n = document.createElement("div");
        n.id = "notice";
        n.role = "status";
        n.textContent = message;
        document.body.append(n);
        setTimeout(() => n.remove(), 3800);
    }
    root.addEventListener("click", (e) => {
        const a = e.target.closest("[data-action]")?.dataset.action;
        if (a && !busy && Object.hasOwn(actions, a)) actions[a]();
    });
    async function save(action, text = "") {
        busy = true;
        try {
            if (offline) {
                if (action === "solve") {
                    state.steps ??= {};
                    state.steps[index] = Math.max(solved(index), step + 1);
                    const item = ch().games[step];
                    if (text && item.kind === "nickname") state.nickname = text;
                    if (text === "pin" && item.kind === "postcard")
                        state.favorite = [index, step];
                    if (text && item.kind === "scene") {
                        if (item.items === "piano") state.tune = text;
                        if (item.items === "pizza") state.toppings = text;
                    }
                } else if (action === "finish")
                    state.chapter = Math.max(done(), index + 1);
                else if (action === "find")
                    state.found = [...new Set([...(state.found || []), index])];
                try {
                    localStorage.setItem(book.cacheKey, JSON.stringify(state));
                } catch {
                    notice(
                        t(
                            "Session only|Nur diese Sitzung|Session uniquement|Nëmmen dës Sessioun",
                        ),
                    );
                }
            } else {
                const res = await fetch("save/", {
                    method: "POST",
                    mode: "same-origin",
                    headers: {
                        "X-CSRFToken": document.querySelector(
                            "[name=csrfmiddlewaretoken]",
                        ).value,
                    },
                    body: new URLSearchParams({ action, index, step, text }),
                });
                if (!res.ok || res.redirected) throw Error();
                state = await res.json();
            }
            return true;
        } catch {
            notice(
                t(
                    "Could not save. Check your connection and sign-in.|Speichern fehlgeschlagen. Prüfe Verbindung und Anmeldung.|Échec de sauvegarde. Vérifie ta connexion.|Net gespäichert. Kontrolléier deng Verbindung.",
                ),
            );
            return false;
        } finally {
            busy = false;
        }
    }

    // A paper-cut landscape, drawn locally so unopened pages never call third parties.
    function scene(i, icons = "", secret = false) {
        const skies = [
            "#492351",
            "#603353",
            "#432445",
            "#713445",
            "#855066",
            "#284278",
            "#395377",
            "#713b5d",
            "#393366",
            "#61394b",
            "#26204c",
            "#2d4671",
            "#354773",
        ];
        const snow = i === 12,
            color = snow ? "#c5deed" : "#ffba94";
        let stars = "",
            trees = "",
            houses = "";
        for (let n = 1; n < 83; n++) {
            let x = (n * 139) % 600,
                y = (n * n * 43) % 204;
            stars +=
                '<circle class="spark" cx="' +
                x +
                '" cy="' +
                y +
                '" r="' +
                (n % 4 === 0 ? 1.7 : 0.8) +
                '" fill="#ffe2af" style="animation-delay:-' +
                (n % 7) +
                's"/>';
        }
        for (let n = 0; n < 27; n++) {
            let x = n * 23,
                y = 272 + Math.sin(n) * 13,
                h = 30 + ((n * 17) % 44);
            trees +=
                '<path d="M' +
                x +
                " " +
                y +
                "l14 -" +
                h +
                " 14 " +
                h +
                '" fill="#151c39"/>';
            houses +=
                '<g transform="translate(' +
                x +
                " " +
                (261 - h / 2) +
                ')"><path d="M0 49V0l12 -14 12 14v49" fill="#342446"/><path d="M5 8h4v8h-4zm10 0h4v8h-4z" fill="#ffca87"/></g>';
        }
        let landscape =
            '<path d="M0 234L120 128 207 196 303 151 400 202 505 127 600 186V320H0" fill="#563f64"/>';
        if (snow)
            landscape +=
                '<path d="M0 264L157 181 225 149 275 54 305 31 325 53 357 136 440 197 600 239V320H0" fill="#a2c2d7"/><path d="M95 246L225 149 275 54 305 31 276 109 301 88 260 182Z" fill="#fff1d8"/><path d="M305 31L325 53 357 136 440 197 554 233 359 213 330 173 310 184 296 134 319 140Z" fill="#48557a"/>';
        landscape +=
            '<path d="M0 160Q80 228 218 231T600 162V320H0" fill="#302c50"/>' +
            (i === 6 || i === 1 ? houses : trees) +
            '<path d="M0 257Q125 224 300 277Q445 233 600 257V320H0" fill="' +
            (snow ? "#d8e6ee" : "#16172f") +
            '"/>';
        if (i === 0 || i === 11)
            landscape +=
                '<path d="M215 279V154a85 85 0 0 1 170 0V279Z" fill="#201734" stroke="#deb37a" stroke-width="4"/><path d="M230 279V155a70 70 0 0 1 140 0V279Z" fill="#513051" stroke="#c29870"/><path d="M304 98L366 144V278H304" fill="#ffcf89"/><path d="M304 98L354 145V259L304 278" fill="#341d3b"/><circle cx="341" cy="197" r="5" fill="#ffd595"/>';
        if (i === 9 || i === 4 || i === 12)
            landscape +=
                '<g transform="translate(219 152)"><path d="M0 120V47L80 -9 160 47V120" fill="#553049"/><path d="M-12 54L80 -12 172 54" stroke="#fff1d8" stroke-width="11" fill="none"/><path d="M18 61h27v30H18zm98 0h27v30h-27zm-51 9h30v50H65z" fill="#ffc77b"/></g>';
        if (i === 10 || i === 2)
            landscape +=
                '<g transform="translate(165 180)"><path d="M5 45Q22 -75 190 -57Q290 -45 256 49Z" fill="#151224" stroke="#ebbf89"/><rect width="264" y="38" height="32" fill="#ffeacf"/>' +
                Array.from(
                    { length: 15 },
                    (_, j) =>
                        '<rect x="' +
                        (j * 17 + 10) +
                        '" y="38" width="7" height="20" fill="#261931"/>',
                ).join("") +
                "</g>";
        const iconsByChapter = [
            "✉",
            "🦊 🌹",
            "🎹",
            "🍕 🥦",
            "🦋 🌻",
            "🌹 🌪️ 🦊",
            "✈️",
            "👑",
            "🪞",
            "🌹 🐾 🦊",
            "✨",
            "🌹",
            "🎿",
        ];
        if (!icons)
            landscape +=
                '<text x="300" y="286" text-anchor="middle" font-size="44">' +
                iconsByChapter[i] +
                "</text>";
        if (i === 3 || i === 7 || i === 8)
            landscape +=
                '<path d="M5 38Q290 227 595 38" fill="none" stroke="#fdd393" stroke-width="2"/>' +
                Array.from(
                    { length: 13 },
                    (_, j) =>
                        '<circle cx="' +
                        (55 + j * 41) +
                        '" cy="' +
                        (137 - Math.pow(j - 6, 2) * 1.8) +
                        '" r="6" fill="#ffda96" class="spark"/>',
                ).join("");
        if (i === 5 || i === 10)
            landscape +=
                '<g stroke="#ffdaad" stroke-width="2" fill="none" class="orbit"><ellipse rx="115" ry="45"/><ellipse rx="45" ry="115"/><circle cx="-115" r="10" fill="#fea39d"/><circle cy="115" r="10" fill="#96e6ff"/>' +
                (i === 5 ? '<circle cx="115" r="10" fill="#fff5c3"/>' : "") +
                "</g>";
        if (snow)
            landscape +=
                '<g class="fall">' +
                stars +
                '</g><g class="train"><rect x="10" y="277" width="118" height="28" rx="8" fill="#ac333a"/>' +
                Array.from(
                    { length: 6 },
                    (_, n) =>
                        '<rect x="' +
                        (18 + n * 18) +
                        '" y="282" width="11" height="11" fill="#ffdc99"/>',
                ).join("") +
                "</g>";
        return (
            '<div class="scene"><svg viewBox="0 0 600 320" aria-hidden="true"><defs><linearGradient id="sky' +
            i +
            '" x2="0" y2="1"><stop stop-color="#131636"/><stop offset=".52" stop-color="' +
            skies[i] +
            '"/><stop offset="1" stop-color="' +
            color +
            '"/></linearGradient></defs><rect width="600" height="320" fill="url(#sky' +
            i +
            ')"/>' +
            stars +
            '<circle cx="423" cy="96" r="53" fill="' +
            color +
            '" opacity=".14"/><circle cx="423" cy="96" r="37" fill="#ffe8be"/>' +
            landscape +
            "</svg>" +
            icons +
            (secret && !icons && !state.found?.includes(i)
                ? '<button data-action="find" class="token secret" style="left:' +
                  (16 + ((i * 29) % 70)) +
                  "%;top:" +
                  (21 + ((i * 17) % 62)) +
                  '%">🥦</button>'
                : "") +
            "</div>"
        );
    }
    function token(a, v, x, y) {
        return (
            '<button data-action="' +
            a +
            '" class="token" style="left:' +
            x +
            "%;top:" +
            y +
            '%">' +
            esc(v) +
            "</button>"
        );
    }
    const immersive = book.chapters[0].games[0].kind === "scene";
    function cover() {
        if (immersive) {
            go(0);
            return;
        }
        show(
            '<p class="kicker">✧ ' +
                txt(book.title) +
                " ✧</p>" +
                heading(txt(book.chapters[0].title)) +
                scene(0, token("start", "💌", 49, 62)) +
                "<section>" +
                txt(book.chapters[0].games[0].prompt) +
                "<p>" +
                primary(
                    "start",
                    t("Break the seal|Siegel öffnen|Briser le sceau|Sigel opmaachen"),
                ) +
                "</p></section>",
            { start: () => go(0) },
            cover,
        );
    }
    const repeatArt = (n, draw) =>
        Array.from({ length: n }, (_, i) => draw(i)).join("");
    const dust = () =>
        repeatArt(
            69,
            (i) =>
                '<circle cx="' +
                ((i * 137) % 600) +
                '" cy="' +
                ((i * i * 73) % 288) +
                '" r="' +
                (i % 4 === 0 ? 1.55 : 0.8) +
                '" fill="#fff3cd" opacity=".8"/>',
        );
    function panorama(id) {
        const fir = (x, y, k) =>
            '<g transform="translate(' +
            x +
            " " +
            y +
            ") scale(" +
            k +
            ')"><path fill="#132540" d="M-19 0 -7 -19 -15 -19 -5 -38 -11 -38 0 -66 11 -38 5 -38 15 -19 7 -19 19 0Z"/><path fill="#aec8e4" d="M-11 -38 0 -66 7 -48 1 -52 -3 -42ZM-15 -19 -5 -38 0 -40 -6 -24Z"/></g>';
        const trees = repeatArt(33, (i) =>
            fir(
                i * 21 - 25,
                308 - 33 * Math.cos(i * 0.29),
                0.43 + ((i * 19) % 14) / 22,
            ),
        );
        const lodge = (x, y, k) =>
            '<g transform="translate(' +
            x +
            " " +
            y +
            ") scale(" +
            k +
            ')"><path fill="#512f46" d="M-30 0V-38L0 -64 30 -38V0Z"/><path fill="#18243d" d="M30 0H82V-39H30Z"/><path fill="#a2c2e0" d="M0 -64H51L91 -34H36Z"/><path d="M-37 -34 0 -64 36 -34H91" fill="none" stroke="#fff4e6" stroke-width="6"/><path fill="#ffc37e" d="M-19 -28h10v13h-10zm30 0h9v13h-9zm32 1h9v12h-9zm18 0h9v12h-9zM-5 -45h10v9H-5z"/></g>';
        return `<svg class="journey-view" viewBox="0 0 600 400" aria-hidden="true">
        <defs>
        <linearGradient id="tw${id}" x2="0" y2="1"><stop stop-color="#081539"/><stop offset=".52" stop-color="#715990"/><stop offset=".81" stop-color="#ffab89"/></linearGradient>
        <radialGradient id="sun${id}"><stop stop-color="#fff5c3"/><stop offset=".33" stop-color="#ffae7a" stop-opacity=".85"/><stop offset="1" stop-color="#ff905f" stop-opacity="0"/></radialGradient>
        </defs><rect width="600" height="400" fill="url(#tw${id})"/>${dust()}
        <g class="sunrise"><circle cx="388" cy="134" r="196" fill="url(#sun${id})"/><circle cx="388" cy="134" r="43" fill="#fff4ca"/></g>
        <path fill="#9d87a8" d="M0 123 71 206 148 161 209 206 357 215 435 166 468 184 529 119 600 199V340H0Z"/>
        <g class="summit"><path fill="#dedafa" d="M20 276 154 204 222 157 291 59 317 49 314 77 342 118 357 164 383 196 510 276Z"/>
        <path fill="#635d88" d="M317 49 314 77 342 118 357 164 383 196 510 276H201L280 173 299 133 291 133 302 95 298 89Z"/>
        <path fill="#fff1df" d="M154 204 222 157 291 59 317 49 286 81 265 133 256 124 231 167 215 173 196 199Z"/>
        <path fill="#aaa0c4" d="M317 49 314 77 342 118 328 109 343 159 323 132 310 83ZM293 89 265 157 226 189 252 153Z"/>
        <path fill="#383f6b" d="M296 141 279 209 307 184 323 205 368 249 228 240Z"/></g>
        <path fill="#30456b" d="M0 179Q117 249 246 252T600 158V355H0Z"/>
        <path fill="#c0d3ec" d="M0 230Q245 313 600 205V400H0Z"/>
        <g class="village">${trees}${lodge(140, 278, 0.65)}${lodge(212, 289, 0.83)}${lodge(426, 268, 0.58)}${lodge(380, 287, 0.74)}</g>
        <path fill="#2a3c61" d="M0 329H600V400H0Z"/>
        ${repeatArt(8, (i) => '<path transform="translate(' + i * 76 + ' 0)" fill="#9baece" d="M6 410V383a32 32 0 0 1 64 0V410Z"/>')}
        <path stroke="#fff1ed" stroke-width="6" d="M0 329H600"/>
        <g class="express"><path fill="#b33347" d="M0 324v-28h131q18 0 25 28Z"/><path stroke="#f8ccb1" stroke-width="3" d="M0 318h151"/><path stroke="#f7e4dc" stroke-width="5" d="M0 295h134"/>
        ${repeatArt(9, (i) => '<rect x="' + (6 + i * 16) + '" y="301" width="11" height="11" rx="2" fill="#ffdd86"/>')}
        <path stroke="#372343" stroke-width="4" d="M64 296v27m49 -27v27"/></g>
        <g class="banks">${fir(2, 384, 2.4)}${fir(59, 405, 1.42)}${fir(555, 393, 1.6)}${fir(602, 400, 2.6)}<path fill="#132540" d="M0 351Q295 447 600 341V400H0Z"/></g>
        <g class="flurry">${repeatArt(64, (i) => '<circle cx="' + ((i * 137) % 600) + '" cy="' + (((i * i * 43) % 452) - 57) + '" r="' + (1 + (i % 3) * 0.45) + '" fill="#fff9f4"/>')}</g></svg>`;
    }
    function skyMap() {
        const points = [
            [50, 25],
            [34, 12],
            [17, 17],
            [10, 36],
            [16, 57],
            [32, 75],
            [50, 90],
            [68, 75],
            [84, 57],
            [90, 36],
            [83, 17],
            [66, 12],
            [50, 46],
        ];
        const route = points.slice(0, 12).map(([x, y]) => x * 6 + "," + y * 4.8);
        route.push(route[0]);
        const path = (n, cls) =>
            '<polyline class="' +
            cls +
            '" points="' +
            route.slice(0, n).join(" ") +
            '"/>';
        return (
            '<div class="starpath"><svg aria-hidden="true" viewBox="0 0 600 480">' +
            dust() +
            path(13, "ghost") +
            path(done(), "traced") +
            "</svg>" +
            points
                .map(([x, y], i) => {
                    const chapter = book.chapters[i],
                        available = chapter && (book.preview || i <= done());
                    return (
                        '<button style="left:' +
                        x +
                        "%;top:" +
                        y +
                        '%" ' +
                        (available
                            ? 'data-action="c' +
                              i +
                              '" aria-label="' +
                              (i + 1) +
                              " · " +
                              txt(chapter.title) +
                              '"'
                            : "disabled") +
                        ' class="' +
                        (i < done() ? "alight" : i === done() ? "now" : "") +
                        '">' +
                        (i === 12 ? "♡" : i + 1) +
                        "</button>"
                    );
                })
                .join("") +
            "</div>"
        );
    }
    const frequency = (i) => 261.63 * 2 ** ([0, 2, 4, 7, 9, 12][i % 6] / 12);
    // Keep the reader's notes playable in the script-free offline book.
    async function musicBox() {
        if (!immersive || !state.tune || !/^[0-4]{1,16}$/.test(state.tune)) return "";
        const rate = 16000,
            spacing = Math.round(0.34 * rate);
        const samples = (state.tune.length - 1) * spacing + rate;
        const wav = new DataView(new ArrayBuffer(44 + samples * 2));
        const tag = (at, value) =>
            [...value].forEach((letter, j) =>
                wav.setUint8(at + j, letter.charCodeAt(0)),
            );
        const long = (at, value) => wav.setUint32(at, value, true);
        const short = (at, value) => wav.setUint16(at, value, true);
        tag(0, "RIFF");
        long(4, 36 + samples * 2);
        tag(8, "WAVEfmt ");
        long(16, 16);
        short(20, 1);
        short(22, 1);
        long(24, rate);
        long(28, rate * 2);
        short(32, 2);
        short(34, 16);
        tag(36, "data");
        long(40, samples * 2);
        [...state.tune].forEach((n, j) => {
            for (let s = 0; s < rate; s++) {
                const time = s / rate,
                    angle = 2 * Math.PI * frequency(Number(n)) * time,
                    offset = 44 + 2 * (j * spacing + s);
                const note =
                    (Math.sin(angle) + 0.25 * Math.sin(2 * angle)) *
                    Math.min(1, time * 150) *
                    Math.exp(-5 * time);
                wav.setInt16(
                    offset,
                    wav.getInt16(offset, true) + Math.round(14500 * note),
                    true,
                );
            }
        });
        const uri = await new Promise((ok, fail) => {
            const reader = new FileReader();
            reader.onload = () => ok(reader.result);
            reader.onerror = fail;
            reader.readAsDataURL(new Blob([wav.buffer], { type: "audio/wav" }));
        });
        return '<audio controls preload="none" src="' + uri + '"></audio>';
    }
    function reprise() {
        const score = state.tune || "0243120";
        if (!/^[0-4]{1,16}$/.test(score)) return;
        const key = root.querySelector('[data-action="reprise"]');
        if (key) key.disabled = true;
        [...score].forEach((v, i) => {
            const play = () => tone(Number(v));
            if (i === 0) play();
            else delay(play, i * 340);
        });
        delay(() => {
            if (key) key.disabled = false;
        }, score.length * 340);
    }
    const replayTune = () =>
        btn(
            "reprise",
            "♫ " +
                t(
                    "Play our melody|Unsere Melodie spielen|Jouer notre mélodie|Eis Melodie spillen",
                ),
            "score",
        );
    function pocket() {
        const fav = state.favorite;
        const card = fav && book.chapters[fav[0]]?.games[fav[1]];
        const dish = state.toppings?.includes("1");
        return (
            '<div class="pocket">' +
            (card?.kind === "postcard"
                ? "<p>♡ " +
                  t("In your pocket|In deiner Tasche|Dans ta poche|An denger Täsch") +
                  " · " +
                  esc(card.items) +
                  "</p>"
                : "") +
            (state.toppings
                ? "<p>" +
                  (dish
                      ? t(
                            "You packed the broccoli too, didn’t you?|Du hast doch auch den Brokkoli eingepackt, oder?|Tu as pris le brocoli aussi, avoue !|Du hues de Brokkoli och agepaakt, oder?",
                        )
                      : t(
                            "Dinner for two. You’re in charge of the pizza.|Abendessen zu zweit. Du bestimmst die Pizza.|Dîner en tête-à-tête. Tu choisis la pizza.|Iesse fir zwee. Du wiels d’Pizza.",
                        )) +
                  "</p>"
                : "") +
            "</div>"
        );
    }
    function passCard(g) {
        return (
            '<div class="alpine"><div class="pass-head"><span>✦ ' +
            esc(g.items) +
            "</span><span>02 ♡</span></div>" +
            panorama("pass") +
            '<div class="pass-body"><h2>' +
            esc(g.answer).replaceAll("{name}", () => esc(state.nickname || "♥")) +
            "</h2><p>" +
            txt(g.prompt) +
            "</p>" +
            pocket() +
            "</div></div>"
        );
    }
    function map() {
        const handlers = {};
        let rows = "";
        for (let i = 0; i < 13; i++) {
            const c = book.chapters[i],
                available = c && (book.preview || i <= done());
            const label = available ? txt(c.title) : "•••";
            rows +=
                "<button " +
                (available ? 'data-action="c' + i + '"' : "disabled") +
                "><small>" +
                String(i + 1).padStart(2, "0") +
                "</small>" +
                label +
                "<span>" +
                (i < done() ? "✓" : available ? "→" : "◇") +
                "</span></button>";
            if (available) handlers["c" + i] = () => go(i);
        }
        if (offline)
            handlers.reset = () => {
                if (
                    confirm(
                        t(
                            "Reset preview?|Vorschau zurücksetzen?|Réinitialiser ?|Zerécksetzen?",
                        ),
                    )
                ) {
                    state = {};
                    try {
                        localStorage.removeItem(book.cacheKey);
                    } catch {}
                    cover();
                }
            };
        show(
            heading(txt(book.title)) +
                (immersive ? skyMap() : "") +
                '<progress max="13" value="' +
                done() +
                '"></progress><p>🌹 × ' +
                done() +
                "　 🥦 × " +
                (state.found || []).length +
                "　 ❄ × " +
                Math.min(done(), 12) +
                '</p><div class="trail">' +
                rows +
                "</div><section>" +
                book.chapters
                    .map((c, i) =>
                        solved(i) === c.games.length
                            ? "<p>🏅 " + txt(c.badge) + "</p>"
                            : "",
                    )
                    .join("") +
                (done() >= 13 || book.preview ? primary("book", bookLabel()) : "") +
                "</section>" +
                (offline
                    ? btn(
                          "reset",
                          t(
                              "Reset preview|Vorschau zurücksetzen|Réinitialiser|Zerécksetzen",
                          ),
                      )
                    : ""),
            handlers,
            map,
        );
    }
    function go(i, replay = false) {
        index = i;
        step = replay ? 0 : solved(i);
        if (!ch()) {
            location.reload();
            return;
        }
        game();
    }
    function shuffle(a) {
        const b = [...a];
        for (let j = b.length - 1; j > 0; j--) {
            const k = Math.floor(Math.random() * (j + 1));
            [b[j], b[k]] = [b[k], b[j]];
        }
        return b;
    }
    // Each interlude owns its transient state. Only the completed page is saved.
    function interlude(g, win, handlers) {
        const mode = g.items;
        const line = (i) => txt(g.lines[i]);
        const label = (i) => txt(g.labels[i]);
        let html = "",
            init = () => {},
            completed = false;
        const node = (selector) => root.querySelector(selector);
        const say = (i) => {
            node(".caption").innerHTML = line(i);
        };
        const unlock = () => {
            if (completed) return;
            completed = true;
            node(".forward").hidden = false;
            node(".bypass").hidden = true;
        };
        let sequence = "";
        handlers.advance = () => {
            if (mode === "pizza")
                sequence = [...root.querySelectorAll(".ingredient")]
                    .map((b, i) =>
                        b.getAttribute("aria-pressed") === "true" ? String(i) : "",
                    )
                    .join("");
            win(sequence);
        };
        const numbered = (n, fn) => Array.from({ length: n }, (_, i) => fn(i)).join("");
        const control = (i, body, handler, cls = "") => {
            handlers["do" + i] = handler;
            return btn("do" + i, body, cls);
        };
        if (mode === "seal") {
            html = control(
                0,
                "<span>✦</span><em>" + label(0) + "</em>",
                () => {
                    node(".wax").classList.add("broken");
                    say(0);
                    unlock();
                },
                "wax",
            );
        } else if (mode === "chat") {
            let turn = 0;
            html =
                '<div class="conversation"><p>' +
                line(0) +
                "</p></div>" +
                control(
                    0,
                    label(0),
                    () => {
                        if (turn >= 2) return;
                        const thread = node(".conversation"),
                            reply = node(".bubble");
                        thread.insertAdjacentHTML(
                            "beforeend",
                            '<p class="mine">' +
                                label(turn) +
                                "</p><p>" +
                                line(++turn) +
                                "</p>",
                        );
                        if (turn === 2) {
                            reply.hidden = true;
                            unlock();
                        } else reply.innerHTML = label(turn);
                    },
                    "bubble",
                );
        } else if (mode === "piano") {
            const notes = [0, 2, 4, 3, 1, 2, 0];
            let played = 0;
            html =
                '<div class="staff" aria-hidden="true">' +
                numbered(notes.length, () => "<i>♪</i>") +
                '</div><div class="keys">' +
                numbered(5, (i) =>
                    control(
                        i,
                        String(i + 1),
                        () => {
                            tone(i);
                            sequence = (sequence + i).slice(-16);
                            if (completed)
                                node(".improv").textContent = [...sequence]
                                    .map((n) => Number(n) + 1)
                                    .join(" · ");
                            if (completed || notes[played] !== i) return;
                            node(".staff").children[played].classList.add("sung");
                            node(".keys").children[i].classList.remove("cue");
                            played++;
                            if (played === 3) say(0);
                            if (played === notes.length) {
                                say(1);
                                node(".keys").insertAdjacentHTML(
                                    "afterend",
                                    '<p class="improv">' +
                                        t(
                                            "Add your own ending. I’ll remember these notes.|Spiel dein eigenes Ende. Ich merke mir die Töne.|Ajoute ta propre fin. Je retiendrai ces notes.|Spill däin eegent Enn. Ech behalen dës Téin.",
                                        ) +
                                        "</p>",
                                );
                                unlock();
                            } else
                                node(".keys").children[notes[played]].classList.add(
                                    "cue",
                                );
                        },
                        i === 0 ? "cue" : "",
                    ),
                ) +
                "</div>";
        } else if (mode === "pizza") {
            const ingredients = ["🍅", "🥦", "🧀", "🍄", "🫒"];
            html =
                '<div class="pie"></div>' +
                ingredients
                    .map((v, i) =>
                        control(
                            i,
                            v,
                            () => {
                                const b = node('[data-action="do' + i + '"]');
                                const on = b.getAttribute("aria-pressed") !== "true";
                                b.setAttribute("aria-pressed", String(on));
                                const pie = node(".pie");
                                if (on)
                                    pie.insertAdjacentHTML(
                                        "beforeend",
                                        numbered(
                                            4,
                                            (j) =>
                                                '<span class="top' +
                                                i +
                                                '" style="transform:rotate(' +
                                                (i * 53 + j * 90) +
                                                "deg) translateY(" +
                                                (i % 2 ? 70 : 38) +
                                                'px)">' +
                                                v +
                                                "</span>",
                                        ),
                                    );
                                else
                                    pie.querySelectorAll(".top" + i).forEach((n) =>
                                        n.remove(),
                                    );
                                say(pie.querySelector(".top1") ? 1 : 0);
                                if (pie.childElementCount) unlock();
                                else {
                                    completed = false;
                                    node(".forward").hidden = true;
                                    node(".bypass").hidden = false;
                                }
                            },
                            "ingredient",
                        ),
                    )
                    .join("");
        } else if (mode === "windows") {
            let lights = 0;
            html =
                '<div class="cottage">' +
                numbered(3, (i) =>
                    control(i, "<span>" + label(i) + "</span>", () => {
                        const w = node(".cottage").children[i];
                        if (w.classList.contains("on")) return;
                        w.classList.add("on");
                        w.setAttribute("aria-pressed", "true");
                        say(i);
                        tone(lights * 2);
                        if (++lights === 3) unlock();
                    }),
                ) +
                "</div>";
        } else if (mode === "orbit") {
            const angles = [120, 240, 180];
            html =
                '<div class="dial"><b>✧</b>' +
                numbered(
                    3,
                    (i) =>
                        '<i style="--d:' +
                        (94 - i * 26) +
                        "%;transform:rotate(" +
                        angles[i] +
                        'deg)"></i>',
                ) +
                "</div>" +
                numbered(3, (i) =>
                    control(
                        i,
                        label(i),
                        () => {
                            if (!angles[i]) return;
                            angles[i] = (angles[i] + 60) % 360;
                            node(".dial").children[i + 1].style.transform =
                                "rotate(" + angles[i] + "deg)";
                            tone(i * 2);
                            if (!angles[i]) {
                                node('[data-action="do' + i + '"]').disabled = true;
                                say(0);
                            }
                            if (angles.every((x) => !x)) {
                                say(1);
                                unlock();
                            }
                        },
                        "turn",
                    ),
                );
        } else if (mode === "mirror" || mode === "ice") {
            html =
                '<div class="looking"><em>' +
                line(0) +
                '</em><canvas width="360" height="360" aria-hidden="true"></canvas></div>' +
                control(0, label(0), clearGlass);
            function clearGlass() {
                node(".looking canvas").hidden = true;
                say(1);
                unlock();
            }
            init = () => {
                const c = node(".looking canvas"),
                    ctx = c.getContext("2d");
                const mist = ctx.createLinearGradient(0, 0, 320, 350);
                mist.addColorStop(0, "#a9c5e1");
                mist.addColorStop(0.45, "#faf5f3");
                mist.addColorStop(1, "#86a1c9");
                ctx.fillStyle = mist;
                ctx.fillRect(0, 0, 360, 360);
                ctx.fillStyle = "#ffffff95";
                for (let i = 0; i < 190; i++) {
                    ctx.beginPath();
                    ctx.arc(
                        Math.random() * 360,
                        Math.random() * 360,
                        Math.random() * 4,
                        0,
                        Math.PI * 2,
                    );
                    ctx.fill();
                }
                ctx.globalCompositeOperation = "destination-out";
                const cleared = new Set();
                function wipe(e) {
                    const r = c.getBoundingClientRect(),
                        x = (360 * (e.clientX - r.left)) / r.width,
                        y = (360 * (e.clientY - r.top)) / r.height;
                    if (Math.hypot(x - 180, y - 180) > 180) return;
                    ctx.beginPath();
                    ctx.arc(x, y, 47, 0, Math.PI * 2);
                    ctx.fill();
                    cleared.add(Math.floor(x / 50) + 8 * Math.floor(y / 50));
                    if (cleared.size >= 10) clearGlass();
                }
                c.onpointerdown = (e) => {
                    c.setPointerCapture(e.pointerId);
                    wipe(e);
                };
                c.onpointermove = (e) => {
                    if (c.hasPointerCapture(e.pointerId)) wipe(e);
                };
            };
        } else if (mode === "rail") {
            html =
                '<div class="vista">' +
                panorama("trip") +
                '</div><input type="range" min="0" max="100" value="0" aria-label="' +
                label(0) +
                '"><div>' +
                label(0) +
                "</div>" +
                replayTune() +
                pocket();
            handlers.reprise = reprise;
            init = () => {
                const slider = node(".rail input");
                slider.oninput = () => {
                    const n = Number(slider.value);
                    const move = (selector, x, y = 0) =>
                        (node(".vista " + selector).style.transform =
                            "translate(" + x + "px," + y + "px)");
                    move(".express", n * 4.12 + 16);
                    move(".village", 20 - n * 0.4);
                    move(".summit", 7 - n * 0.07);
                    move(".sunrise", 0, 122 - n * 1.22);
                    node(".vista").style.filter =
                        "brightness(" + (0.54 + n / 180) + ")";
                    say(n < 40 ? 0 : n < 85 ? 1 : 2);
                    if (n === 100) {
                        slider.disabled = true;
                        unlock();
                    }
                };
                slider.oninput();
            };
        }
        show(
            '<div class="moment ' +
                esc(mode) +
                '"><small>✦ ' +
                (index === 0 ? txt(book.title) : index + 1 + " / 13") +
                "</small>" +
                heading(txt(ch().title)) +
                (mode === "seal"
                    ? '<svg class="opening" viewBox="0 0 600 260" aria-hidden="true">' +
                      dust() +
                      '<circle cx="300" cy="106" r="95" fill="#ffdda5" opacity=".045"/><circle cx="300" cy="106" r="69" fill="#ffdda5" opacity=".09"/><circle cx="300" cy="106" r="45" fill="#ffe5b5"/><path fill="#655078" d="M0 128 66 155 125 119 245 184 380 147 420 166 526 84 600 136V260H0Z"/><path fill="#372849" d="M0 112 117 154 175 148 322 215 435 167 551 155 600 105V260H0Z"/>' +
                      repeatArt(
                          57,
                          (i) =>
                              '<path transform="translate(' +
                              i * 11 +
                              " " +
                              (226 - 43 * Math.cos(i * 0.11)) +
                              ") scale(" +
                              (0.36 + ((i * 19) % 14) / 18) +
                              ')" fill="#14132b" d="M-19 42V0L-9 -21H-15L-6 -38H-11L0 -66 11 -38H6L15 -21H9L19 0V42Z"/>',
                      ) +
                      '<path d="M0 179Q300 339 600 174V265H0Z" fill="#14132b"/></svg>'
                    : "") +
                '<p class="directions">' +
                txt(g.prompt) +
                "</p>" +
                html +
                '<p class="caption" role="status"></p><div class="forward" hidden>' +
                primary("advance", txt(g.hint) + " →") +
                "</div>" +
                '<div class="bypass">' +
                btn(
                    "advance",
                    t(
                        "Skip this scene|Szene überspringen|Passer cette scène|Zeen iwwersprangen",
                    ),
                ) +
                "</div></div>",
            handlers,
            game,
        );
        init();
    }
    function game() {
        const g = ch().games[step];
        if (!g) {
            letter();
            return;
        }
        const items = g.items.trim().split(/\s+/),
            kind = g.kind,
            level = Math.min(8, 3 + Math.floor(index / 2)),
            answer = g.answer;
        let hints = 0,
            finished = false;
        const handlers = {
            find: async () => {
                if (await save("find")) {
                    root.querySelector(".secret")?.remove();
                    notice("🥦 +1");
                }
            },
        };
        async function win(name = "") {
            if (finished) return;
            finished = true;
            if (!(await save("solve", name))) {
                finished = false;
                game();
                return;
            }
            if (immersive) {
                step++;
                game();
                return;
            }
            gameArea.innerHTML =
                "<h2>✧ " +
                t("Beautifully done!|Geschafft!|Bravo !|Gepackt!") +
                "</h2>" +
                primary("next", next());
            actions.next = () => {
                step++;
                game();
            };
            root.querySelector("#help").hidden = true;
            gameArea.querySelector("button").focus();
        }
        if (kind === "scene") {
            interlude(g, win, handlers);
            return;
        }
        const choices = (a) => a.map((v, i) => btn("p" + i, esc(v))).join("");
        let area = "",
            icons = "",
            setup = () => {};
        if (kind === "postcard") {
            const stops = ch().games.filter((item) => item.kind === "postcard");
            const stamps =
                stops.length > 1
                    ? '<div class="stamps">' +
                      stops
                          .map(
                              (item) =>
                                  "<i>" +
                                  (ch().games.indexOf(item) <= step
                                      ? esc(item.answer.slice(0, 1))
                                      : "·") +
                                  "</i>",
                          )
                          .join("") +
                      "</div>"
                    : "";
            area =
                stamps +
                card(g) +
                primary(
                    "collect",
                    t("Keep this card|Karte sammeln|Garder la carte|Kaart behalen"),
                );
            if (immersive && stops.length > 1) {
                area += btn(
                    "pin",
                    "♡ " +
                        t(
                            "Take this one with me|Diese nehme ich mit|J’emporte celle-ci|Déi huelen ech mat",
                        ),
                );
                handlers.pin = () => win("pin");
            }
            if (immersive && index === 12) {
                area =
                    passCard(g) +
                    replayTune() +
                    primary(
                        "collect",
                        t(
                            "Keep my ticket|Ticket behalten|Garder mon billet|Mäin Ticket behalen",
                        ),
                    );
                handlers.reprise = reprise;
            }
            handlers.collect = () => win();
        } else if (kind === "pick" || kind === "nickname" || kind === "word") {
            if (kind !== "word") {
                area = choices(items);
                items.forEach(
                    (v, i) =>
                        (handlers["p" + i] = () =>
                            kind === "nickname"
                                ? win(v)
                                : v === answer
                                  ? win()
                                  : notice(again())),
                );
            }
            if (kind !== "pick") {
                area +=
                    '<form><input aria-label="' +
                    t("Answer|Antwort|Réponse|Äntwert") +
                    '" required maxlength="32" autocomplete="off" placeholder="' +
                    (kind === "word"
                        ? "…"
                        : t("Your choice|Freie Wahl|Ton choix|Däi Choix")) +
                    '"><button class="primary">' +
                    next() +
                    "</button></form>";
                setup = () =>
                    (gameArea.querySelector("form").onsubmit = (e) => {
                        e.preventDefault();
                        if (busy) return;
                        const v = e.target.querySelector("input").value.trim();
                        if (
                            v &&
                            (kind === "nickname" ||
                                answer
                                    .split("/")
                                    .some((a) => a.toLowerCase() === v.toLowerCase()))
                        )
                            win(kind === "nickname" ? v : "");
                        else notice(again());
                    });
            }
        } else if (kind === "hunt" || kind === "catch") {
            let hits = 0,
                goal = kind === "catch" ? level : 1;
            shuffle(items).forEach((v, i) => {
                icons += token(
                    "p" + i,
                    v,
                    14 + (i % 4) * 24,
                    28 + Math.floor(i / 4) * 24,
                );
                handlers["p" + i] = () => {
                    if (finished) return;
                    if (v !== answer) {
                        notice(again());
                        return;
                    }
                    if (++hits >= goal) {
                        win();
                        return;
                    }
                    const nodes = [...root.querySelectorAll(".token:not(.secret)")],
                        m = nodes[i],
                        n = nodes[(i + hits * 3) % nodes.length];
                    [m.style.cssText, n.style.cssText] = [
                        n.style.cssText,
                        m.style.cssText,
                    ];
                    gameArea.textContent = hits + " / " + goal;
                };
            });
            area = esc(answer) + " × " + goal;
        } else if (kind === "pairs") {
            const deck = shuffle([...items, ...items]);
            let open = null,
                count = 0,
                wait = false;
            area = '<div class="grid">' + choices(deck.map(() => "✦")) + "</div>";
            deck.forEach(
                (v, i) =>
                    (handlers["p" + i] = () => {
                        const b = button(i);
                        if (wait || b.disabled || open === i) return;
                        b.textContent = v;
                        if (open === null) {
                            open = i;
                            return;
                        }
                        const a = button(open);
                        if (deck[open] === v) {
                            a.disabled = b.disabled = true;
                            if (++count === items.length) win();
                        } else {
                            wait = true;
                            delay(() => {
                                a.textContent = b.textContent = "✦";
                                wait = false;
                            }, 850);
                        }
                        open = null;
                    }),
            );
        } else if (kind === "tiles") {
            const size = items.length === 9 ? 3 : 2;
            let order = shuffle(items),
                first = null;
            if (order.join() == items.join()) order.reverse();
            area =
                "<p>" +
                items.map(esc).join("　") +
                '</p><div class="grid" style="--cols:' +
                size +
                '">' +
                choices(order) +
                "</div>";
            order.forEach(
                (_, i) =>
                    (handlers["p" + i] = () => {
                        if (first === null) {
                            first = i;
                            button(i).classList.add("lit");
                            return;
                        }
                        [order[i], order[first]] = [order[first], order[i]];
                        button(first).classList.remove("lit");
                        first = null;
                        order.forEach((v, j) => (button(j).textContent = v));
                        if (order.join() === items.join()) win();
                    }),
            );
        } else if (kind === "echo" || kind === "order" || kind === "pack") {
            const seq =
                kind === "echo"
                    ? Array.from(
                          { length: level },
                          () => items[Math.floor(Math.random() * items.length)],
                      )
                    : answer.split(",");
            let pos = 0,
                playing = false,
                remaining = [...seq];
            area =
                '<p id="picked"></p>' +
                choices(items) +
                (kind === "echo"
                    ? "<p>" +
                      btn("listen", "▶ " + t("Listen|Hören|Écouter|Lauschteren")) +
                      "</p>"
                    : "");
            handlers.listen = () => {
                if (playing) return;
                pos = 0;
                playing = true;
                root.querySelector("#picked").textContent = "";
                seq.forEach((v, i) =>
                    delay(() => {
                        if (finished) return;
                        const b = button(items.indexOf(v));
                        b.classList.add("lit");
                        tone(items.indexOf(v));
                        delay(() => b.classList.remove("lit"), 420);
                    }, i * 740),
                );
                delay(() => (playing = false), seq.length * 740);
            };
            items.forEach(
                (v, i) =>
                    (handlers["p" + i] = () => {
                        if (playing || finished) return;
                        const good =
                            kind === "pack" ? remaining.includes(v) : seq[pos] === v;
                        if (!good) {
                            notice(again());
                            pos = 0;
                            remaining = [...seq];
                            root.querySelector("#picked").textContent = "";
                            return;
                        }
                        if (kind === "echo") tone(i);
                        remaining.splice(remaining.indexOf(v), 1);
                        root.querySelector("#picked").textContent += v + " ";
                        if (++pos === seq.length) win();
                    }),
            );
        } else if (kind === "reel") {
            area =
                primary(
                    "play",
                    "▶ " + t("Start the reel|Film starten|Voir le film|Film starten"),
                ) +
                " " +
                btn("end", next());
            handlers.end = () => win();
            handlers.play = () => {
                if (gameArea.querySelector("progress")) return;
                const frames = book.chapters
                    .slice(0, index)
                    .flatMap((c, i) =>
                        [0, 1, 2]
                            .filter((s) => has(i, s) || s === 0)
                            .map((s) => [i, s]),
                    );
                gameArea.innerHTML =
                    '<div id="frame"></div><progress max="184" value="0"></progress>' +
                    btn("end", next());
                const start = Date.now();
                let last = -1;
                function tick() {
                    if (finished) return;
                    const elapsed = (Date.now() - start) / 1000;
                    if (elapsed >= 184) {
                        win();
                        return;
                    }
                    const n = Math.floor((frames.length * elapsed) / 184);
                    gameArea.querySelector("progress").value = elapsed;
                    if (last !== n) {
                        last = n;
                        const [i, s] = frames[n];
                        gameArea.querySelector("#frame").innerHTML =
                            (has(i, s) ? photo(i, s) : scene(i)) +
                            "<p>" +
                            txt(book.chapters[i].title) +
                            "</p>";
                    }
                    delay(tick, 400);
                }
                tick();
            };
            if (/^https:\/\/music\.youtube\.com\/watch\?v=[a-zA-Z0-9_-]+$/.test(answer))
                area +=
                    '<p><a rel="noopener noreferrer" target="_blank" href="' +
                    esc(answer) +
                    '">♫ YouTube Music ↗</a></p>';
        }
        function button(i) {
            return root.querySelector('[data-action="p' + i + '"]');
        }
        handlers.skip = () => win();
        handlers.hint = () => {
            const help = root.querySelector("#clue");
            hints++;
            help.textContent =
                hints === 1
                    ? t(g.hint)
                    : hints === 2
                      ? t(instructions[kind])
                      : kind === "word"
                        ? answer.split("/")[0]
                        : ["order", "pack", "pick"].includes(kind)
                          ? answer
                          : t(
                                "A little help? I’ll open the door.|Ich öffne dir die Tür.|Je t’ouvre la porte.|Ech maachen dir d’Dier op.",
                            );
            if (hints === 3) {
                root.querySelector('[data-action="hint"]').hidden = true;
                root.querySelector("#skip").hidden = false;
            }
        };
        show(
            "<small>✦ " +
                (index + 1) +
                " / 13　·　" +
                (step + 1) +
                " / " +
                ch().games.length +
                "</small>" +
                heading(txt(ch().title)) +
                (kind === "reel" || (immersive && kind === "postcard")
                    ? ""
                    : scene(index, icons, true)) +
                (kind === "postcard" && immersive && index === 12
                    ? '<section class="terminal">'
                    : "<section>") +
                (kind === "postcard" ? "" : "<h2>" + txt(g.prompt) + "</h2>") +
                "<p>" +
                t(instructions[kind]) +
                '</p><div id="game" aria-live="polite">' +
                area +
                '</div></section><div id="help">' +
                (kind === "nickname" || kind === "postcard" || kind === "reel"
                    ? ""
                    : btn("hint", "✧ " + t("Hint|Hinweis|Indice|Tipp"))) +
                '<p id="clue" role="status"></p><span hidden id="skip">' +
                btn("skip", next()) +
                "</span></div>",
            handlers,
            game,
        );
        const gameArea = root.querySelector("#game");
        setup();
    }
    let sound;
    function tone(i) {
        try {
            sound ??= new AudioContext();
            const o = sound.createOscillator(),
                v = sound.createGain();
            o.frequency.value = frequency(i);
            const harmonic = sound.createOscillator(),
                quiet = sound.createGain();
            harmonic.frequency.value = frequency(i) * 2;
            quiet.gain.value = 0.25;
            harmonic.connect(quiet);
            quiet.connect(v);
            harmonic.start();
            harmonic.stop(sound.currentTime + 1);
            o.connect(v);
            v.connect(sound.destination);
            v.gain.setValueAtTime(0, sound.currentTime);
            v.gain.linearRampToValueAtTime(0.14, sound.currentTime + 0.007);
            v.gain.exponentialRampToValueAtTime(0.001, sound.currentTime + 1);
            o.start();
            o.stop(sound.currentTime + 1);
        } catch {}
    }
    const instructions = {
        postcard: "✧|✧|✧|✧",
        pick: "Choose one.|Wähle eins.|Choisis une réponse.|Wiel eng Äntwert.",
        nickname:
            "Choose or write your own.|Wähle oder erfinde einen Namen.|Choisis ou invente un nom.|Wiel oder erfann en Numm.",
        word: "Type the secret word.|Gib das Geheimwort ein.|Écris le mot secret.|Gëff d’Geheimwuert an.",
        hunt: "Find the symbol in the scene.|Finde das Symbol im Bild.|Trouve le symbole dans la scène.|Fann d’Symbol am Bild.",
        catch: "Follow the moving symbol and tap it again.|Folge dem Symbol und tippe erneut.|Suis le symbole et touche-le à nouveau.|Folleg dem Symbol an tipps nach eng Kéier.",
        pairs: "Turn over two at a time to find the pairs.|Decke je zwei auf und finde die Paare.|Retourne deux cartes et trouve les paires.|Dréi zwou Kaarten ëm a fann d’Koppelen.",
        tiles: "Tap two tiles to swap. Match the row above.|Tausche je zwei Felder nach der Vorlage.|Échange deux cases pour reproduire le modèle.|Tausch zwou Këschte fir d’Rei nozemaachen.",
        order: "Tap in order. A mistake restarts the sequence.|Tippe der Reihe nach. Ein Fehler startet neu.|Touche dans l’ordre. Une erreur remet à zéro.|Tipps an der Reiefolleg. Bei engem Feeler geet et vu vir un.",
        pack: "Pick everything that belongs. A wrong pick empties your bag.|Pack alles Passende ein. Ein Fehler leert die Tasche.|Choisis les bons objets. Une erreur vide le sac.|Wiel wat passt. E Feeler mécht d’Täsch eidel.",
        echo: "Press play. Repeat the glowing sequence.|Drücke Start. Wiederhole die leuchtende Folge.|Écoute et reproduis les touches illuminées.|Lauschter a widderhuel d’Reiefolleg vun de Luuchten.",
        reel: "Open the music separately, then start the slideshow.|Öffne die Musik separat und starte die Diashow.|Lance la musique séparément puis le diaporama.|Maach d’Musek separat op a start d’Diashow.",
    };
    function card(g) {
        return (
            '<div class="card"><small>✦ ' +
            esc(g.items) +
            "</small><p>" +
            txt(g.prompt) +
            "</p><strong>" +
            esc(g.answer).replaceAll("{name}", () => esc(state.nickname || "♥")) +
            "</strong></div>"
        );
    }
    function chapterPage(c, i, playing = false) {
        return (
            '<article class="' +
            (immersive ? "folio folio-" + i : "") +
            '"><small>✦ ' +
            (i + 1) +
            " · " +
            txt(c.badge) +
            "</small><h2>" +
            txt(c.title) +
            "</h2>" +
            scene(i, "", immersive && playing === true) +
            photos(i) +
            c.games
                .filter(
                    (g) => g.kind === "postcard" && !(immersive && playing === true),
                )
                .map((g) => (immersive && i === 12 ? passCard(g) : card(g)))
                .join("") +
            '<div class="letter">' +
            txt(c.letter) +
            "</div></article>"
        );
    }
    function letter() {
        const c = ch(),
            last = index === 12;
        const reply = book.preview
            ? t(
                  "Preview only · nothing sent|Vorschau · kein Versand|Aperçu · aucun envoi|Virschau · näischt geschéckt",
              )
            : t(
                  "Optional · Share only with the creator|Freiwillig · nur für den Autor|Facultatif · pour le créateur uniquement|Fräiwëlleg · nëmme fir den Auteur",
              );
        const handlers = {
            find: async () => {
                if (await save("find")) {
                    root.querySelector(".secret")?.remove();
                    notice("🥦 +1");
                }
            },
            replay: () => go(index, true),
            finish: async () => {
                if (!(await save("finish"))) return;
                if (last) album();
                else go(index + 1);
            },
            send: async () => {
                const v = root.querySelector("textarea").value.trim();
                if (!v) return;
                if (book.preview || offline) {
                    notice(reply);
                    return;
                }
                if (await save("reply", v)) {
                    book.replies[index] = v;
                    notice(t("Shared ✓|Geteilt ✓|Partagé ✓|Geschéckt ✓"));
                }
            },
        };
        const pass = last ? "🎟️ " + esc(state.nickname || "♥") : "🌹";
        show(
            (immersive && !last ? "" : heading(pass)) +
                chapterPage(c, index, true) +
                (has(index, 3)
                    ? '<audio controls preload="none" src="' +
                      media(index, 3) +
                      '"></audio>'
                    : "") +
                (immersive
                    ? '<details class="response"><summary>' +
                      txt(c.question) +
                      "</summary><label>"
                    : "<section><label>" + txt(c.question)) +
                '<textarea aria-label="' +
                txt(c.question) +
                '" rows="3" maxlength="2000">' +
                esc(book.replies[index] || "") +
                "</textarea></label><p>" +
                reply +
                "</p>" +
                btn(
                    "send",
                    t(
                        "Share my message|Nachricht teilen|Partager mon message|Mäi Message schécken",
                    ),
                ) +
                (immersive ? "</details>" : "</section>") +
                btn("replay", t("Replay|Wiederholen|Rejouer|Nach eng Kéier")) +
                primary("finish", last ? bookLabel() : next()),
            handlers,
            letter,
        );
    }
    function bookLabel() {
        return t("The book of us|Unser Buch|Notre livre|Eist Buch");
    }
    function album() {
        const pages = book.chapters.map((c, i) => chapterPage(c, i)).join("");
        const intro =
            heading(bookLabel()) +
            '<p class="kicker">' +
            txt(book.title) +
            "</p><h2>✧ " +
            esc(state.nickname || "♥") +
            " ✧</h2><p>🥦 × " +
            (state.found || []).length +
            "</p>" +
            (immersive && state.found?.length === 13
                ? '<p class="caption">' +
                  t(
                      "Thirteen little trees. You’ve grown a forest on my dinner plate. I love you anyway. ♥|Dreizehn kleine Bäume. Ein ganzer Wald auf meinem Teller. Ich liebe dich trotzdem. ♥|Treize petits arbres. Une forêt dans mon assiette. Je t’aime quand même. ♥|Dräizéng kleng Beem. E ganze Bësch op mengem Teller. Ech hunn dech trotzdeem gär. ♥",
                  ) +
                  "</p>"
                : "");
        show(
            intro +
                (immersive ? replayTune() : "") +
                primary(
                    "download",
                    "↓ " +
                        t(
                            "Save book|Buch speichern|Enregistrer le livre|Buch späicheren",
                        ),
                ) +
                btn("print", "PDF / " + t("Print|Drucken|Imprimer|Drécken")) +
                '<div id="pages">' +
                pages +
                "</div>",
            {
                reprise,
                print: () => window.print(),
                download: async () => {
                    busy = true;
                    try {
                        const copy = root.querySelector("#pages").cloneNode(true);
                        for (const image of copy.querySelectorAll("img")) {
                            const r = await fetch(image.src, { mode: "same-origin" });
                            if (!r.ok || r.headers.get("content-type") !== "image/jpeg")
                                throw Error();
                            image.src = await new Promise((ok, fail) => {
                                const reader = new FileReader();
                                reader.onload = () => ok(reader.result);
                                reader.onerror = fail;
                                reader.readAsDataURL(r.blob());
                            });
                        }
                        const css = offline
                            ? document.querySelector("style").textContent
                            : await fetch(
                                  document.querySelector("link[rel=stylesheet]").href,
                              ).then((r) => {
                                  if (
                                      !r.ok ||
                                      !r.headers
                                          .get("content-type")
                                          ?.startsWith("text/css")
                                  )
                                      throw Error();
                                  return r.text();
                              });
                        const html =
                            '<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>' +
                            bookLabel() +
                            "</title><style>" +
                            css +
                            "</style><main>" +
                            intro +
                            (await musicBox()) +
                            copy.innerHTML +
                            "</main>";
                        const a = document.createElement("a");
                        a.href = URL.createObjectURL(
                            new Blob([html], { type: "text/html" }),
                        );
                        a.download = "Keepsake.html";
                        a.click();
                        setTimeout(() => URL.revokeObjectURL(a.href), 60000);
                    } catch {
                        notice(
                            t(
                                "Use Print → PDF|Drucken → PDF verwenden|Utilise Imprimer → PDF|Drécken → PDF benotzen",
                            ),
                        );
                    } finally {
                        busy = false;
                    }
                },
            },
            album,
        );
    }
    if (done() >= 13) album();
    else if (done() || solved(0)) go(done());
    else cover();
})();
