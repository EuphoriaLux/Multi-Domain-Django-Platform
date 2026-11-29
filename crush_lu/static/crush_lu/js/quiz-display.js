/**
 * Quiz Display — Projector/big-screen Alpine.js component for live quiz events.
 *
 * CSP-compliant: all logic in methods/getters, no inline expressions.
 * Connects via WebSocket (display_token auth) for real-time updates.
 */
document.addEventListener("alpine:init", function () {
    // Detect the display language from the URL prefix (/en/, /de/, /fr/) or the
    // server-rendered <html lang>. Quiz payloads arrive over the WebSocket, which
    // has no LocaleMiddleware, so the default `text`/`choices`/`title` keys are
    // always rendered in the fallback language. The per-language keys
    // (`text_fr`, `choices_de`, ...) are what the projector must read.
    var _quizLang = (function () {
        var match = window.location.pathname.match(/^\/(en|de|fr)\//);
        if (match) return match[1];
        var htmlLang = document.documentElement.lang || "en";
        if (htmlLang.indexOf("de") === 0) return "de";
        if (htmlLang.indexOf("fr") === 0) return "fr";
        return "en";
    })();

    /**
     * Pick the best localized value from a payload object.
     * Tries ``key_<lang>`` first, then falls back to ``key``.
     */
    function _localized(obj, key) {
        if (!obj) return "";
        // `key_<lang>` first, then the explicit `key_en`, and only then the bare
        // `key`. The bare key is rendered server side in whatever language was
        // active there — on the language-neutral polling API that is a guess
        // from the cookie / Accept-Language header, so preferring `key_en`
        // keeps an untranslated question on the configured English fallback
        // instead of a third language the projector URL never asked for.
        var candidates = [key + "_" + _quizLang, key + "_en", key];
        for (var i = 0; i < candidates.length; i++) {
            var val = obj[candidates[i]];
            if (val !== undefined && val !== null && val !== "") return val;
        }
        return "";
    }

    /**
     * Pick the best localized choices array from a payload object.
     * Tries ``choices_<lang>`` first, then falls back to ``choices``.
     */
    function _localizedChoices(obj) {
        if (!obj) return [];
        // Same fallback order as _localized, for the same reason.
        var candidates = ["choices_" + _quizLang, "choices_en", "choices"];
        for (var i = 0; i < candidates.length; i++) {
            var val = obj[candidates[i]];
            if (val && val.length > 0) return val;
        }
        return [];
    }

    /** Map a raw choices array to plain display strings. */
    function _choiceTexts(choices) {
        return (choices || []).map(function (c) {
            if (c && typeof c === "object") return c.text || "";
            return c;
        });
    }

    Alpine.data("quizDisplay", function () {
        var eventId = parseInt(this.$el.dataset.eventId) || 0;
        var quizId = parseInt(this.$el.dataset.quizId) || 0;
        var pinRequired = this.$el.dataset.pinRequired === "true";
        var eventTitle = this.$el.dataset.eventTitle || "";
        var eventDate = this.$el.dataset.eventDate || "";
        var numTables = parseInt(this.$el.dataset.numTables) || 0;
        var confirmedCount = parseInt(this.$el.dataset.confirmedCount) || 0;
        var initialStatus = this.$el.dataset.quizStatus || "draft";
        // "false" only on a scoreless evening (Single Parents Night). Quiz
        // nights omit nothing and keep the leaderboard screens.
        var scoring = this.$el.dataset.scoring !== "false";

        // Translated UI strings — injected from the Django template via data-str-* attributes
        // so the server-rendered language (en/fr/de) is used for JS-generated HTML.
        var strTable = this.$el.dataset.strTable || "Table";
        var strPlayers = this.$el.dataset.strPlayers || "players";
        var strWaiting = this.$el.dataset.strWaiting || "Waiting for attendees...";
        var strAnchor = this.$el.dataset.strAnchor || "anchor";
        var strRotator = this.$el.dataset.strRotator || "rotator";
        var strPts = this.$el.dataset.strPts || "pts";
        var strTablesScored = this.$el.dataset.strTablesScored || "tables scored";
        var strLoadingMedia = this.$el.dataset.strLoadingMedia || "Loading media";
        var strMediaUnavailable =
            this.$el.dataset.strMediaUnavailable || "Media unavailable";
        var strMediaLabel = this.$el.dataset.strMediaLabel || "Quiz media";
        var strAudio = this.$el.dataset.strAudio || "Audio";

        return {
            // --- Config ---
            eventId: eventId,
            quizId: quizId,
            eventTitle: eventTitle,
            eventDate: eventDate,
            numTables: numTables,
            scoring: scoring,

            // --- PIN gate ---
            pinDigits: ["", "", "", ""],
            pinError: false,
            pinVerifying: false,
            displayToken: "",

            // --- Connection ---
            ws: null,
            connected: false,
            reconnectAttempts: 0,

            // --- Screen state ---
            // pin | loading | waiting | question | scoring | reveal | leaderboard | finished
            screen: pinRequired ? "pin" : "loading",
            quizStatus: initialStatus,

            // --- Check-in ---
            attendedCount: 0,
            confirmedCount: confirmedCount,

            // --- Tables (pre-quiz grid) ---
            tables: [],

            // --- Question phase ---
            questionId: null,
            questionText: "",
            questionType: "",
            choices: [],
            questionIndex: 0,
            questionTotal: 0,
            countdown: 0,
            countdownTotal: 30,
            _countdownTimer: null,
            roundName: "",
            isBonusRound: false,
            questionPoints: 10,
            questionMedia: { kind: "none", url: null },

            // --- Scoring progress ---
            scoredCount: 0,
            totalTables: 0,

            // --- Score reveal ---
            revealResults: [],
            // True when the reveal carries the hidden word of a {{word}} question
            revealHasCopy: false,

            // --- Table answers (scoreless evenings) ---
            groupAnswers: [],

            // --- Leaderboard ---
            leaderboardTables: [],
            leaderboardIndividuals: [],
            _leaderboardTimeout: null,

            // --- Polling (pre-quiz) ---
            _pollInterval: null,
            _pollDelay: null,

            // ============================================================
            // GETTERS (CSP-safe screen toggles)
            // ============================================================

            get isPinGate() {
                return this.screen === "pin";
            },
            get isWaiting() {
                return this.screen === "waiting";
            },
            get isQuestion() {
                return this.screen === "question";
            },
            get isScoring() {
                return this.screen === "scoring";
            },
            get isReveal() {
                return this.screen === "reveal";
            },
            get hasRevealCopy() {
                return this.revealHasCopy;
            },
            get isLeaderboard() {
                return this.screen === "leaderboard";
            },
            get isAnswers() {
                return this.screen === "answers";
            },
            get isLoading() {
                return this.screen === "loading";
            },
            get isFinished() {
                return this.screen === "finished";
            },

            get progressPercent() {
                if (this.confirmedCount <= 0) return 0;
                return Math.round((this.attendedCount / this.confirmedCount) * 100);
            },
            get progressBarStyle() {
                return "width: " + this.progressPercent + "%";
            },
            get attendedDisplay() {
                return this.attendedCount + " / " + this.confirmedCount;
            },

            get roundLabel() {
                var label = this.roundName || "";
                if (this.questionTotal > 0) {
                    label +=
                        " \u2014 Q" +
                        (this.questionIndex + 1) +
                        "/" +
                        this.questionTotal;
                }
                return label;
            },
            get bonusLabel() {
                return this.isBonusRound ? "BONUS \u00D72" : "";
            },

            get countdownDisplay() {
                return this.countdown + "s";
            },
            get timerPercent() {
                if (this.countdownTotal <= 0) return 100;
                return Math.round((this.countdown / this.countdownTotal) * 100);
            },
            get timerBarStyle() {
                return "width: " + this.timerPercent + "%";
            },
            get timerBarColorClass() {
                if (this.timerPercent > 50) return "bg-green-500";
                if (this.timerPercent > 20) return "bg-yellow-500";
                return "bg-red-500";
            },
            get timerUrgencyClass() {
                if (this.timerPercent > 50) return "text-green-400";
                if (this.timerPercent > 20) return "text-amber-300";
                return "is-urgent text-red-300";
            },
            get questionLengthClass() {
                var length = (this.questionText || "").length;
                if (length > 240) return "quiz-display-question--long";
                if (length > 120) return "quiz-display-question--medium";
                return "";
            },

            get scoringProgressText() {
                return (
                    this.scoredCount + " / " + this.totalTables + " " + strTablesScored
                );
            },
            get scoringBarStyle() {
                var pct =
                    this.totalTables > 0
                        ? Math.round((this.scoredCount / this.totalTables) * 100)
                        : 0;
                return "width: " + pct + "%";
            },

            get hasChoices() {
                return this.choices.length > 0;
            },

            // CSP-safe getters for template expressions
            get pinShakeClass() {
                return this.pinError ? "animate-shake" : "";
            },
            get hasNoTables() {
                return this.tables.length === 0;
            },
            get hasLeaderboardIndividuals() {
                return this.leaderboardIndividuals.length > 0;
            },
            get hasPodium() {
                return this.leaderboardTables.length >= 3;
            },
            get liveAnnouncement() {
                if (this.isWaiting) return strWaiting;
                if (this.isQuestion) {
                    return [this.roundLabel, this.questionText]
                        .filter(Boolean)
                        .join(". ");
                }
                if (this.isScoring) return this.scoringProgressText;
                if (this.isAnswers) {
                    return this.groupAnswers
                        .map(function (a) {
                            return strTable + " " + a.table_number + ": " + a.text;
                        })
                        .join(". ");
                }
                if (this.isReveal || this.isLeaderboard || this.isFinished) {
                    return this.roundLabel;
                }
                return "";
            },

            // Podium getters
            get firstPlaceLabel() {
                return this.leaderboardTables.length > 0
                    ? strTable + " " + this.leaderboardTables[0].table_number
                    : "";
            },
            get firstPlaceScore() {
                return this.leaderboardTables.length > 0
                    ? this.leaderboardTables[0].total_score + " " + strPts
                    : "";
            },
            get secondPlaceLabel() {
                return this.leaderboardTables.length > 1
                    ? strTable + " " + this.leaderboardTables[1].table_number
                    : "";
            },
            get secondPlaceScore() {
                return this.leaderboardTables.length > 1
                    ? this.leaderboardTables[1].total_score + " " + strPts
                    : "";
            },
            get thirdPlaceLabel() {
                return this.leaderboardTables.length > 2
                    ? strTable + " " + this.leaderboardTables[2].table_number
                    : "";
            },
            get thirdPlaceScore() {
                return this.leaderboardTables.length > 2
                    ? this.leaderboardTables[2].total_score + " " + strPts
                    : "";
            },

            // ============================================================
            // LIFECYCLE
            // ============================================================

            init: function () {
                var self = this;

                // Bind PIN input events imperatively (CSP: no inline args)
                [0, 1, 2, 3].forEach(function (i) {
                    var ref = self.$refs["pin" + i];
                    if (ref) {
                        ref.addEventListener("input", function () {
                            self.handlePinInput(i);
                        });
                        ref.addEventListener("keydown", function (e) {
                            self.handlePinKeydown(i, e);
                        });
                    }
                });

                // Re-fit the projector seating grid whenever its box changes
                // size: the waiting screen appearing, a resize, fullscreen.
                if (window.ResizeObserver && this.$refs.tablebox) {
                    // A timer, not requestAnimationFrame: rAF is paused while
                    // the tab is hidden, so a projector tab opened in the
                    // background would keep a stale size.
                    this._tableBoxObserver = new ResizeObserver(function () {
                        if (self._fitTimer) clearTimeout(self._fitTimer);
                        self._fitTimer = setTimeout(function () {
                            self._fitTimer = null;
                            self.fitTables();
                        }, 60);
                    });
                    this._tableBoxObserver.observe(this.$refs.tablebox);
                }

                // Watch data changes to trigger imperative DOM renders
                this.$watch("tables", function () {
                    self.renderTables();
                });
                this.$watch("choices", function () {
                    self.renderChoices();
                });
                this.$watch("revealResults", function () {
                    self.renderReveal();
                });
                this.$watch("leaderboardTables", function () {
                    self.renderLeaderboard();
                    self.renderFinishedIndividuals();
                });
                this.$watch("leaderboardIndividuals", function () {
                    self.renderLeaderboard();
                    self.renderFinishedIndividuals();
                });
                // Tear down media playback whenever we leave the question
                // screen so audio/video/iframe embeds don't bleed into the
                // scoring, reveal, or leaderboard screens.
                this.$watch("screen", function (val) {
                    if (val !== "question" && window.QuizMedia) {
                        window.QuizMedia.clear(self.$refs.media);
                    }
                });

                if (!pinRequired) {
                    this.startDisplay();
                }
            },

            destroy: function () {
                if (this._tableBoxObserver) this._tableBoxObserver.disconnect();
                if (this._fitTimer) clearTimeout(this._fitTimer);
                if (this._pollDelay) clearTimeout(this._pollDelay);
                this.stopPolling();
                this.stopCountdown();
                if (this._leaderboardTimeout) clearTimeout(this._leaderboardTimeout);
                if (this.ws) this.ws.close();
            },

            // ============================================================
            // PIN GATE
            // ============================================================

            handlePinInput: function (index) {
                var refs = [
                    this.$refs.pin0,
                    this.$refs.pin1,
                    this.$refs.pin2,
                    this.$refs.pin3,
                ];
                var val = refs[index].value;
                // Only keep last digit
                if (val.length > 1) val = val.slice(-1);
                refs[index].value = val;
                this.pinDigits[index] = val;
                this.pinError = false;

                // Auto-advance to next input
                if (val && index < 3) {
                    refs[index + 1].focus();
                }

                // Auto-submit when all 4 digits entered
                if (
                    this.pinDigits[0] &&
                    this.pinDigits[1] &&
                    this.pinDigits[2] &&
                    this.pinDigits[3]
                ) {
                    this.verifyPin();
                }
            },

            handlePinKeydown: function (index, event) {
                // Handle backspace to go to previous input
                if (event.key === "Backspace" && !this.pinDigits[index] && index > 0) {
                    var refs = [
                        this.$refs.pin0,
                        this.$refs.pin1,
                        this.$refs.pin2,
                        this.$refs.pin3,
                    ];
                    refs[index - 1].focus();
                    refs[index - 1].value = "";
                    this.pinDigits[index - 1] = "";
                }
            },

            verifyPin: function () {
                var self = this;
                var pin = this.pinDigits.join("");
                if (pin.length !== 4) return;

                this.pinVerifying = true;
                this.pinError = false;

                fetch("/api/quiz/" + this.eventId + "/verify-pin/", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ pin: pin }),
                })
                    .then(function (r) {
                        return r.json();
                    })
                    .then(function (data) {
                        self.pinVerifying = false;
                        if (data.valid) {
                            self.displayToken = pin;
                            self.startDisplay();
                        } else {
                            self.pinError = true;
                            self.pinDigits = ["", "", "", ""];
                            var refs = [
                                self.$refs.pin0,
                                self.$refs.pin1,
                                self.$refs.pin2,
                                self.$refs.pin3,
                            ];
                            refs.forEach(function (r) {
                                r.value = "";
                            });
                            refs[0].focus();
                        }
                    })
                    .catch(function () {
                        self.pinVerifying = false;
                        self.pinError = true;
                    });
            },

            // ============================================================
            // DISPLAY INITIALIZATION
            // ============================================================

            startDisplay: function () {
                this.screen = "loading";
                this.connectWebSocket();
                // Give WebSocket 1.5s head start before falling back to polling
                var self = this;
                this._pollDelay = setTimeout(function () {
                    if (!self.connected) {
                        self.startPolling();
                    }
                }, 1500);
            },

            // ============================================================
            // WEBSOCKET
            // ============================================================

            connectWebSocket: function () {
                var self = this;
                var protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
                var url =
                    protocol +
                    "//" +
                    window.location.host +
                    "/ws/quiz/" +
                    this.quizId +
                    "/";
                if (this.displayToken) {
                    url += "?display_token=" + encodeURIComponent(this.displayToken);
                } else {
                    url += "?display=true";
                }

                this.ws = new WebSocket(url);

                this.ws.onopen = function () {
                    self.connected = true;
                    self.reconnectAttempts = 0;
                };

                this.ws.onclose = function () {
                    self.connected = false;
                    // Restart polling as fallback while WebSocket reconnects
                    if (!self._pollInterval && self.screen !== "pin") {
                        self.startPolling();
                    }
                    if (self.reconnectAttempts >= 20) return;
                    var delay = Math.min(
                        1000 * Math.pow(2, self.reconnectAttempts),
                        30000,
                    );
                    self.reconnectAttempts++;
                    setTimeout(function () {
                        self.connectWebSocket();
                    }, delay);
                };

                this.ws.onmessage = function (event) {
                    try {
                        var msg = JSON.parse(event.data);
                        self.handleMessage(msg);
                    } catch (e) {
                        // Ignore malformed messages
                    }
                };
            },

            handleMessage: function (msg) {
                var type = msg.type;
                var data = msg.data;

                if (type === "quiz.state") {
                    this.handleQuizState(data);
                } else if (type === "quiz.question") {
                    this.handleQuestion(data);
                } else if (type === "quiz.status") {
                    this.handleStatus(data);
                } else if (type === "quiz.table_scored") {
                    this.handleTableScored(data);
                } else if (type === "quiz.reveal_scores") {
                    this.handleRevealScores(data);
                } else if (type === "quiz.leaderboard") {
                    this.handleLeaderboard(data);
                } else if (type === "quiz.rotate") {
                    this.handleRotate(data);
                } else if (type === "quiz.table_update") {
                    this.handleTableUpdate(data);
                } else if (type === "quiz.answers_shown") {
                    this.handleAnswersShown(data);
                }
            },

            // ============================================================
            // MESSAGE HANDLERS
            // ============================================================

            handleQuizState: function (data) {
                this.quizStatus = data.status || "draft";

                if (data.current_round) {
                    this.roundName = _localized(data.current_round, "title");
                    this.isBonusRound = data.current_round.is_bonus || false;
                }

                if (data.leaderboard) {
                    this.leaderboardTables = data.leaderboard.tables || [];
                    this.leaderboardIndividuals = data.leaderboard.individuals || [];
                }

                if (data.total_tables) {
                    this.totalTables = data.total_tables;
                }

                // Extract table and attendance data
                if (data.tables) {
                    this.tables = data.tables;
                }
                if (data.attended_count !== undefined) {
                    this.attendedCount = data.attended_count;
                }
                if (data.confirmed_count !== undefined) {
                    this.confirmedCount = data.confirmed_count;
                }

                // Determine screen based on state
                // Stop polling when WebSocket is connected and delivering data
                if (this.quizStatus === "finished") {
                    this.screen = "finished";
                    if (this.connected) this.stopPolling();
                } else if (this.quizStatus === "active" && data.question) {
                    this.showQuestion(data);
                    if (data.answers_shown && data.answers) {
                        this.handleAnswersShown({
                            question_id: data.question.id,
                            shown: true,
                            answers: data.answers,
                        });
                    }
                    if (this.connected) this.stopPolling();
                } else {
                    this.screen = "waiting";
                    // Always poll on the waiting screen so new check-ins appear
                    // within 5 s without a page refresh. Polling stops automatically
                    // when a question arrives (handleQuestion calls stopPolling).
                    if (!this._pollInterval) {
                        this.startPolling();
                    }
                }
            },

            handleQuestion: function (data) {
                if (this.connected) this.stopPolling();
                this.questionId = data.id || null;
                this.questionText = _localized(data, "text");
                this.questionType = data.question_type || "multiple_choice";
                this.questionPoints = data.points || 10;
                this.questionMedia = data.media || { kind: "none", url: null };
                this.questionIndex = data.index || 0;
                this.questionTotal = data.total || 0;
                this.isBonusRound = data.is_bonus || false;
                this.scoredCount = data.scored_count || 0;
                this.totalTables = data.total_tables || this.totalTables;

                // Extract choices (localized when the payload carries them)
                this.choices = _choiceTexts(_localizedChoices(data));

                // Round name from context
                var roundTitle = _localized(data, "round_title");
                if (roundTitle) {
                    this.roundName = roundTitle;
                }

                // Start countdown — use nullish check so time_remaining=0 is respected
                var time =
                    data.time_remaining != null ? data.time_remaining : data.time || 30;
                this.countdownTotal = data.time || 30;
                this.startCountdown(time);

                this.screen = "question";
                this._renderQuestionCopy();
                this._renderMedia();
            },

            // Scoreless evening: the host puts every table's answer on screen
            // (or takes them off again, back to the question).
            handleAnswersShown: function (data) {
                if (data.question_id !== this.questionId) return;
                if (data.shown) {
                    this.groupAnswers = data.answers || [];
                    this._renderAnswers();
                    this.screen = "answers";
                } else if (this.screen === "answers") {
                    this.screen = "question";
                }
            },

            _renderAnswers: function () {
                if (window.QuizBlanks && this.$refs.answersQuestion) {
                    window.QuizBlanks.render(this.$refs.answersQuestion, this.questionText);
                }
                var grid = this.$refs.answersgrid;
                if (!grid) return;
                while (grid.firstChild) grid.removeChild(grid.firstChild);
                for (var i = 0; i < this.groupAnswers.length; i++) {
                    var a = this.groupAnswers[i];
                    var card = document.createElement("div");
                    card.className = "quiz-display-answer-card";
                    var label = document.createElement("p");
                    label.className = "quiz-display-answer-card__table";
                    label.textContent = strTable + " " + a.table_number;
                    var text = document.createElement("p");
                    text.className = "quiz-display-answer-card__text";
                    text.textContent = a.text;
                    card.appendChild(label);
                    card.appendChild(text);
                    grid.appendChild(card);
                }
            },

            // Question text with its hidden word drawn as an animated blank.
            _renderQuestionCopy: function () {
                if (window.QuizBlanks) {
                    window.QuizBlanks.render(this.$refs.questionCopy, this.questionText);
                }
            },

            // Fill the blank in once the server reveals the word. The segments
            // are only on the reveal message, never on the question itself.
            _renderRevealCopy: function (data) {
                var segments = _localized(data, "revealed_segments");
                this.revealHasCopy = Array.isArray(segments) && segments.length > 1;
                if (this.revealHasCopy && window.QuizBlanks) {
                    window.QuizBlanks.render(
                        this.$refs.revealCopy,
                        this.questionText,
                        segments,
                    );
                }
            },

            showQuestion: function (data) {
                // Build question from quiz.state format
                var q = data.question;
                this.questionId = q.id || null;
                this.questionText = _localized(q, "text");
                this.questionType = q.question_type || "multiple_choice";
                this.questionPoints = q.points || 10;
                this.questionMedia = q.media || { kind: "none", url: null };
                this.questionIndex = data.index || 0;
                this.questionTotal = data.total || 0;
                this.isBonusRound = data.is_bonus || false;
                this.scoredCount = data.scored_count || 0;
                this.totalTables = data.total_tables || this.totalTables;

                this.choices = _choiceTexts(_localizedChoices(q));

                var time =
                    data.time_remaining != null ? data.time_remaining : data.time || 30;
                this.countdownTotal = data.time || 30;
                this.startCountdown(time);

                this.screen = "question";
                this._renderQuestionCopy();
                this._renderMedia();
            },

            _renderMedia: function () {
                var container = this.$refs.media;
                if (!container) return;
                if (window.QuizMedia) {
                    window.QuizMedia.render(container, this.questionMedia, {
                        size: "display",
                        loadingLabel: strLoadingMedia,
                        unavailableLabel: strMediaUnavailable,
                        mediaLabel: strMediaLabel,
                        audioLabel: strAudio,
                    });
                }
            },

            handleStatus: function (data) {
                if (data.status === "finished") {
                    this.quizStatus = "finished";
                    this.stopCountdown();
                    if (this.connected) this.stopPolling();
                    if (data.leaderboard) {
                        this.leaderboardTables = data.leaderboard.tables || [];
                        this.leaderboardIndividuals =
                            data.leaderboard.individuals || [];
                    }
                    this.screen = "finished";
                } else if (data.status === "active") {
                    this.quizStatus = "active";
                    if (data.current_round) {
                        this.roundName = _localized(data.current_round, "title");
                        this.isBonusRound = data.current_round.is_bonus || false;
                    }
                } else if (data.status === "paused") {
                    this.quizStatus = "paused";
                    this.stopCountdown();
                    // Show the table grid while paused between questions
                    this.screen = "waiting";
                    if (!this._pollInterval) {
                        this.startPolling();
                    }
                } else if (data.status === "round_complete") {
                    this.stopCountdown();
                    // Scoreless evening: show the seating between themes.
                    if (!this.scoring) {
                        this.screen = "waiting";
                        return;
                    }
                    // Show leaderboard between rounds
                    if (this.leaderboardTables.length > 0) {
                        this.screen = "leaderboard";
                    }
                }
            },

            handleTableScored: function (data) {
                this.scoredCount = data.scored_count || this.scoredCount + 1;
                this.totalTables = data.total_tables || this.totalTables;
                // Switch to scoring screen if we were on question and timer is done
                if (this.screen === "question" && this.countdown <= 0) {
                    this.screen = "scoring";
                }
            },

            handleRevealScores: function (data) {
                this.revealResults = [];
                var self = this;
                // WS sends {results: [{table_id, table_number, is_correct, points_awarded}, ...]}
                var results = data.results || [];
                // Build a lookup from table_id to table_number using self.tables
                var idToNumber = {};
                for (var i = 0; i < this.tables.length; i++) {
                    if (this.tables[i].table_id) {
                        idToNumber[String(this.tables[i].table_id)] =
                            this.tables[i].table_number;
                    }
                }
                results.forEach(function (r) {
                    var tNum =
                        r.table_number || idToNumber[String(r.table_id)] || r.table_id;
                    self.revealResults.push({
                        table_number: tNum,
                        is_correct: r.is_correct,
                    });
                });
                this.revealResults.sort(function (a, b) {
                    return a.table_number - b.table_number;
                });
                this._renderRevealCopy(data);
                this.screen = "reveal";
            },

            handleLeaderboard: function (data) {
                this.leaderboardTables = data.tables || [];
                this.leaderboardIndividuals = data.individuals || [];

                if (data.spotlight && this.scoring) {
                    this.screen = "leaderboard";
                }
            },

            handleRotate: function (data) {
                // Rotation moves the quiz into the next round. The question
                // broadcast that follows carries no round title, and polling is
                // stopped while the WebSocket is up, so this is the only chance
                // to refresh the header before the next question appears.
                var roundTitle = _localized(data, "round_title");
                if (roundTitle) {
                    this.roundName = roundTitle;
                }
                if (data.is_bonus !== undefined) {
                    this.isBonusRound = data.is_bonus;
                }
                // The table grid still holds the previous round's seating, and
                // polling is stopped while the WebSocket is up — refetch now so
                // the room sees where to move, not where it just sat.
                this.fetchDisplayData();

                // After rotation, show leaderboard briefly then wait for next question
                if (!this.scoring) {
                    this.screen = "waiting";
                } else if (this.leaderboardTables.length > 0) {
                    this.screen = "leaderboard";
                    var self = this;
                    this._leaderboardTimeout = setTimeout(function () {
                        if (self.screen === "leaderboard") {
                            self.screen = "waiting";
                        }
                    }, 8000);
                }
            },

            handleTableUpdate: function (data) {
                // Refresh table and attendance data from the API
                this.fetchDisplayData();
            },

            // ============================================================
            // COUNTDOWN TIMER
            // ============================================================

            startCountdown: function (seconds) {
                this.stopCountdown();
                this.countdown = Math.ceil(seconds);
                var self = this;
                this._countdownTimer = setInterval(function () {
                    self.countdown--;
                    if (self.countdown <= 0) {
                        self.countdown = 0;
                        self.stopCountdown();
                    }
                }, 1000);
            },

            stopCountdown: function () {
                if (this._countdownTimer) {
                    clearInterval(this._countdownTimer);
                    this._countdownTimer = null;
                }
            },

            // ============================================================
            // PRE-QUIZ POLLING (check-in + table data)
            // ============================================================

            startPolling: function () {
                var self = this;
                // onclose and the 1.5 s startup fallback can both get here;
                // a second interval would orphan the first for the page's life.
                if (this._pollInterval) return;
                this.fetchDisplayData();
                // Poll every 5 seconds for responsive updates
                this._pollInterval = setInterval(function () {
                    self.fetchDisplayData();
                }, 5000);
            },

            stopPolling: function () {
                if (this._pollInterval) {
                    clearInterval(this._pollInterval);
                    this._pollInterval = null;
                }
            },

            fetchDisplayData: function () {
                var self = this;
                var url = "/api/quiz/" + this.eventId + "/display-data/";
                if (this.displayToken) {
                    url += "?token=" + encodeURIComponent(this.displayToken);
                }
                fetch(url)
                    .then(function (r) {
                        return r.json();
                    })
                    .then(function (data) {
                        self.attendedCount = data.attended_count || 0;
                        self.confirmedCount =
                            data.confirmed_count || self.confirmedCount;
                        self.tables = data.tables || [];
                        if (data.quiz_status) {
                            self.quizStatus = data.quiz_status;
                        }
                        if (data.total_tables) {
                            self.totalTables = data.total_tables;
                        }
                        if (data.scored_count !== undefined) {
                            self.scoredCount = data.scored_count;
                        }
                        if (data.leaderboard_tables) {
                            self.leaderboardTables = data.leaderboard_tables;
                        }
                        if (data.leaderboard_individuals) {
                            self.leaderboardIndividuals = data.leaderboard_individuals;
                        }

                        // Handle question data from polling (fallback when no WebSocket)
                        if (data.question && !self.connected) {
                            var prevQuestionId = self.questionId;
                            self.questionId = data.question.id || null;
                            self.questionText = _localized(data.question, "text");
                            self.questionType =
                                data.question.question_type || "multiple_choice";
                            self.questionPoints = data.question.points || 10;
                            self.questionMedia =
                                data.question.media || {
                                    kind: "none",
                                    url: null,
                                };
                            self.questionIndex = data.question_index || 0;
                            self.questionTotal = data.question_total || 0;
                            self.isBonusRound = data.is_bonus || false;
                            self.roundName = _localized(data, "round_title");

                            self.choices = _choiceTexts(
                                _localizedChoices(data.question),
                            );

                            // Show reveal if all scored, otherwise question/scoring
                            if (data.reveal_results) {
                                self.revealResults = data.reveal_results.map(
                                    function (r) {
                                        return {
                                            table_number: r.table_number,
                                            is_correct: r.is_correct,
                                        };
                                    },
                                );
                                // Once per reveal: the 5 s poll must not restart
                                // the word's animation.
                                if (self.screen !== "reveal") {
                                    self._renderRevealCopy(data);
                                }
                                self.screen = "reveal";
                            } else if (
                                self.screen === "waiting" ||
                                self.screen === "loading" ||
                                self.screen === "question"
                            ) {
                                // Switch to (or refresh) the question screen on
                                // the polling path so media/choices render even
                                // without a WebSocket (local WSGI dev, fallback).
                                if (!self._countdownTimer) {
                                    self.countdownTotal = data.time_per_question || 30;
                                    self.countdown = 0; // No timer sync via polling
                                }
                                // Re-render only for a new question: render
                                // rebuilds the embed, which restarted a clip
                                // from 0 on every 5 s poll.
                                var mediaStale =
                                    self.screen !== "question" ||
                                    self.questionId !== prevQuestionId;
                                self.screen = "question";
                                if (mediaStale) {
                                    self._renderQuestionCopy();
                                    self._renderMedia();
                                }
                            }
                        } else if (
                            !data.question &&
                            !self.connected &&
                            self.quizStatus === "finished"
                        ) {
                            self.screen = "finished";
                        } else if (
                            !data.question &&
                            !self.connected &&
                            self.screen !== "pin"
                        ) {
                            self.screen = "waiting";
                        }
                    })
                    .catch(function () {
                        // If still on loading screen, fall through to waiting
                        if (self.screen === "loading") {
                            self.screen = "waiting";
                        }
                    });
            },

            // ============================================================
            // IMPERATIVE DOM RENDERING (CSP-safe, no x-for with nested props)
            // ============================================================

            _avatarNode: function (member, size) {
                var s = size || "sm";
                var dim = s === "lg" ? "h-10 w-10 text-sm" : "h-7 w-7 text-xs";
                var imgDim = s === "lg" ? "h-10 w-10" : "h-7 w-7";
                // "fit": sized in em by .quiz-seat-avatar, so it scales with the
                // projector seating grid (see fitTables).
                if (s === "fit") {
                    dim = "quiz-seat-avatar";
                    imgDim = "quiz-seat-avatar";
                }
                var initials =
                    member.initials || member.display_name.slice(0, 2).toUpperCase();
                var color = member.color || "#8B5CF6";

                var fragment = document.createDocumentFragment();

                // Only accept the exact shape that _photo_url() in views_quiz.py
                // emits: "/api/quiz/photo/<numeric-id>/". A strict regex on the
                // full string forbids javascript:/data:/protocol-relative URLs
                // from a tampered WebSocket payload and is recognised by CodeQL
                // as a sanitizer for js/xss + js/client-side-unvalidated-url-redirection.
                var safePhotoUrl =
                    typeof member.photo_url === "string" &&
                    /^\/api\/quiz\/photo\/\d+\/$/.test(member.photo_url)
                        ? member.photo_url
                        : null;

                if (safePhotoUrl) {
                    var img = document.createElement("img");
                    img.src = safePhotoUrl;
                    img.alt = "";
                    img.className =
                        "shrink-0 rounded-full object-cover object-face ring-2 ring-slate-700 " +
                        imgDim;
                    // Coach-set focus of the projected photo (photo_framing).
                    if (member.photo_focus) img.style.objectPosition = member.photo_focus;
                    var fallback = document.createElement("div");
                    fallback.className =
                        "shrink-0 rounded-full items-center justify-center font-bold text-white " +
                        dim;
                    fallback.style.display = "none";
                    fallback.style.background = color;
                    fallback.textContent = initials;
                    img.onerror = function () {
                        this.style.display = "none";
                        fallback.style.display = "flex";
                    };
                    fragment.appendChild(img);
                    fragment.appendChild(fallback);
                    return fragment;
                }

                var div = document.createElement("div");
                div.className =
                    "shrink-0 rounded-full flex items-center justify-center font-bold text-white " +
                    dim;
                div.style.background = color;
                div.textContent = initials;
                fragment.appendChild(div);
                return fragment;
            },

            renderTables: function () {
                var grid = this.$refs.tablegrid;
                if (!grid) return;
                grid.replaceChildren();
                var self = this;
                this.tables.forEach(function (table) {
                    var card = document.createElement("div");
                    card.className = "quiz-seat-card";

                    // Header with table number badge and score
                    var header = document.createElement("div");
                    header.className = "quiz-seat-card__header";

                    var leftGroup = document.createElement("div");
                    leftGroup.className = "quiz-seat-card__title";

                    var badge = document.createElement("div");
                    badge.className = "quiz-seat-card__badge";
                    badge.textContent = String(table.table_number);
                    leftGroup.appendChild(badge);

                    var label = document.createElement("span");
                    label.className = "quiz-seat-card__label";
                    label.textContent = strTable + " " + table.table_number;
                    leftGroup.appendChild(label);

                    header.appendChild(leftGroup);

                    var score = document.createElement("span");
                    if (table.total_score > 0) {
                        score.className = "quiz-seat-card__score has-points";
                        score.textContent = table.total_score + " " + strPts;
                    } else {
                        score.className = "quiz-seat-card__score";
                        score.textContent = table.members.length + " " + strPlayers;
                    }
                    header.appendChild(score);

                    card.appendChild(header);

                    // Members with avatars
                    if (table.members.length === 0) {
                        var empty = document.createElement("div");
                        empty.className = "quiz-seat-card__empty";
                        empty.textContent = strWaiting;
                        card.appendChild(empty);
                    } else {
                        var list = document.createElement("div");
                        list.className = "quiz-seat-card__list";
                        table.members.forEach(function (m) {
                            var row = document.createElement("div");
                            row.className = "quiz-seat-row";

                            row.appendChild(self._avatarNode(m, "fit"));

                            var name = document.createElement("span");
                            name.className = "quiz-seat-row__name";
                            name.textContent = m.display_name;
                            row.appendChild(name);

                            if (m.role === "anchor") {
                                var anchor = document.createElement("span");
                                anchor.className = "quiz-seat-row__role is-anchor";
                                anchor.textContent = "⚓ " + strAnchor;
                                row.appendChild(anchor);
                            } else if (m.role === "rotator") {
                                var rotator = document.createElement("span");
                                rotator.className = "quiz-seat-row__role is-rotator";
                                rotator.textContent = "↻ " + strRotator;
                                row.appendChild(rotator);
                            }

                            list.appendChild(row);
                        });
                        card.appendChild(list);
                    }

                    grid.appendChild(card);
                });
                this.fitTables();
            },

            /**
             * Fit the seating grid into its box so the projector never scrolls.
             *
             * Picks the column count that gives the largest text for this
             * number of tables and the fullest table, sets it as the grid's
             * font-size (every card size is in em), then shrinks a little at a
             * time while anything still overflows. A hidden screen has no
             * size, so it does nothing; the ResizeObserver set up in init()
             * calls it again when the waiting screen appears or the window
             * changes size.
             */
            fitTables: function () {
                var grid = this.$refs.tablegrid;
                var box = this.$refs.tablebox;
                if (!grid || !box) return;
                var count = this.tables.length;
                if (!count) return;
                var style = window.getComputedStyle(box);
                var width =
                    box.clientWidth -
                    parseFloat(style.paddingLeft) -
                    parseFloat(style.paddingRight);
                var height =
                    box.clientHeight -
                    parseFloat(style.paddingTop) -
                    parseFloat(style.paddingBottom);
                if (width <= 0 || height <= 0) return;

                var maxMembers = 1;
                this.tables.forEach(function (t) {
                    if (t.members.length > maxMembers) maxMembers = t.members.length;
                });
                // Natural card size in em, from the .quiz-seat-* rules:
                // padding + header + one row (avatar 2.4 x 0.8em + padding) per member.
                var cardWidthEm = 16;
                var cardHeightEm =
                    1.7 + 2.5 + 0.65 + maxMembers * 2.75 + 0.4 * (maxMembers - 1);
                var gapEm = 0.75;

                var best = { cols: 1, size: 0, empty: count };
                for (var cols = 1; cols <= count; cols++) {
                    var rows = Math.ceil(count / cols);
                    var size = Math.min(
                        width / (cols * cardWidthEm + (cols - 1) * gapEm),
                        height / (rows * cardHeightEm + (rows - 1) * gapEm)
                    );
                    var emptyCells = rows * cols - count;
                    if (
                        size > best.size * 1.02 ||
                        (size > best.size * 0.98 && emptyCells < best.empty)
                    ) {
                        best = { cols: cols, size: size, empty: emptyCells };
                    }
                }

                var fontSize = Math.max(8, Math.min(best.size, 40));
                grid.style.setProperty("--quiz-seat-cols", String(best.cols));
                grid.style.fontSize = fontSize + "px";

                // The estimate is only an estimate (photos, fonts, rounding):
                // shrink step by step until nothing overflows.
                var overflows = function () {
                    if (grid.scrollHeight > grid.clientHeight + 1) return true;
                    var cards = grid.children;
                    for (var i = 0; i < cards.length; i++) {
                        if (cards[i].scrollHeight > cards[i].clientHeight + 1) return true;
                    }
                    return false;
                };
                for (var step = 0; step < 30 && fontSize > 8 && overflows(); step++) {
                    fontSize = Math.max(8, fontSize * 0.94);
                    grid.style.fontSize = fontSize + "px";
                }
            },

            renderChoices: function () {
                var grid = this.$refs.choicesgrid;
                if (!grid) return;
                grid.replaceChildren();
                this.choices.forEach(function (choice, idx) {
                    var card = document.createElement("div");
                    card.className = "quiz-choice";

                    var key = document.createElement("span");
                    key.className = "quiz-choice__key";
                    key.setAttribute("aria-hidden", "true");
                    key.textContent = String.fromCharCode(65 + idx);
                    card.appendChild(key);

                    var copy = document.createElement("span");
                    copy.className = "quiz-choice__text";
                    copy.textContent = choice;
                    card.appendChild(copy);
                    grid.appendChild(card);
                });
            },

            renderReveal: function () {
                var grid = this.$refs.revealgrid;
                if (!grid) return;
                grid.replaceChildren();
                var self = this;
                var pts = this.questionPoints || 10;
                if (this.isBonusRound) pts *= 2;

                this.revealResults.forEach(function (result, idx) {
                    var card = document.createElement("div");
                    var correct = result.is_correct;
                    var bgClass = correct
                        ? "bg-gradient-to-b from-green-900/50 to-green-950/30 ring-2 ring-green-400/60 shadow-lg shadow-green-500/10"
                        : "bg-gradient-to-b from-red-900/30 to-red-950/20 ring-1 ring-red-500/30";
                    card.className =
                        "reveal-card flex flex-col items-center rounded-2xl p-5 " +
                        bgClass;
                    card.style.animationDelay = idx * 0.12 + "s";

                    var iconWrap = document.createElement("div");
                    iconWrap.className =
                        "flex h-16 w-16 items-center justify-center rounded-full mb-3 " +
                        (correct ? "bg-green-500/20" : "bg-red-500/20");
                    var iconChar = document.createElement("span");
                    iconChar.className = "text-4xl";
                    iconChar.textContent = correct ? "\u2705" : "\u274C";
                    iconWrap.appendChild(iconChar);
                    card.appendChild(iconWrap);

                    var tableLabel = document.createElement("span");
                    tableLabel.className = "text-xl font-bold text-white mb-1";
                    tableLabel.textContent = strTable + " " + result.table_number;
                    card.appendChild(tableLabel);

                    var pointsEl = document.createElement("span");
                    if (correct) {
                        pointsEl.className = "text-sm font-bold text-green-400";
                        pointsEl.textContent = "+" + pts + " " + strPts;
                    } else {
                        pointsEl.className = "text-sm font-medium text-red-400/70";
                        pointsEl.textContent = "+0 " + strPts;
                    }
                    card.appendChild(pointsEl);

                    // Show member avatars for this table
                    var tbl = null;
                    for (var i = 0; i < self.tables.length; i++) {
                        if (self.tables[i].table_number === result.table_number) {
                            tbl = self.tables[i];
                            break;
                        }
                    }
                    if (tbl && tbl.members.length > 0) {
                        var avatars = document.createElement("div");
                        avatars.className = "flex -space-x-2 mt-2 mb-1";
                        var shown = tbl.members.slice(0, 5);
                        shown.forEach(function (m) {
                            avatars.appendChild(self._avatarNode(m));
                        });
                        if (tbl.members.length > 5) {
                            var more = document.createElement("div");
                            more.className =
                                "shrink-0 rounded-full flex items-center justify-center font-bold text-white h-7 w-7 text-xs bg-slate-600";
                            more.textContent = "+" + (tbl.members.length - 5);
                            avatars.appendChild(more);
                        }
                        card.appendChild(avatars);
                    }

                    grid.appendChild(card);
                });
            },

            renderLeaderboard: function () {
                var list = this.$refs.leaderboardlist;
                if (!list) return;
                list.replaceChildren();
                var self = this;
                this.leaderboardTables.forEach(function (entry, idx) {
                    var row = document.createElement("div");
                    var ringClass =
                        idx === 0
                            ? "ring-2 ring-yellow-500/40 bg-gradient-to-r from-yellow-500/10 to-slate-800"
                            : idx === 1
                              ? "ring-1 ring-gray-400/30 bg-gradient-to-r from-gray-400/10 to-slate-800"
                              : idx === 2
                                ? "ring-1 ring-amber-600/30 bg-gradient-to-r from-amber-600/10 to-slate-800"
                                : "ring-1 ring-white/5 bg-slate-800";
                    row.className =
                        "lb-entry flex items-center gap-4 rounded-2xl px-6 py-5 " +
                        ringClass;
                    row.style.animationDelay = idx * 0.08 + "s";

                    var rankEl = document.createElement("span");
                    rankEl.className = "text-3xl w-10 text-center";
                    rankEl.textContent = self._getRankIconText(idx);
                    row.appendChild(rankEl);

                    var middle = document.createElement("div");
                    middle.className = "flex-1 flex items-center gap-3";

                    var tableLabel = document.createElement("span");
                    tableLabel.className = "text-2xl font-bold text-white";
                    tableLabel.textContent = strTable + " " + entry.table_number;
                    middle.appendChild(tableLabel);

                    // Show stacked member avatars
                    var tbl = null;
                    for (var i = 0; i < self.tables.length; i++) {
                        if (self.tables[i].table_number === entry.table_number) {
                            tbl = self.tables[i];
                            break;
                        }
                    }
                    if (tbl && tbl.members.length > 0) {
                        var avatars = document.createElement("div");
                        avatars.className = "flex -space-x-1.5 ml-2";
                        var shown = tbl.members.slice(0, 4);
                        shown.forEach(function (m) {
                            avatars.appendChild(self._avatarNode(m));
                        });
                        if (tbl.members.length > 4) {
                            var more = document.createElement("div");
                            more.className =
                                "shrink-0 rounded-full flex items-center justify-center font-bold text-white h-7 w-7 text-xs bg-slate-600 ring-1 ring-slate-800";
                            more.textContent = "+" + (tbl.members.length - 4);
                            avatars.appendChild(more);
                        }
                        middle.appendChild(avatars);
                    }
                    row.appendChild(middle);

                    var score = document.createElement("span");
                    score.className = "text-2xl font-bold tabular-nums text-crush-pink";
                    score.textContent = entry.total_score + " " + strPts;
                    row.appendChild(score);

                    list.appendChild(row);
                });

                // Individuals
                var indList = this.$refs.individualslist;
                if (!indList) return;
                indList.replaceChildren();
                this.leaderboardIndividuals.forEach(function (player, idx) {
                    var row = document.createElement("div");
                    row.className =
                        "lb-entry flex items-center gap-3 rounded-xl bg-slate-800/60 px-4 py-3 ring-1 ring-white/5";
                    row.style.animationDelay = idx * 0.05 + 0.3 + "s";

                    var rank = document.createElement("span");
                    rank.className = "text-sm font-bold text-gray-400 w-6 text-center";
                    rank.textContent = "#" + (idx + 1);
                    row.appendChild(rank);

                    row.appendChild(
                        self._avatarNode({
                            display_name: player.display_name,
                            initials: player.initials,
                            color: player.color,
                            photo_url: player.photo_url,
                            photo_focus: player.photo_focus,
                        }),
                    );

                    var name = document.createElement("span");
                    name.className = "flex-1 text-sm font-medium text-white";
                    name.textContent = player.display_name;
                    row.appendChild(name);

                    var score = document.createElement("span");
                    score.className = "text-sm font-bold text-crush-pink";
                    score.textContent = player.total_score + " " + strPts;
                    row.appendChild(score);

                    indList.appendChild(row);
                });
            },

            renderFinishedIndividuals: function () {
                var list = this.$refs.finishedindividuals;
                if (!list) return;
                list.replaceChildren();
                var self = this;
                var top5 = this.leaderboardIndividuals.slice(0, 5);
                top5.forEach(function (player, idx) {
                    var row = document.createElement("div");
                    row.className =
                        "flex items-center gap-3 rounded-xl bg-slate-800/60 px-5 py-3.5 ring-1 ring-white/5";

                    var rank = document.createElement("span");
                    rank.className = "text-xl w-8 text-center";
                    rank.textContent = self._getRankIconText(idx);
                    row.appendChild(rank);

                    row.appendChild(
                        self._avatarNode(
                            {
                                display_name: player.display_name,
                                initials: player.initials,
                                color: player.color,
                                photo_url: player.photo_url,
                                photo_focus: player.photo_focus,
                            },
                            "lg",
                        ),
                    );

                    var name = document.createElement("span");
                    name.className = "flex-1 text-lg font-medium text-white";
                    name.textContent = player.display_name;
                    row.appendChild(name);

                    var score = document.createElement("span");
                    score.className = "text-lg font-bold tabular-nums text-crush-pink";
                    score.textContent = player.total_score + " " + strPts;
                    row.appendChild(score);

                    list.appendChild(row);
                });
            },

            // Internal helpers for rank styling
            _getRankColorClass: function (index) {
                if (index === 0) return "text-yellow-400";
                if (index === 1) return "text-gray-300";
                if (index === 2) return "text-amber-600";
                return "text-gray-400";
            },

            _getRankIconText: function (index) {
                if (index === 0) return "\uD83E\uDD47";
                if (index === 1) return "\uD83E\uDD48";
                if (index === 2) return "\uD83E\uDD49";
                return "#" + (index + 1);
            },
        };
    });
});
