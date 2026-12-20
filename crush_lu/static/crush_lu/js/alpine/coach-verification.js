// The queue, notification links and server redirects all address the same steps.
export function registerCoachVerification(Alpine) {
    Alpine.data("callTimePicker", () => ({
        times: [],
        init() { this.syncTimes(); },
        get fields() { return this.$root.querySelectorAll("input[type=datetime-local]"); },
        syncTimes() {
            this.times = Array.from(this.fields, input => input.value).filter(Boolean);
        },
        get chosenTime() { return this.times.includes(this.$el.dataset.time); },
        get noSpace() { return this.times.length >= 3 && !this.chosenTime; },
        toggleTime(event) {
            const time = event.currentTarget.dataset.time;
            const next = this.times.includes(time)
                ? this.times.filter(t => t !== time)
                : this.times.concat(time);
            if (next.length > 3) return;
            this.fields.forEach((field, i) => { field.value = next[i] || ""; });
            if (next.length > 1) this.$root.querySelector("[data-add-call-times]").open = true;
            this.syncTimes();
        },
    }));

    Alpine.data("verificationWorkspace", () => ({
        step: "photos",
        init() {
            this.step = this.$el.dataset.step;
            this.readFragment();
        },
        readFragment() {
            const hash = window.location.hash.slice(1);
            if (hash === "presentation") document.getElementById("presentation").open = true;
            if (hash === "appointment") this.step = "schedule";
            if (["photos", "schedule", "outcome-box"].includes(hash)) this.step = hash;
        },
        logCall(event) {
            this.visit(event);
            this.$dispatch("log-call");
        },
        visit(event) {
            const hash = event.currentTarget.hash;
            history.replaceState(history.state, "", hash);
            this.readFragment();
            this.$nextTick(() => {
                const link = this.$root.querySelector(`nav a[href="#${this.step}"]`);
                link.focus({ preventScroll: true });
                this.$root.scrollIntoView({ block: "start" });
            });
        },
        get photosOpen() { return this.step === "photos"; },
        get scheduleOpen() { return this.step === "schedule"; },
        get outcomeOpen() { return this.step === "outcome-box"; },
        get currentStep() {
            return this.$el.hash === "#" + this.step ? "step" : null;
        },
    }));

    // Decisions stay local until the coach confirms the complete set. Only
    // pending files have form inputs. A reload always reads fresh server keys.
    Alpine.data("guidedPhotos", () => ({
        decisions: {},
        selected: "",
        mode: "review",
        reason: "",
        saving: false,
        init() {
            for (const card of this.$el.querySelectorAll("[data-review-field]")) {
                const {reviewField, status} = card.dataset;
                this.decisions[reviewField] = {
                    status, reason: "", feedback: "", pending: status === "pending",
                };
            }
            this.selected = this.nextPending || Object.keys(this.decisions)[0];
        },
        get nextPending() {
            return Object.keys(this.decisions).find(key => this.decisions[key].status === "pending");
        },
        get reviewed() {
            return Object.values(this.decisions).filter(item => item.status !== "pending").length;
        },
        get requesting() {
            return Object.values(this.decisions).some(item => item.pending && item.status === "needs_revision");
        },
        get noRequest() { return !this.requesting; },
        get mainApproved() { return this.decisions.photo_1?.status === "approved"; },
        get mainMissing() { return !this.mainApproved; },
        get summary() { return this.mode === "summary"; },
        get reviewing() { return this.mode === "review"; },
        get flagging() { return this.mode === "flag"; },
        get needsReason() { return !this.reason; },
        get complete() { return !this.nextPending; },
        selectPhoto(event) {
            this.selected = event.currentTarget.dataset.field;
            this.mode = "review";
        },
        startFlag() {
            this.reason = this.decisions[this.selected].reason;
            this.mode = "flag";
            this.$nextTick(() => {
                this.$refs.reasons.value = this.reason;
                this.$refs.reasons.focus();
            });
        },
        setReason(event) { this.reason = event.target.value; },
        cancelFlag() { this.mode = "review"; },
        approvePhoto() { this.decide("approved", "", ""); },
        flagPhoto() {
            const option = this.$refs.reasons.selectedOptions[0];
            if (option?.value) this.decide("needs_revision", option.value, option.dataset.feedback);
        },
        decide(status, reason, feedback) {
            const item = this.decisions[this.selected];
            if (!item.pending) return;
            item.status = status;
            item.reason = reason;
            item.feedback = feedback;
            if (this.nextPending) {
                this.selected = this.nextPending;
                this.mode = "review";
            } else {
                this.showSummary();
            }
            this.$nextTick(() => this.$root.scrollIntoView({block: "nearest"}));
        },
        showSummary() { if (this.complete) this.mode = "summary"; },
        submitChoices(event) {
            if (!this.summary || !this.complete || this.saving) event.preventDefault();
            else this.saving = true;
        },
    }));

    Alpine.data("reviewSlot", () => ({
        slotName: "",
        imagePending: true,
        imageFailed: false,
        init() {
            this.slotName = this.$el.dataset.field;
            const image = this.$el.querySelector("[data-review-image]");
            if (image?.complete) this.checkImage({target: image});
        },
        checkImage(event) {
            this.imagePending = !event.target.naturalWidth;
            this.imageFailed = this.imagePending;
        },
        retryImage(event) {
            this.imageFailed = false;
            const card = event.currentTarget.closest("[data-review-field]");
            const src = card.querySelector("[data-review-image]").src;
            // The crop previews, thumbnail and confirmation share the same upload.
            for (const image of card.closest("form").querySelectorAll("img")) {
                if (image.src === src) image.src = src;
            }
        },
        get item() { return this.decisions[this.slotName]; },
        get selectedSlot() { return this.selected === this.slotName; },
        get showSlot() { return this.selectedSlot && !this.summary; },
        get isApproved() { return this.item.status === "approved"; },
        get isFlagged() { return this.item.status === "needs_revision"; },
        get undecided() { return this.item.status === "pending"; },
        get decision() { return this.item.status; },
        get feedback() { return this.item.feedback; },
        get reasonCode() { return this.item.reason; },
    }));
}
