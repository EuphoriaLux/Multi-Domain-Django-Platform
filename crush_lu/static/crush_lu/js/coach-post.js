/**
 * Coach page "Create a post": shows the chosen photo, redraws the picture while
 * the title is being typed, copies the text. Without it everything still works,
 * only the preview waits for "Save".
 */
(function () {
    "use strict";

    var form = document.querySelector("[data-post-form]");
    if (!form) return;

    var photo = form.querySelector("[data-post-photo]");
    var photoPreview = form.querySelector("[data-post-photo-preview]");
    if (photo && photoPreview) {
        photo.addEventListener("change", function () {
            var file = photo.files && photo.files[0];
            photoPreview.hidden = true;
            if (!file) return;
            createImageBitmap(file).then(
                function (bitmap) {
                    // Twice the size on screen, which crops it to 4:5.
                    var scale = Math.max(320 / bitmap.width, 400 / bitmap.height);
                    photoPreview.width = Math.round(bitmap.width * scale);
                    photoPreview.height = Math.round(bitmap.height * scale);
                    photoPreview
                        .getContext("2d")
                        .drawImage(bitmap, 0, 0, photoPreview.width, photoPreview.height);
                    bitmap.close();
                    photoPreview.hidden = false;
                },
                function () {
                    // Not every browser can read HEIC; then there is no preview.
                },
            );
        });
    }

    var picture = form.querySelector("[data-post-picture]");
    var inputs = form.querySelectorAll("[data-post-preview]");
    var timer = null;
    function redraw() {
        var query = new URLSearchParams();
        inputs.forEach(function (input) {
            query.set(input.getAttribute("data-post-preview"), input.value);
        });
        picture.src = "picture/?" + query;
    }
    if (picture) {
        inputs.forEach(function (input) {
            input.addEventListener("input", function () {
                clearTimeout(timer);
                timer = setTimeout(redraw, 500);
            });
        });
    }

    var when = form.querySelector("[data-post-when]");
    if (when) {
        when.addEventListener("input", function () {
            form.querySelector('[name="when"][value="later"]').checked = true;
        });
    }

    form.addEventListener("submit", function (event) {
        var button = event.submitter;
        if (!button || !button.hasAttribute("data-post-writes")) return;
        var note = form.querySelector("[data-post-writing]");
        if (note) note.hidden = false;
    });
    // Coming back with the Back button shows the page as it was left.
    window.addEventListener("pageshow", function () {
        var note = form.querySelector("[data-post-writing]");
        if (note) note.hidden = true;
    });

    var copy = form.querySelector("[data-post-copy]");
    if (copy) {
        copy.addEventListener("click", function () {
            var caption = form.querySelector("[data-post-caption]");
            var label = copy.textContent;
            navigator.clipboard.writeText(caption.value).then(
                function () {
                    copy.textContent = copy.getAttribute("data-copied");
                    setTimeout(function () {
                        copy.textContent = label;
                    }, 2000);
                },
                function () {
                    caption.select();
                },
            );
        });
    }
})();
