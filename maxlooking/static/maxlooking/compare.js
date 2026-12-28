// The file inputs have no form or names. Work with decoded pixels in this tab only.
(() => {
    const get = (id) => document.getElementById(id);
    const editor = get("editor");
    const ratios = Array.from(editor.querySelectorAll("[data-ratio]"));
    const download = get("export");
    const hint = get("hint");
    const firstHint = hint.textContent;
    const slots = ["a", "b"].map((id) => ({
        id,
        frame: get("frame-" + id),
        canvas: get("canvas-" + id),
        input: get("pick-" + id),
        open: get("open-" + id),
        zoom: get("zoom-" + id),
        favorite: get("favorite-" + id),
        image: null,
        revision: 0,
    }));
    let selected = null;
    let shape = "portrait";
    let revision = 0;
    const clamp = (v, min, max) => Math.min(Math.max(v, min), max);
    function message(error = "") {
        get("error").textContent = error;
        get("error").hidden = !error;
        get("result").textContent = "";
    }
    function update() {
        for (const slot of slots) {
            const on = slot === selected;
            slot.favorite.setAttribute("aria-pressed", String(on));
            slot.frame.classList.toggle("chosen", on);
            slot.frame.querySelector(".adjustments").hidden = !slot.image;
            slot.canvas.hidden = !slot.image;
            slot.open.hidden = !!slot.image;
        }
        get("clear").hidden = !selected;
        get("sample").hidden = !!selected;
        download.disabled = !selected;
        download.textContent = selected
            ? "Download photo " + selected.id.toUpperCase()
            : "Download favorite";
        hint.textContent = !selected
            ? firstHint
            : slots.some((s) => s.sample)
              ? "Sample portraits · Replace either one with your own photo."
              : "Drag a photo or use the arrow keys to frame it. Pick your favorite below the photo.";
        const prefix =
            shape === "circle" ? "Circle preview only. The file is square. " : "";
        get("export-info").textContent =
            prefix +
            (selected
                ? selected.canvas.width +
                  " × " +
                  selected.canvas.height +
                  " px · JPEG without original metadata"
                : "Saves a JPEG without the original photo metadata.");
    }
    // Coordinates are relative to the source image, never the displayed CSS size.
    function draw(slot) {
        if (!slot.image) return;
        const { image, canvas } = slot;
        const ratio = shape === "portrait" ? 4 / 5 : 1;
        const width =
            (Math.min(slot.width, image.naturalHeight * ratio) * 100) /
            Number(slot.zoom.value);
        const height = width / ratio;
        slot.x = clamp(slot.x, width / 2, slot.width - width / 2);
        slot.y = clamp(slot.y, height / 2, image.naturalHeight - height / 2);
        slot.cropWidth = width;
        slot.cropHeight = height;
        const pixels = clamp(Math.round(width), 1, 1080);
        if (canvas.width !== pixels || canvas.height !== Math.round(pixels / ratio)) {
            canvas.width = pixels;
            canvas.height = Math.round(pixels / ratio);
        }
        const ctx = canvas.getContext("2d");
        ctx.fillStyle = "#fff";
        ctx.fillRect(0, 0, canvas.width, canvas.height);
        ctx.imageSmoothingQuality = "high";
        ctx.drawImage(
            image,
            slot.offset + slot.x - width / 2,
            slot.y - height / 2,
            width,
            height,
            0,
            0,
            canvas.width,
            canvas.height,
        );
    }
    function reset(slot) {
        slot.zoom.value = "100";
        slot.x = slot.width / 2;
        slot.y = slot.image.naturalHeight / 2;
        draw(slot);
    }
    function place(slot, image, sample = false) {
        slot.image = image;
        slot.sample = sample;
        slot.width = image.naturalWidth / (sample ? 2 : 1);
        slot.offset = sample && slot.id === "b" ? slot.width : 0;
        slot.drag = null;
        reset(slot);
        if (!selected || (selected.sample && !sample)) selected = slot;
        const focusPhoto = document.activeElement === slot.open;
        update();
        if (focusPhoto) slot.canvas.focus({ preventScroll: true });
    }
    function ratio(name) {
        shape = name;
        editor.dataset.shape = shape;
        for (const button of ratios)
            button.setAttribute("aria-pressed", String(button.dataset.ratio === shape));
        slots.forEach(draw);
        update();
    }
    function clear() {
        revision++;
        selected = null;
        for (const slot of slots) {
            slot.revision++;
            slot.image = null;
            slot.drag = null;
            slot.sample = false;
            slot.input.value = "";
            slot.canvas.width = slot.canvas.height = 0;
        }
        message();
        ratio("portrait");
    }
    async function samples() {
        const latest = ++revision;
        message();
        const image = new Image();
        image.crossOrigin = "anonymous";
        image.src = document.querySelector(".workspace").dataset.sample;
        try {
            await image.decode();
            if (latest !== revision) return;
            slots.forEach((slot) => {
                slot.revision++;
                place(slot, image, true);
            });
        } catch {
            if (latest === revision)
                message(
                    "The samples couldn’t load. You can still add your own photos.",
                );
        }
    }
    async function open(slot, file, latest) {
        if (!["image/jpeg", "image/png", "image/webp"].includes(file.type)) {
            message("Choose a JPEG, PNG or WebP photo.");
            return;
        }
        if (file.size > 15 * 1024 * 1024) {
            message("This file is larger than 15 MiB. Choose a smaller photo.");
            return;
        }
        const url = URL.createObjectURL(file);
        try {
            const image = new Image();
            await new Promise((resolve, reject) => {
                image.onload = resolve;
                image.onerror = reject;
                image.src = url;
            });
            if (latest !== slot.revision) return;
            if (image.naturalWidth * image.naturalHeight > 32000000) {
                message("Choose a photo with at most 32 megapixels.");
                return;
            }
            await image.decode();
            if (latest === slot.revision) place(slot, image);
        } catch {
            if (latest === slot.revision)
                message(
                    "Couldn’t open photo " +
                        slot.id.toUpperCase() +
                        ". Choose another JPEG, PNG or WebP file.",
                );
        } finally {
            URL.revokeObjectURL(url);
        }
    }
    async function openFiles(target, files) {
        message();
        if (files.length > 2) {
            message("Choose up to two photos at once.");
            return;
        }
        revision++;
        const targets = files.length === 2 ? slots : [target];
        const versions = targets.map((slot) => ++slot.revision);
        // Load in order, keeping the first selection stable and peak memory low.
        for (const [index, file] of files.entries()) {
            const slot = targets[index];
            if (versions[index] === slot.revision)
                await open(slot, file, versions[index]);
        }
    }
    for (const slot of slots) {
        const { canvas, frame, zoom, input, id } = slot;
        slot.open.onclick = get("replace-" + id).onclick = () => input.click();
        input.onchange = () => {
            const files = Array.from(input.files);
            input.value = "";
            openFiles(slot, files);
        };
        frame.ondragover = (event) => {
            event.preventDefault();
            frame.classList.add("over");
        };
        frame.ondragleave = () => frame.classList.remove("over");
        frame.ondrop = (event) => {
            event.preventDefault();
            frame.classList.remove("over");
            openFiles(slot, Array.from(event.dataTransfer.files));
        };
        slot.favorite.onclick = () => {
            selected = slot;
            message();
            update();
        };
        zoom.oninput = () => {
            draw(slot);
            update();
        };
        get("reset-" + id).onclick = () => {
            reset(slot);
            update();
        };
        canvas.onpointerdown = (event) => {
            if (!event.isPrimary || event.button !== 0) return;
            canvas.setPointerCapture(event.pointerId);
            slot.drag = {
                pointer: event.pointerId,
                x: event.clientX,
                y: event.clientY,
            };
        };
        canvas.onpointermove = (event) => {
            const drag = slot.drag;
            if (!drag || drag.pointer !== event.pointerId) return;
            slot.x -= ((event.clientX - drag.x) * slot.cropWidth) / canvas.clientWidth;
            slot.y -=
                ((event.clientY - drag.y) * slot.cropHeight) / canvas.clientHeight;
            drag.x = event.clientX;
            drag.y = event.clientY;
            draw(slot);
        };
        canvas.onlostpointercapture = () => {
            slot.drag = null;
        };
        canvas.onkeydown = (event) => {
            const movement = {
                ArrowLeft: [1, 0],
                ArrowRight: [-1, 0],
                ArrowUp: [0, 1],
                ArrowDown: [0, -1],
            }[event.key];
            if (!movement) return;
            event.preventDefault();
            const step = event.shiftKey ? 0.1 : 0.02;
            slot.x += movement[0] * slot.cropWidth * step;
            slot.y += movement[1] * slot.cropHeight * step;
            draw(slot);
        };
    }
    download.onclick = () => {
        if (!selected) return;
        const current = selected;
        const version = revision;
        message();
        current.canvas.toBlob(
            (blob) => {
                if (version !== revision || current !== selected) return;
                if (!blob) {
                    message("Couldn’t save this crop. Please try again.");
                    return;
                }
                const link = document.createElement("a");
                link.href = URL.createObjectURL(blob);
                link.download = "maxlooking-" + current.id + ".jpg";
                link.click();
                setTimeout(() => URL.revokeObjectURL(link.href), 30000);
                get("result").textContent = "JPEG ready. Check your downloads.";
            },
            "image/jpeg",
            0.94,
        );
    };
    ratios.forEach((button) => {
        button.onclick = () => ratio(button.dataset.ratio);
    });
    get("sample").onclick = samples;
    get("clear").onclick = () => {
        clear();
        slots[0].open.focus();
    };
    window.addEventListener("pagehide", clear);
    editor.hidden = false;
    clear();
    if (new URLSearchParams(location.search).get("sample") === "1") samples();
})();
