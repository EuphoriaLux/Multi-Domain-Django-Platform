/* Editor only. Native fields and details still work without this enhancement. */
(() => {
    const form = document.querySelector("[data-connect-form]");
    if (!form) return;

    for (const picker of form.querySelectorAll("[data-edit-picker]")) {
        const choices = Array.from(picker.querySelectorAll('input[type="checkbox"]'));
        const limit = Number(picker.dataset.limit);
        const count = picker.querySelector("[data-selection-count]");
        const preview = picker.querySelector("[data-selected-items]");
        const picked = picker.querySelector("[data-picked-interests]");
        const search = picker.querySelector("[data-interest-search]");

        function labelOf(input) {
            return input.closest("label").querySelector("[data-chip-label]").textContent.trim();
        }

        function removeButton(input, index) {
            const button = document.createElement("button");
            button.type = "button";
            button.className = "inline-flex max-w-full items-center gap-2 rounded-2xl bg-purple-100 dark:bg-purple-900/40 px-3 py-2 text-sm font-semibold text-purple-900 dark:text-purple-200 wrap-anywhere";
            button.textContent = labelOf(input);
            button.setAttribute("aria-label", picked.dataset.removeLabel + " " + button.textContent);
            button.addEventListener("click", () => {
                // A selected interest can be inside a closed or filtered category.
                input.checked = false;
                input.dispatchEvent(new Event("change", { bubbles: true }));
                (picked.children[index] || picked.lastElementChild || search).focus();
            });
            return button;
        }

        function sync() {
            const selected = choices.filter(input => input.checked);
            count.textContent = selected.length || picker.dataset.empty || "0";
            if (limit) {
                for (const input of choices) {
                    input.disabled = selected.length >= limit && !input.checked;
                }
            }
            if (preview) preview.textContent = selected.map(labelOf).join(", ");
            if (picked) picked.replaceChildren(...selected.map(removeButton));
        }

        picker.addEventListener("change", sync);
        sync();

        if (search) {
            // connect-profile-forms.js filters the categories first.
            const empty = picker.querySelector("[data-no-interests]");
            search.addEventListener("input", () => {
                empty.hidden = Boolean(picker.querySelector("[data-interest-category]:not([hidden])"));
            });
            search.addEventListener("keydown", event => {
                if (event.key === "Enter") event.preventDefault();
            });
        }
    }
})();
