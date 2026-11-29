/**
 * Live Quiz Alpine.js CSP-compliant components.
 *
 * Two components:
 *   quizLive  – attendee view (table info, question display, leaderboard, rotate)
 *   quizHost  – host control panel (next question, score tables, rotate, leaderboard)
 *
 * Both use the native WebSocket API – no external libraries.
 */
document.addEventListener("alpine:init", function () {
    // Detect user's language from URL prefix or html lang attribute
    var _quizLang = (function () {
        var match = window.location.pathname.match(/^\/(en|de|fr)\//);
        if (match) return match[1];
        var htmlLang = document.documentElement.lang || "en";
        if (htmlLang.indexOf("de") === 0) return "de";
        if (htmlLang.indexOf("fr") === 0) return "fr";
        return "en";
    })();

    /**
     * Pick the best localized value from a data object.
     * Tries ``key_<lang>`` first, then falls back to ``key``.
     */
    function _localized(obj, key) {
        if (!obj) return "";
        var langKey = key + "_" + _quizLang;
        if (obj[langKey] !== undefined && obj[langKey] !== null) return obj[langKey];
        return obj[key] !== undefined ? obj[key] : "";
    }

    /**
     * Pick the best localized choices array from a data object.
     * Tries ``choices_<lang>`` first, then falls back to ``choices``.
     */
    function _localizedChoices(obj) {
        if (!obj) return [];
        var langKey = "choices_" + _quizLang;
        if (obj[langKey] && obj[langKey].length > 0) return obj[langKey];
        return obj.choices || [];
    }

    /**
     * Load i18n strings from data-i18n attribute on the component root.
     * Falls back to English defaults if not present.
     */
    function _loadI18n(el) {
        var raw = el.getAttribute("data-i18n");
        var defaults = {
            pts: "pts",
            anchor: "Anchor",
            rotator: "Rotator",
            anchorStay: "Anchor (stay at table)",
            rotatorMove: "Rotator (you move!)",
            anchorHere: "Anchor \u2013 stay here",
            rotatorYouMove: "Rotator \u2013 you move!",
            yourTablemates: "Your tablemates",
            table: "Table",
            complete: "complete",
            noMembers: "No members assigned",
            now: "NOW",
            done: "DONE",
            draft: "Draft",
            active: "Active",
            paused: "Paused",
            finished: "Finished",
            consolidatePlan:
                "Reduce {from} → {to} tables. The moves below will run on confirm.",
            consolidateNoOp: "Tables are already consolidated.",
            consolidateMove: "{name}: Table {from} → Table {to} ({role})",
            consolidateFailed: "Consolidation failed.",
            consolidateSuccess: "Tables consolidated.",
            revealingIn: "Revealing in {n}s",
            correct: "Correct!",
            wrong: "Wrong!",
            correctAnswer: "Correct answer: {answer}",
            moveToTable: "Move to Table {n}!",
            stayAtTable: "Stay at your table!",
            moveToNextTable: "Please move to the next table.",
            nextRoundMove: "Next round: you move to Table {n}",
            nextRoundStay: "Next round: you stay at your table",
            nextRoundSoon: "The next round starts soon.",
        };
        if (!raw) return defaults;
        try {
            var parsed = JSON.parse(raw);
            for (var k in defaults) {
                if (!parsed[k]) parsed[k] = defaults[k];
            }
            return parsed;
        } catch (e) {
            return defaults;
        }
    }

    // ========================================================================
    // ATTENDEE COMPONENT
    // ========================================================================
    Alpine.data("quizLive", function () {
        return {
            // Connection
            ws: null,
            connected: false,
            quizId: null,
            reconnectAttempts: 0,

            // Mode
            isQuizNight: false,
            // false on a scoreless evening (Single Parents Night): the table
            // sends one shared answer instead of being graded.
            scoring: true,

            // Shared table answer (scoreless evenings only)
            groupAnswer: "",
            groupAnswerDraft: "",
            answersShown: false,
            _groupAnswerQuestionId: null,

            // State
            screen: "waiting", // waiting | question | review | roundbreak | rotate | finished
            countdown: 0,
            countdownTotal: 30,
            countdownTimer: null,

            // Question
            question: null,
            choices: [],
            selectedIndex: null,
            answered: false,
            lastResult: null,
            questionIndex: 0,
            questionTotal: 0,

            // Table info (quiz night)
            tableNumber: 0,
            tablemates: [],
            personalScore: 0,
            nextTable: null,
            userRole: "",
            tableScoredFeedback: "",
            tableScoredTimer: null,
            _tableScoredCorrect: true,

            // Leaderboard
            tables: [],
            individuals: [],

            // Round info
            roundName: "",
            isBonusRound: false,

            // DATA-02: Track which questions have already contributed to personalScore
            _scoredQuestionIds: {},

            // Error display
            errorMessage: "",
            errorTimer: null,

            // --- Getters (CSP-safe computed properties) ---

            get hasError() {
                return this.errorMessage !== "";
            },
            get isWaiting() {
                return this.screen === "waiting";
            },
            get isQuestion() {
                return this.screen === "question";
            },
            get isLeaderboard() {
                return this.screen === "leaderboard";
            },
            get isRotate() {
                return this.screen === "rotate";
            },
            get isFinished() {
                return this.screen === "finished";
            },
            get isRoundBreak() {
                return this.screen === "roundbreak";
            },
            get isReview() {
                return this.screen === "review";
            },
            get isConnected() {
                return this.connected;
            },
            get isDisconnected() {
                return !this.connected;
            },
            get connectionLabel() {
                if (!this._i18n) return "";
                return this.connected
                    ? this._i18n.connected
                    : this._i18n.reconnecting;
            },
            get connectionDotClass() {
                return this.connected ? "text-green-400" : "text-red-400";
            },
            get hasAnswered() {
                return this.answered;
            },
            get hasSelected() {
                return this.selectedIndex !== null;
            },
            get showAnswerControls() {
                return !this.isQuizNight;
            },
            get showGroupAnswer() {
                return !this.scoring && this.tableNumber > 0 && !!this.question;
            },
            get hasGroupAnswer() {
                return this.groupAnswer !== "";
            },
            get hasNoGroupAnswer() {
                return this.groupAnswer === "";
            },
            get cannotSendGroupAnswer() {
                var draft = (this.groupAnswerDraft || "").trim();
                return !this.connected || draft === "" || draft === this.groupAnswer;
            },
            get hasTableInfo() {
                return this.isQuizNight && this.tableNumber > 0;
            },
            // True when the next round seats this player at another table.
            get willMove() {
                return this.nextTable !== null && this.nextTable !== this.tableNumber;
            },
            // Shown between rounds, before the host rotates: where this player
            // sits next. `nextTable` is the server's seating for the next
            // round; it is null on a quiz without rotation.
            get roundBreakMessage() {
                if (!this._i18n) return "";
                if (this.nextTable === null) return this._i18n.nextRoundSoon;
                if (!this.willMove) return this._i18n.nextRoundStay;
                return this._i18n.nextRoundMove.replace("{n}", this.nextTable);
            },
            get hasTableScoredFeedback() {
                return this.tableScoredFeedback !== "";
            },

            get questionText() {
                return this.question ? _localized(this.question, "text") : "";
            },
            get pointsLabel() {
                if (!this.question) return "";
                var pts = this.question.points + " " + this._i18n.pts;
                if (this.isBonusRound) return pts + " (x2 BONUS)";
                return pts;
            },
            get roundTitle() {
                return this.roundName;
            },
            get questionProgress() {
                if (!this.questionTotal) return "";
                return this.questionIndex + 1 + " / " + this.questionTotal;
            },
            get countdownDisplay() {
                return this.countdown + "s";
            },
            get timerBarStyle() {
                var pct =
                    this.countdownTotal > 0
                        ? (this.countdown / this.countdownTotal) * 100
                        : 0;
                return "width: " + pct + "%";
            },
            get feedbackClass() {
                if (!this.lastResult) return "bg-slate-700";
                return this.lastResult.is_correct
                    ? "bg-green-900/50 text-green-300"
                    : "bg-red-900/50 text-red-300";
            },
            get feedbackText() {
                if (!this.lastResult) return "";
                return this.lastResult.is_correct
                    ? this._i18n.correct
                    : this._i18n.wrong;
            },
            get pointsFeedback() {
                if (!this.lastResult) return "";
                if (this.lastResult.is_correct) {
                    return "+" + this.lastResult.points_earned + " " + this._i18n.pts;
                }
                return this._i18n.correctAnswer.replace(
                    "{answer}",
                    this.lastResult.correct_answer || "",
                );
            },
            get tableLabel() {
                return "T" + this.tableNumber;
            },
            get personalScoreLabel() {
                return this.personalScore + " " + this._i18n.pts;
            },
            get hasPersonalScore() {
                return this.personalScore > 0;
            },
            get roleLabel() {
                if (this.userRole === "anchor") return this._i18n.anchorStay;
                if (this.userRole === "rotator") return this._i18n.rotatorMove;
                return "";
            },
            get rotateMessage() {
                if (!this._i18n) return "";
                if (this.userRole === "anchor") {
                    return this._i18n.stayAtTable;
                }
                if (this.tableNumber) {
                    return this._i18n.moveToTable.replace("{n}", this.tableNumber);
                }
                return this._i18n.moveToNextTable;
            },
            get tableScoredFeedbackClass() {
                if (this._tableScoredCorrect) {
                    return "bg-green-900/50 text-green-300";
                }
                return "bg-red-900/50 text-red-300";
            },
            get hasIndividualScores() {
                return this.individuals.length > 0;
            },
            get hasLeaderboardData() {
                return this.tables.length > 0;
            },
            get showStandingsPanel() {
                return this.hasLeaderboardData && !this.isQuestion && !this.isFinished;
            },
            get liveAnnouncement() {
                if (!this._i18n) return "";
                if (!this.connected) return this._i18n.reconnecting;
                if (this.isQuestion) {
                    return [this.questionProgress, this.questionText]
                        .filter(Boolean)
                        .join(". ");
                }
                if (this.isRotate) return this.rotateMessage;
                if (this.isRoundBreak) return this.roundBreakMessage;
                if (this.isReview && this.tableScoredFeedback) {
                    return this.tableScoredFeedback;
                }
                return this.connectionLabel;
            },

            // --- Init ---

            init: function () {
                this._root = this.$el;
                this._i18n = _loadI18n(this.$el);
                this.quizId = this.$el.getAttribute("data-quiz-id");
                this.isQuizNight = this.$el.getAttribute("data-quiz-night") === "true";
                this.scoring = this.$el.getAttribute("data-scoring") !== "false";
                var tn = this.$el.getAttribute("data-table-number");
                if (tn) this.tableNumber = parseInt(tn, 10);
                var role = this.$el.getAttribute("data-user-role");
                if (role) this.userRole = role;
                // Parse initial tablemates from server
                var tmAttr = this.$el.getAttribute("data-tablemates");
                if (tmAttr) {
                    try {
                        this.tablemates = JSON.parse(tmAttr);
                    } catch (e) {}
                }
                // Check if quiz is already finished (server-side status)
                var initStatus = this.$el.getAttribute("data-quiz-status");
                if (initStatus === "finished") {
                    this.screen = "finished";
                }
                this.connectWebSocket();
                if (this.isQuizNight) {
                    this._renderRoleBadge();
                    this._renderTablemates();
                    this._renderCoachTables();
                    this.fetchAssignment();
                }
                // Tear down media playback whenever we leave the question
                // screen so audio/video/iframe embeds don't bleed into review,
                // leaderboard, pause, or finished screens.
                var self = this;
                this.$watch("screen", function (val) {
                    if (val !== "question" && window.QuizMedia) {
                        window.QuizMedia.clear(self.$refs.media);
                    }
                });
            },

            fetchAssignment: function (retries) {
                if (retries === undefined) retries = 2;
                var self = this;
                fetch("/api/quiz/" + this.quizId + "/my-assignment/", {
                    credentials: "same-origin",
                })
                    .then(function (r) {
                        if (!r.ok) throw r;
                        return r.json();
                    })
                    .then(function (data) {
                        // Assign every field rather than guarding on
                        // truthiness. A guard can only ever *set* a value, so
                        // it was fine while a seat could only be taken or
                        // moved — but a player can now be un-seated (#708),
                        // and a removed player kept showing the table they had
                        // left, its tablemates and their role, at an event they
                        // are no longer marked as attending. The empty values
                        // here match the component's own initial state.
                        self.tableNumber = data.table_number || 0;
                        self.userRole = data.role || "";
                        self._renderRoleBadge();
                        self.tablemates = data.tablemates || [];
                        self._renderTablemates();
                        if (data.personal_score !== undefined)
                            self.personalScore = data.personal_score;
                        self.nextTable = data.next_table || null;
                    })
                    .catch(function () {
                        if (retries > 0) {
                            setTimeout(function () {
                                self.fetchAssignment(retries - 1);
                            }, 2000);
                        } else {
                            self.showError(
                                "Could not load table assignment. Please reload.",
                            );
                        }
                    });
            },

            // --- WebSocket ---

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
                this.ws = new WebSocket(url);

                this.ws.onopen = function () {
                    self.connected = true;
                    // Re-fetch table assignment on reconnect (not first connect)
                    if (self.reconnectAttempts > 0 && self.isQuizNight) {
                        self.fetchAssignment();
                    }
                    self.reconnectAttempts = 0; // Reset AFTER the check
                };

                this.ws.onclose = function () {
                    self.connected = false;
                    // RESIL-01: Cap reconnect attempts to avoid infinite polling
                    if (self.reconnectAttempts >= 20) {
                        self.showError("Connection lost. Please refresh the page.");
                        return;
                    }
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
                    var msg = JSON.parse(event.data);
                    self.handleMessage(msg);
                };
            },

            handleMessage: function (msg) {
                var type = msg.type;
                var data = msg.data;

                if (type === "quiz.state") {
                    if (typeof data.table_rotation === "boolean")
                        this.isQuizNight = data.table_rotation;
                    else if (data.event_type)
                        this.isQuizNight = data.event_type === "quiz_night";
                    if (typeof data.scoring === "boolean") this.scoring = data.scoring;
                    // Process leaderboard data for any state (persistent panel)
                    if (data.leaderboard) {
                        this.tables = data.leaderboard.tables || [];
                        this.individuals = data.leaderboard.individuals || [];
                    }
                    if (data.status === "finished") {
                        // Quiz already finished — show finished screen with leaderboard
                        this.screen = "finished";
                        this._renderTableLeaderboard();
                        this._renderIndividualLeaderboard();
                    } else if (data.status === "active" && data.round_complete) {
                        // Reload or reconnect between rounds: the server still
                        // holds the round's last question, but it is over.
                        if (data.current_round) {
                            this.roundName = _localized(data.current_round, "title");
                            this.isBonusRound = data.current_round.is_bonus || false;
                        }
                        this._enterRoundBreak();
                        this._renderTableLeaderboard();
                        this._renderIndividualLeaderboard();
                    } else if (data.status === "active" && data.question) {
                        if (data.current_round) {
                            this.roundName = _localized(data.current_round, "title");
                            this.isBonusRound = data.current_round.is_bonus || false;
                        }
                        this.showQuestion(data);
                        // Restore the table's answer after a reload/reconnect
                        if (typeof data.my_table_answer === "string") {
                            this.groupAnswer = data.my_table_answer;
                            this._setGroupAnswerDraft(data.my_table_answer);
                        }
                        this.answersShown = data.answers_shown === true;
                        // Render persistent leaderboard after question setup
                        this._renderTableLeaderboard();
                        this._renderIndividualLeaderboard();
                    } else {
                        if (data.current_round) {
                            this.roundName = _localized(data.current_round, "title");
                            this.isBonusRound = data.current_round.is_bonus || false;
                        }
                        // The host rotated while this player was offline: the
                        // break is over, and the refetched table is the one
                        // to move to.
                        if (data.status === "active" && this.isRoundBreak) {
                            this.nextTable = null;
                            this.screen = "rotate";
                        }
                        // Render persistent leaderboard
                        this._renderTableLeaderboard();
                        this._renderIndividualLeaderboard();
                    }
                } else if (type === "quiz.question") {
                    // Resume between two rounds re-sends the finished round's
                    // last question: stay on the break.
                    if (data.round_complete) {
                        this._enterRoundBreak();
                    } else {
                        this.showQuestion(data);
                    }
                } else if (type === "quiz.answer_result") {
                    this.lastResult = data;
                } else if (type === "quiz.table_answer") {
                    // Our table's answer was saved (by us or a tablemate).
                    if (this.question && data.question_id === this.question.id) {
                        var draft = (this.groupAnswerDraft || "").trim();
                        // Keep what someone is still typing; otherwise follow
                        // the saved answer.
                        if (draft === "" || draft === this.groupAnswer) {
                            this._setGroupAnswerDraft(data.text);
                        }
                        this.groupAnswer = data.text;
                    }
                } else if (type === "quiz.answers_shown") {
                    if (this.question && data.question_id === this.question.id) {
                        this.answersShown = data.shown === true;
                    }
                } else if (type === "quiz.leaderboard") {
                    this.tables = data.tables || [];
                    this.individuals = data.individuals || [];
                    this._renderTableLeaderboard();
                    this._renderIndividualLeaderboard();
                    // Spotlight: scroll persistent panel into view when host triggers it
                    if (data.spotlight) {
                        var panel = this.$refs.tableboard_persistent;
                        if (panel) panel.scrollIntoView({ behavior: "smooth" });
                    }
                } else if (type === "quiz.rotate") {
                    // Defensive: finished state may arrive via quiz.rotate
                    if (data.finished || data.status === "finished") {
                        if (data.leaderboard) {
                            this.tables = data.leaderboard.tables || [];
                            this.individuals = data.leaderboard.individuals || [];
                        }
                        this.screen = "finished";
                        this._renderTableLeaderboard();
                        this._renderIndividualLeaderboard();
                        return;
                    }
                    // Show the table announced during the break straight away;
                    // the refetch below confirms it and loads the tablemates.
                    if (this.nextTable) {
                        this.tableNumber = this.nextTable;
                        this.nextTable = null;
                    }
                    if (this.isQuizNight) {
                        this.fetchAssignment();
                    }
                    if (data.round_title)
                        this.roundName = _localized(data, "round_title");
                    if (data.is_bonus !== undefined) this.isBonusRound = data.is_bonus;
                    this.screen = "rotate";
                } else if (type === "quiz.status") {
                    if (data.status === "finished") {
                        if (data.leaderboard) {
                            this.tables = data.leaderboard.tables || [];
                            this.individuals = data.leaderboard.individuals || [];
                        }
                        this.screen = "finished";
                        this._renderTableLeaderboard();
                        this._renderIndividualLeaderboard();
                    } else if (data.status === "round_complete") {
                        this._enterRoundBreak();
                    } else if (data.status === "paused" && this.screen === "finished") {
                        // Host reopened a finished quiz: leave the final-results
                        // view. The resumed question moves the screen on again.
                        this.screen = "waiting";
                    }
                    // Start broadcasts the first round here; nothing else
                    // carries its title to the player header.
                    if (data.current_round) {
                        this.roundName = _localized(data.current_round, "title");
                        this.isBonusRound = data.current_round.is_bonus || false;
                    }
                } else if (type === "quiz.table_scored") {
                    // Scoring in progress — no correctness info yet (deferred until all tables scored)
                    this.tableScoredFeedback = "";
                } else if (type === "quiz.reveal_scores") {
                    // All tables scored — reveal correct/incorrect to attendees
                    // Stop the countdown timer
                    if (this.countdownTimer) {
                        clearInterval(this.countdownTimer);
                        this.countdownTimer = null;
                    }
                    // DATA-02: Skip if we already counted this question's score
                    var revealQId = data.question_id;
                    if (revealQId && this._scoredQuestionIds[revealQId]) {
                        // Already processed — skip to avoid double-counting
                    } else {
                        if (revealQId) this._scoredQuestionIds[revealQId] = true;
                        var results = data.results || [];
                        for (var ri = 0; ri < results.length; ri++) {
                            if (results[ri].table_number === this.tableNumber) {
                                var r = results[ri];
                                this._tableScoredCorrect = r.is_correct;
                                if (r.is_correct) {
                                    var pts = r.points_awarded || 0;
                                    this.tableScoredFeedback =
                                        "+" + pts + " " + this._i18n.pts + "!";
                                    this.personalScore += pts;
                                } else {
                                    this.tableScoredFeedback = "Incorrect";
                                }
                                break;
                            }
                        }
                    }
                    // The review shows the question again, with the hidden word
                    // of a {{word}} question filled in (it is on this message only)
                    this._renderQuestionCopy(
                        this.$refs.reviewCopy,
                        _localized(data, "revealed_segments"),
                    );
                    // Transition to review screen — persistent until next question
                    this.screen = "review";
                    // Clear any previous auto-hide timer (feedback stays until next question)
                    if (this.tableScoredTimer) {
                        clearTimeout(this.tableScoredTimer);
                        this.tableScoredTimer = null;
                    }
                } else if (type === "quiz.table_score") {
                    // Legacy table score update
                } else if (type === "quiz.table_update") {
                    // New person checked in at this table — refresh tablemates
                    this.fetchAssignment();
                } else if (
                    type === "quiz.table_dissolved" ||
                    type === "quiz.tables_consolidated"
                ) {
                    // Seating was rebuilt: this table and the next one may
                    // both have changed.
                    if (this.isQuizNight) this.fetchAssignment();
                } else if (type === "quiz.my_assignment") {
                    // Sent on connect/reconnect so the user sees the
                    // correct table immediately even if they missed a
                    // rotate broadcast during a network blip.
                    if (data.table_number) {
                        this.tableNumber = data.table_number;
                    }
                    if (data.role !== undefined) {
                        this.userRole = data.role;
                    }
                    // Refetch to repopulate tablemates list for the new table.
                    if (this.isQuizNight) {
                        this.fetchAssignment();
                    }
                } else if (type === "quiz.error") {
                    this.showError(data.message || "An error occurred");
                }
            },

            showError: function (message) {
                var self = this;
                this.errorMessage = message;
                if (this.errorTimer) clearTimeout(this.errorTimer);
                this.errorTimer = setTimeout(function () {
                    self.errorMessage = "";
                }, 5000);
            },

            // Between two rounds: the round is over and the host has not
            // rotated yet. Tell the player where they sit next.
            _enterRoundBreak: function () {
                if (this.countdownTimer) {
                    clearInterval(this.countdownTimer);
                    this.countdownTimer = null;
                }
                this.screen = "roundbreak";
                // Seating for the next round can be rebuilt up to the rotation
                // (late arrival, merged tables), so ask again now.
                if (this.isQuizNight) this.fetchAssignment();
            },

            showQuestion: function (data) {
                this.question = data.question || data;
                this.choices = _localizedChoices(this.question);
                this.questionIndex = data.index || 0;
                this.questionTotal = data.total || 0;
                this.countdownTotal = data.time || 30;
                if (data.time_remaining !== undefined) {
                    this.countdown = data.time_remaining;
                } else {
                    this.countdown = this.countdownTotal;
                }
                this.selectedIndex = null;
                this.answered = false;
                this.lastResult = null;
                // A new question starts with an empty table answer.
                var newId = this.question && this.question.id;
                if (newId !== this._groupAnswerQuestionId) {
                    this._groupAnswerQuestionId = newId;
                    this.groupAnswer = "";
                    this._setGroupAnswerDraft("");
                    this.answersShown = false;
                }
                this.isBonusRound = data.is_bonus || false;
                // Clear review screen feedback from previous question
                this.tableScoredFeedback = "";
                if (this.tableScoredTimer) {
                    clearTimeout(this.tableScoredTimer);
                    this.tableScoredTimer = null;
                }
                this.screen = "question";
                this._renderChoices();
                this._renderQuestionCopy(this.$refs.questionCopy);
                this._renderMedia();
                this.startCountdown();
            },

            // Question text with its hidden word drawn as an animated blank;
            // `segments` (reveal only) fills the blank with the real word.
            _renderQuestionCopy: function (el, segments) {
                if (window.QuizBlanks) {
                    window.QuizBlanks.render(el, this.questionText, segments);
                }
            },

            _renderMedia: function () {
                var container = this.$refs.media;
                if (!container) return;
                var media = this.question && this.question.media;
                if (window.QuizMedia) {
                    window.QuizMedia.render(container, media, {
                        size: "player",
                        loadingLabel: this._i18n.loadingMedia,
                        unavailableLabel: this._i18n.mediaUnavailable,
                        mediaLabel: this._i18n.mediaLabel,
                    });
                }
            },

            startCountdown: function () {
                var self = this;
                if (this.countdownTimer) clearInterval(this.countdownTimer);
                this.countdownTimer = setInterval(function () {
                    self.countdown--;
                    if (self.countdown <= 0) {
                        clearInterval(self.countdownTimer);
                        self.countdownTimer = null;
                    }
                }, 1000);
            },

            // --- User actions (legacy, non-quiz-night only) ---

            selectAnswerFromEl: function () {
                if (this.answered) return;
                var index = parseInt(this.$el.getAttribute("data-choice-index"), 10);
                this.selectedIndex = index;
                this._updateChoiceButtons();
            },

            // The CSP build of Alpine has no x-model: the textarea reports
            // its text through x-on:input and is written through its ref.
            onGroupAnswerInput: function () {
                this.groupAnswerDraft = this.$el.value;
            },

            _setGroupAnswerDraft: function (text) {
                this.groupAnswerDraft = text;
                var input = this.$refs.groupAnswerInput;
                if (input) input.value = text;
            },

            // Scoreless evening: send (or replace) the table's shared answer.
            submitGroupAnswer: function () {
                if (this.cannotSendGroupAnswer || !this.question || !this.ws) return;
                this.ws.send(
                    JSON.stringify({
                        action: "submit_table_answer",
                        question_id: this.question.id,
                        text: this.groupAnswerDraft.trim(),
                    }),
                );
            },

            submitAnswer: function () {
                if (this.answered || this.selectedIndex === null || !this.question)
                    return;
                this.answered = true;

                var choice = this.choices[this.selectedIndex];
                this.ws.send(
                    JSON.stringify({
                        action: "table_answer",
                        question_id: this.question.id,
                        answer: choice.text,
                    }),
                );
            },

            _updateChoiceButtons: function () {
                var buttons = this._root.querySelectorAll(".quiz-choice-btn");
                for (var i = 0; i < buttons.length; i++) {
                    var idx = parseInt(
                        buttons[i].getAttribute("data-choice-index"),
                        10,
                    );
                    buttons[i].classList.remove(
                        "is-selected",
                        "is-correct",
                        "is-wrong",
                    );
                    if (!this.isQuizNight) {
                        if (this.answered && this.selectedIndex === idx) {
                            if (this.lastResult && this.lastResult.is_correct) {
                                buttons[i].classList.add("is-correct");
                            } else if (this.lastResult && !this.lastResult.is_correct) {
                                buttons[i].classList.add("is-wrong");
                            } else {
                                buttons[i].classList.add("is-selected");
                            }
                        } else if (this.selectedIndex === idx) {
                            buttons[i].classList.add("is-selected");
                        }
                    }
                }
            },

            // --- DOM rendering (CSP-safe replacements for x-for) ---

            _renderChoices: function () {
                var container = this.$refs.choices;
                if (!container) return;
                container.innerHTML = "";
                var self = this;
                for (var i = 0; i < this.choices.length; i++) {
                    var btn = document.createElement(
                        this.isQuizNight ? "div" : "button",
                    );
                    btn.setAttribute("data-choice-index", String(i));
                    btn.className = "quiz-choice quiz-choice-btn";

                    var key = document.createElement("span");
                    key.className = "quiz-choice__key";
                    key.setAttribute("aria-hidden", "true");
                    key.textContent = String.fromCharCode(65 + i);
                    btn.appendChild(key);

                    var copy = document.createElement("span");
                    copy.className = "quiz-choice__text";
                    copy.textContent = this.choices[i].text;
                    btn.appendChild(copy);

                    if (!this.isQuizNight) {
                        btn.type = "button";
                        btn.addEventListener("click", function () {
                            if (self.answered) return;
                            var index = parseInt(
                                this.getAttribute("data-choice-index"),
                                10,
                            );
                            self.selectedIndex = index;
                            self._updateChoiceButtons();
                        });
                    }
                    container.appendChild(btn);
                }
            },

            _renderRoleBadge: function () {
                var container = this.$refs.rolebadge;
                if (!container) return;
                container.innerHTML = "";
                if (!this.userRole) return;
                var badge = document.createElement("span");
                if (this.userRole === "anchor") {
                    badge.className =
                        "quiz-player-role inline-flex items-center gap-1 rounded-full bg-blue-900/40 px-3 py-1 text-xs font-medium text-blue-300";
                    badge.setAttribute("aria-label", this._i18n.anchorHere);
                    badge.textContent = "\u{1F4CC} " + this._i18n.anchor;
                } else {
                    badge.className =
                        "quiz-player-role inline-flex items-center gap-1 rounded-full bg-amber-900/40 px-3 py-1 text-xs font-medium text-amber-300";
                    badge.setAttribute("aria-label", this._i18n.rotatorYouMove);
                    badge.textContent = "\u{1F504} " + this._i18n.rotator;
                }
                container.appendChild(badge);
            },

            _renderTablemates: function () {
                var container = this.$refs.tablemates;
                if (!container) return;
                container.innerHTML = "";
                if (this.tablemates.length === 0) return;

                var label = document.createElement("p");
                label.className =
                    "mb-2 text-xs font-semibold uppercase tracking-wider text-gray-500";
                label.textContent = this._i18n.yourTablemates;
                container.appendChild(label);

                var list = document.createElement("div");
                list.className = "space-y-1";
                for (var i = 0; i < this.tablemates.length; i++) {
                    var m = this.tablemates[i];
                    var row = document.createElement("div");
                    row.className =
                        "flex items-center justify-between rounded-lg bg-slate-700/40 px-3 py-2";

                    var nameSpan = document.createElement("span");
                    nameSpan.className = "text-sm text-gray-200";
                    nameSpan.textContent = m.display_name;
                    row.appendChild(nameSpan);

                    if (m.role) {
                        var roleBadge = document.createElement("span");
                        if (m.role === "anchor") {
                            roleBadge.className =
                                "rounded-full bg-blue-900/30 px-2 py-0.5 text-xs text-blue-400";
                            roleBadge.textContent = "\u{1F4CC} " + this._i18n.anchor;
                        } else {
                            roleBadge.className =
                                "rounded-full bg-amber-900/30 px-2 py-0.5 text-xs text-amber-400";
                            roleBadge.textContent = "\u{1F504} " + this._i18n.rotator;
                        }
                        row.appendChild(roleBadge);
                    }

                    list.appendChild(row);
                }
                container.appendChild(list);
            },

            _renderTableLeaderboard: function () {
                // Render into finished screen and persistent panel containers
                this._renderTableLeaderboardInto(this.$refs.tableboard);
                this._renderTableLeaderboardInto(this.$refs.tableboard_persistent);
            },

            _renderTableLeaderboardInto: function (container) {
                if (!container) return;
                container.innerHTML = "";
                for (var i = 0; i < this.tables.length; i++) {
                    var row = document.createElement("div");
                    row.className =
                        "flex items-center justify-between rounded-xl bg-slate-800 p-4";

                    var left = document.createElement("div");
                    left.className = "flex items-center gap-3";

                    var rank = document.createElement("span");
                    rank.className =
                        "flex h-8 w-8 items-center justify-center rounded-full bg-crush-purple/30 text-sm font-bold text-crush-purple";
                    rank.textContent = "#" + (i + 1);

                    var label = document.createElement("span");
                    label.className = "font-medium text-white";
                    label.textContent =
                        this._i18n.table + " " + this.tables[i].table_number;

                    left.appendChild(rank);
                    left.appendChild(label);

                    var score = document.createElement("span");
                    score.className = "font-bold text-crush-pink";
                    score.textContent =
                        this.tables[i].total_score + " " + this._i18n.pts;

                    row.appendChild(left);
                    row.appendChild(score);
                    container.appendChild(row);
                }
            },

            _renderIndividualLeaderboard: function () {
                // Render into finished screen and persistent panel containers
                this._renderIndividualLeaderboardInto(this.$refs.playerboard);
                this._renderIndividualLeaderboardInto(
                    this.$refs.playerboard_persistent,
                );
            },

            _renderIndividualLeaderboardInto: function (container) {
                if (!container) return;
                container.innerHTML = "";
                for (var i = 0; i < this.individuals.length; i++) {
                    var row = document.createElement("div");
                    row.className =
                        "flex items-center justify-between rounded-lg bg-slate-800/50 px-4 py-2";

                    var name = document.createElement("span");
                    name.className = "text-sm text-gray-300";
                    name.textContent = this.individuals[i].display_name;

                    var score = document.createElement("span");
                    score.className = "text-sm font-medium text-crush-pink";
                    score.textContent =
                        this.individuals[i].total_score + " " + this._i18n.pts;

                    row.appendChild(name);
                    row.appendChild(score);
                    container.appendChild(row);
                }
            },

            _renderCoachTables: function () {
                var container = this.$refs.coachtables;
                if (!container) return;
                var dataAttr = container.getAttribute("data-all-tables");
                if (!dataAttr) return;
                var allTables;
                try {
                    allTables = JSON.parse(dataAttr);
                } catch (e) {
                    return;
                }
                container.innerHTML = "";
                for (var i = 0; i < allTables.length; i++) {
                    var t = allTables[i];
                    var card = document.createElement("div");
                    card.className =
                        "rounded-lg bg-slate-700/50 p-3 ring-1 ring-white/5";

                    var header = document.createElement("div");
                    header.className = "mb-2 flex items-center justify-between";

                    var titleWrap = document.createElement("div");
                    titleWrap.className = "flex items-center gap-2";

                    var numBadge = document.createElement("span");
                    numBadge.className =
                        "flex h-8 w-8 items-center justify-center rounded-lg bg-crush-purple/20 text-sm font-bold text-crush-purple";
                    numBadge.textContent = "T" + t.table_number;

                    var title = document.createElement("span");
                    title.className = "font-semibold text-white";
                    title.textContent = this._i18n.table + " " + t.table_number;

                    titleWrap.appendChild(numBadge);
                    titleWrap.appendChild(title);

                    var scoreBadge = document.createElement("span");
                    scoreBadge.className =
                        "rounded-full bg-crush-pink/20 px-2 py-0.5 text-xs font-medium text-crush-pink";
                    scoreBadge.textContent = t.total_score + " " + this._i18n.pts;

                    header.appendChild(titleWrap);
                    header.appendChild(scoreBadge);
                    card.appendChild(header);

                    var memberList = document.createElement("div");
                    memberList.className = "space-y-1";

                    for (var j = 0; j < t.members.length; j++) {
                        var m = t.members[j];
                        var memberRow = document.createElement("div");
                        memberRow.className =
                            "flex items-center justify-between text-sm";

                        var nameSpan = document.createElement("span");
                        nameSpan.className = "text-gray-300";
                        nameSpan.textContent = m.display_name;
                        memberRow.appendChild(nameSpan);

                        if (m.role) {
                            var roleBadge = document.createElement("span");
                            if (m.role === "anchor") {
                                roleBadge.className =
                                    "rounded-full bg-blue-900/40 px-2 py-0.5 text-xs text-blue-300";
                                roleBadge.textContent =
                                    "\u{1F4CC} " + this._i18n.anchor;
                            } else {
                                roleBadge.className =
                                    "rounded-full bg-amber-900/40 px-2 py-0.5 text-xs text-amber-300";
                                roleBadge.textContent =
                                    "\u{1F504} " + this._i18n.rotator;
                            }
                            memberRow.appendChild(roleBadge);
                        }

                        memberList.appendChild(memberRow);
                    }

                    card.appendChild(memberList);
                    container.appendChild(card);
                }
            },

            // Cleanup
            destroy: function () {
                if (this.countdownTimer) clearInterval(this.countdownTimer);
                if (this.tableScoredTimer) clearTimeout(this.tableScoredTimer);
                if (this._tableInterval) clearInterval(this._tableInterval);
                if (this.ws) this.ws.close();
            },
        };
    });

    // ========================================================================
    // HOST COMPONENT (formerly quizCoach)
    // ========================================================================
    Alpine.data("quizHost", function () {
        return {
            // Connection
            ws: null,
            connected: false,
            quizId: null,
            reconnectAttempts: 0,

            // State
            status: "draft",
            isQuizNight: false,
            // False only on a scoreless evening (Single Parents Night): no
            // table grading gate. Quiz nights always keep scoring on.
            scoring: true,
            // Scoreless evenings: the tables' shared answers to the current
            // question ({ table_number: text }) and whether they are on the
            // projector.
            groupAnswers: {},
            groupAnswersQuestionId: null,
            answersShown: false,
            selectedRoundId: null,
            currentQuestion: null,
            currentRound: null,
            questionIdx: 0,
            questionCount: 0,
            isBonusRound: false,
            roundComplete: false,

            // Guided flow: round list with statuses
            rounds: [], // [{ id, title, sort_order, is_bonus, question_count, status: 'done'|'current'|'upcoming' }]
            isLastRound: false, // Set when round completes and no more rounds exist

            // Scoring
            tableCount: 0,
            scoredTables: {}, // { tableId: "pending"|"scored"|true|false }
            scoringQuestionId: null,
            scoredCount: 0,
            totalTables: 0,
            // The host's own choice per table for the current question
            // ({ tableId: true|false }). The server's table_scored broadcast
            // carries no correctness, so this is the only record of it.
            myChoices: {},
            // The tap that would complete the set is held here for a few
            // seconds before it is sent: { tableId, isCorrect, questionId }.
            heldScore: null,
            holdSecondsLeft: 0,
            _holdTimer: null,

            // Table overview (who sits where)
            tableMembers: [], // [{ table_number, members: [{display_name, role}], total_score }]
            _currentRoundNumber: 0, // Rotation round number for table API

            // Leaderboard
            tables: [],

            // Confirmation state
            confirmingEnd: false,
            _confirmTimer: null,
            confirmingReset: false,
            confirmingRehearsalReset: false,
            _confirmResetTimer: null,
            confirmingReopen: false,
            _confirmReopenTimer: null,

            // Consolidation (compact tables after no-shows)
            consolidationPreview: null,
            consolidationLoading: false,

            // Error / feedback
            errorMessage: "",
            errorTimer: null,

            // --- Getters ---

            get hasError() {
                return this.errorMessage !== "";
            },
            get isConnected() {
                return this.connected;
            },
            get isDisconnected() {
                return !this.connected;
            },
            get hostConnectionLabel() {
                if (!this._i18n) return "";
                return this.connected
                    ? this._i18n.connected
                    : this._i18n.disconnected;
            },
            get hostConnectionDotClass() {
                return this.connected ? "text-green-400" : "text-red-400";
            },
            get showQuizNight() {
                return this.isQuizNight;
            },
            get canStart() {
                return this.status === "draft";
            },
            get canResume() {
                return this.status === "paused";
            },
            get canPause() {
                return this.status === "active";
            },
            get canEnd() {
                return this.status === "active" || this.status === "paused";
            },
            get isFinished() {
                return this.status === "finished";
            },
            get isRoundComplete() {
                return this.roundComplete;
            },
            get canRotate() {
                return this.isQuizNight && this.roundComplete && !this.isLastRound;
            },
            get canConsolidate() {
                // Only meaningful before the quiz starts. Coach decides when no-shows are final.
                return this.isQuizNight && this.status === "draft";
            },
            get hasConsolidationPreview() {
                return this.consolidationPreview !== null;
            },
            get hasConsolidationWarnings() {
                if (this.consolidationPreview && this.consolidationPreview.edited) {
                    return true;
                }
                return (
                    this.consolidationPreview !== null &&
                    Array.isArray(this.consolidationPreview.warnings) &&
                    this.consolidationPreview.warnings.length > 0
                );
            },
            get consolidationWarningText() {
                // Bound with x-text (textContent), so server text is never parsed as HTML.
                if (this.consolidationPreview && this.consolidationPreview.edited) {
                    // The server cannot preview an edited layout, so do not show
                    // warnings that belong to the automatic plan as if current.
                    return this._i18n.consolidateEditedNote;
                }
                if (!this.hasConsolidationWarnings) return "";
                return this.consolidationPreview.warnings.join(" ");
            },
            get hasConsolidationMoves() {
                return (
                    this.consolidationPreview !== null &&
                    Array.isArray(this.consolidationPreview.moves) &&
                    this.consolidationPreview.moves.length > 0
                );
            },
            get canApplyConsolidation() {
                return (
                    this.consolidationPreview !== null &&
                    this.consolidationPreview.changed === true
                );
            },
            get consolidationSummary() {
                if (this.consolidationPreview === null) return "";
                var p = this.consolidationPreview;
                if (p.changed) {
                    return this._i18n.consolidatePlan
                        .replace("{from}", p.current_num_tables)
                        .replace("{to}", p.new_num_tables);
                }
                return this._i18n.consolidateNoOp;
            },
            get consolidationReason() {
                if (this.consolidationPreview && this.consolidationPreview.reason) {
                    return this.consolidationPreview.reason;
                }
                return "";
            },
            get isConsolidating() {
                return this.consolidationLoading;
            },
            get isNotConsolidating() {
                return !this.consolidationLoading;
            },
            get allTablesScored() {
                return this.totalTables > 0 && this.scoredCount >= this.totalTables;
            },
            get showNextQuestion() {
                if (this.status !== "active") return false;
                if (this.roundComplete || this.isFinished) return false;
                // In quiz night mode, block advancing until all tables are scored
                if (
                    this.isQuizNight &&
                    this.scoring &&
                    this.hasCurrentQuestion &&
                    !this.allTablesScored
                )
                    return false;
                return true;
            },
            get hasCurrentQuestion() {
                return this.currentQuestion !== null;
            },
            get hasLeaderboard() {
                return this.tables.length > 0;
            },
            get hasNoLeaderboard() {
                return this.tables.length === 0;
            },
            get scoringProgress() {
                return this.scoredCount + " / " + this.totalTables;
            },
            get showGroupAnswers() {
                return !this.scoring && this.hasCurrentQuestion;
            },
            get groupAnswerCount() {
                return Object.keys(this.groupAnswers).length;
            },
            get groupAnswerProgress() {
                var total = this.totalTables || this.tableCount || 0;
                return this.groupAnswerCount + " / " + total;
            },
            get hasGroupAnswers() {
                return this.groupAnswerCount > 0;
            },
            get hasNoGroupAnswers() {
                return this.groupAnswerCount === 0;
            },
            get canShowAnswers() {
                return this.connected && !this.answersShown;
            },
            get canHideAnswers() {
                return this.connected && this.answersShown;
            },
            get showScoringGrid() {
                return this.isQuizNight && this.scoring && this.hasCurrentQuestion;
            },
            get hasTables() {
                return this.totalTables > 0;
            },
            get liveAnnouncement() {
                if (!this._i18n) return "";
                if (!this.connected) return this._i18n.disconnected;
                if (this.roundComplete) return this._i18n.roundComplete;
                if (this.hasCurrentQuestion) {
                    return [
                        this.questionProgress,
                        this.currentQuestionText,
                        this.scoring ? this.scoringProgress : "",
                    ]
                        .filter(Boolean)
                        .join(". ");
                }
                return this.statusText;
            },
            get isBonusLabel() {
                return this.isBonusRound ? "BONUS x2" : "";
            },
            get hasBonusRound() {
                return this.isBonusRound;
            },

            get statusText() {
                var map = {
                    draft: this._i18n.draft,
                    active: this._i18n.active,
                    paused: this._i18n.paused,
                    finished: this._i18n.finished,
                };
                return map[this.status] || this.status;
            },
            get statusBadgeClass() {
                if (this.status === "active") return "bg-green-900/50 text-green-300";
                if (this.status === "paused") return "bg-amber-900/50 text-amber-300";
                if (this.status === "finished") return "bg-slate-700 text-gray-400";
                return "bg-slate-700 text-gray-400";
            },
            get statusDotClass() {
                if (this.status === "active") return "bg-green-400";
                if (this.status === "paused") return "bg-amber-400";
                return "bg-gray-400";
            },
            get currentQuestionText() {
                return this.currentQuestion
                    ? _localized(this.currentQuestion, "text")
                    : "";
            },
            get currentQuestionType() {
                return this.currentQuestion ? this.currentQuestion.question_type : "";
            },
            get currentRoundTitle() {
                return this.currentRound ? _localized(this.currentRound, "title") : "";
            },
            get questionProgress() {
                if (!this.questionCount) return "";
                return "Q" + (this.questionIdx + 1) + " / " + this.questionCount;
            },
            get correctAnswerText() {
                if (!this.currentQuestion) return "";
                // For multiple choice / true false - try localized choices first
                var answersKey = "choices_with_answers_" + _quizLang;
                var answers =
                    this.currentQuestion[answersKey] ||
                    this.currentQuestion.choices_with_answers;
                if (answers) {
                    var correct = [];
                    for (var i = 0; i < answers.length; i++) {
                        var c = answers[i];
                        if (c.is_correct) correct.push(c.text);
                    }
                    return correct.join(", ");
                }
                // For open ended
                var ca = _localized(this.currentQuestion, "correct_answer");
                if (ca) return ca;
                return "";
            },
            get hasCorrectAnswer() {
                return this.correctAnswerText !== "";
            },
            get isConfirmingEnd() {
                return this.confirmingEnd;
            },
            get isNotConfirmingEnd() {
                return !this.confirmingEnd;
            },
            get endQuizBtnClass() {
                if (this.confirmingEnd) {
                    return "bg-red-600 text-white ring-2 ring-red-400 animate-pulse";
                }
                return "bg-red-700/80 text-red-100 hover:bg-red-600";
            },
            get canReset() {
                // Reset wipes every score, so it is only offered once the quiz
                // is over. A paused quiz is resumed, not reset.
                return this.status === "finished";
            },
            get canReopen() {
                return this.status === "finished";
            },
            get isConfirmingReopen() {
                return this.confirmingReopen;
            },
            get isNotConfirmingReopen() {
                return !this.confirmingReopen;
            },
            get reopenQuizBtnClass() {
                if (this.confirmingReopen) {
                    return "bg-amber-600 text-white ring-2 ring-amber-400 animate-pulse";
                }
                return "bg-slate-700 text-amber-200 hover:bg-amber-900/40 ring-1 ring-amber-500/30";
            },
            get isHoldingScore() {
                return this.heldScore !== null;
            },
            get holdLabel() {
                if (this.heldScore === null) return "";
                return this._i18n.revealingIn.replace(
                    "{n}",
                    Math.max(this.holdSecondsLeft, 0),
                );
            },
            get isConfirmingReset() {
                return this.confirmingReset;
            },
            get isNotConfirmingReset() {
                return !this.confirmingReset;
            },
            get resetQuizBtnClass() {
                if (this.confirmingReset) {
                    return "bg-rose-600 text-white ring-2 ring-rose-400 animate-pulse";
                }
                return "bg-slate-700 text-rose-200 hover:bg-rose-900/40 ring-1 ring-rose-500/30";
            },
            // --- Init ---

            init: function () {
                this._root = this.$el;
                this._i18n = _loadI18n(this.$el);
                this.quizId = this.$el.getAttribute("data-quiz-id");
                this.isQuizNight = this.$el.getAttribute("data-quiz-night") === "true";
                this.scoring = this.$el.getAttribute("data-scoring") !== "false";
                var tc = this.$el.getAttribute("data-table-count");
                if (tc) {
                    this.tableCount = parseInt(tc, 10);
                    this.totalTables = this.tableCount;
                }
                // Seed the rotation round from the server so the overview poll
                // asks for the seating the page was rendered with — not round 0.
                var rn = parseInt(this.$el.getAttribute("data-round-number"), 10);
                if (!isNaN(rn)) this._currentRoundNumber = rn;
                // Parse initial table members from server
                var tmAttr = this.$el.getAttribute("data-table-members");
                if (tmAttr) {
                    try {
                        this.tableMembers = JSON.parse(tmAttr);
                    } catch (e) {}
                }
                this.connectWebSocket();
                this._renderTableOverview();
                // Render media stimulus whenever the current question changes
                // (covers quiz.question, quiz.state reconnect, and clear-on-end).
                var self = this;
                this.$watch("currentQuestion", function () {
                    self._renderMedia();
                });
                // Poll table overview for live check-in updates
                if (this.isQuizNight) {
                    this._tableInterval = setInterval(function () {
                        self._fetchTableOverview();
                    }, 5000);
                }
            },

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
                this.ws = new WebSocket(url);

                this.ws.onopen = function () {
                    self.connected = true;
                    self.reconnectAttempts = 0;
                };

                this.ws.onclose = function () {
                    self.connected = false;
                    // RESIL-01: Cap reconnect attempts to avoid infinite polling
                    if (self.reconnectAttempts >= 20) {
                        self.showError("Connection lost. Please refresh the page.");
                        return;
                    }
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
                    var msg = JSON.parse(event.data);
                    self.handleMessage(msg);
                };
            },

            handleMessage: function (msg) {
                var type = msg.type;
                var data = msg.data;

                if (type === "quiz.state") {
                    this.status = data.status;
                    if (typeof data.table_rotation === "boolean")
                        this.isQuizNight = data.table_rotation;
                    else if (data.event_type)
                        this.isQuizNight = data.event_type === "quiz_night";
                    if (typeof data.scoring === "boolean") this.scoring = data.scoring;
                    if (data.current_round) {
                        this.currentRound = data.current_round;
                        this.selectedRoundId = data.current_round.id;
                        this.isBonusRound = data.current_round.is_bonus || false;
                    } else {
                        this.currentRound = null;
                    }
                    if (data.rounds) {
                        this.rounds = data.rounds;
                        // Derive isLastRound: current round has no upcoming rounds after it
                        var hasUpcoming = false;
                        for (var ri = 0; ri < this.rounds.length; ri++) {
                            if (this.rounds[ri].status === "upcoming") {
                                hasUpcoming = true;
                                break;
                            }
                        }
                        this.isLastRound = !hasUpcoming;
                        this._renderRoundButtons();
                        // Resync the rotation round: a rotate broadcast missed
                        // while disconnected would otherwise leave the overview
                        // poll on the old round. `rounds` arrives in the same
                        // (sort_order, pk) order that numbers rotation rounds.
                        if (data.current_round) {
                            for (var rj = 0; rj < this.rounds.length; rj++) {
                                if (this.rounds[rj].id === data.current_round.id) {
                                    this._currentRoundNumber = rj;
                                    break;
                                }
                            }
                        }
                    }
                    if (data.round_complete) {
                        // Reload or reconnect between two rounds. The server
                        // still holds the round's last question, but it is
                        // over: show the banner and Rotate, not that question.
                        this._enterRoundComplete();
                    } else if (data.question) {
                        this.currentQuestion = data.question;
                        this.roundComplete = false;
                        // Restore scoring state for reconnecting coach
                        this._followQuestion(data.question.id);
                        this.questionCount = data.question_count || data.total || 0;
                        this.scoredCount = data.scored_count || 0;
                        this.totalTables = data.total_tables || 0;
                        // A reconnect snapshot replaces the grid, so a tap
                        // held before the drop must not fire against it.
                        this._cancelHold();
                        if (data.scored_tables) {
                            this.scoredTables = data.scored_tables;
                        } else {
                            this.scoredTables = {};
                        }
                        this._updateTableButtons();
                        this._resetGroupAnswers(data.question.id);
                        if (data.answers) this._setGroupAnswers(data.answers);
                        this.answersShown = data.answers_shown === true;
                    } else {
                        this.currentQuestion = null;
                        // Round complete only if active AND we've gone past index 0
                        // (index -1 or 0 means no questions asked yet)
                        this.roundComplete =
                            data.status === "active" && data.question_index > 0;
                    }
                    // STATE-03: Preserve -1 sentinel (|| would coerce it to 0)
                    this.questionIdx =
                        data.question_index !== undefined ? data.question_index : 0;
                    // Process leaderboard data (always-visible standings)
                    if (data.leaderboard) {
                        this.tables = data.leaderboard.tables || [];
                        this._renderTableLeaderboard();
                        this._updateTableScores();
                    }
                } else if (type === "quiz.question" && data.round_complete) {
                    // Resume between two rounds re-sends the finished round's
                    // last question: stay on the round-complete banner.
                    this.status = "active";
                    this._enterRoundComplete();
                } else if (type === "quiz.question") {
                    this.currentQuestion = data;
                    this.questionIdx = data.index || 0;
                    this.questionCount = data.total || 0;
                    this.isBonusRound = data.is_bonus || false;
                    this.status = "active";
                    this.roundComplete = false;
                    this.isLastRound = false;
                    // The payload carries the server scoring state: zeros for a
                    // new question, the real counts when Resume re-broadcasts a
                    // question that was already (fully) scored. Same shapes the
                    // quiz.state path restores.
                    this._followQuestion(data.id);
                    this.scoredTables = data.scored_tables || {};
                    this.scoredCount = data.scored_count || 0;
                    // Initialize totalTables from question broadcast
                    if (data.total_tables !== undefined)
                        this.totalTables = data.total_tables;
                    // Re-enable table buttons for the new question
                    this._updateTableButtons();
                    this._resetGroupAnswers(data.id);
                } else if (type === "quiz.table_answer") {
                    if (data.question_id === this.groupAnswersQuestionId) {
                        var next = {};
                        for (var k in this.groupAnswers) next[k] = this.groupAnswers[k];
                        next[data.table_number] = data.text;
                        this.groupAnswers = next;
                        this._renderGroupAnswers();
                    }
                } else if (type === "quiz.answers_shown") {
                    if (data.question_id === this.groupAnswersQuestionId) {
                        this.answersShown = data.shown === true;
                        if (data.shown && data.answers) this._setGroupAnswers(data.answers);
                    }
                } else if (type === "quiz.leaderboard") {
                    this.tables = data.tables || [];
                    this._renderTableLeaderboard();
                    // Update scores in table overview
                    this._updateTableScores();
                } else if (type === "quiz.status") {
                    if (data.status === "paused" || data.status === "finished") {
                        this._cancelHold();
                    }
                    if (data.status === "round_complete") {
                        this.isLastRound = !!data.is_last_round;
                        this._enterRoundComplete();
                    } else if (data.status) {
                        this.status = data.status;
                    }
                    if (data.total_tables !== undefined)
                        this.totalTables = data.total_tables;
                    if (data.current_round) {
                        this.currentRound = data.current_round;
                        this.selectedRoundId = data.current_round.id;
                        this.isBonusRound = data.current_round.is_bonus || false;
                        this._updateRoundCurrent(data.current_round.id);
                    }
                } else if (type === "quiz.rotate") {
                    // Defensive: finished state may arrive via quiz.rotate
                    if (data.finished || data.status === "finished") {
                        this.status = "finished";
                        return;
                    }
                    // Update round number FIRST so the API fetch below
                    // queries the new round's seating, not the previous one.
                    if (data.round_number !== undefined) {
                        this._currentRoundNumber = data.round_number;
                        this._advanceRoundsByNumber(data.round_number);
                    }
                    if (data.is_bonus !== undefined) this.isBonusRound = data.is_bonus;
                    this.roundComplete = false;
                    this.isLastRound = false;
                    this.currentQuestion = null;
                    // Optimistic render only when the broadcast actually carries
                    // assignments — never wipe the grid to empty just because
                    // the server failed to populate it. The API re-fetch below
                    // will show whatever the server thinks is correct.
                    var hasAssignments =
                        data.assignments && Object.keys(data.assignments).length > 0;
                    if (hasAssignments) {
                        this._rebuildTableMembersFromAssignments(data.assignments);
                        this._renderTableOverview();
                    }
                    // Authoritative refresh from the API: re-pulls table_id,
                    // photos, avatar colors, and rescues us if the broadcast
                    // had empty assignments (e.g. rotation schedule was
                    // missing on the server).
                    this._fetchTableOverview();
                } else if (type === "quiz.table_update") {
                    // A door action changed who is in the room — a scan, a
                    // waitlist promotion or an undone check-in. The overview is
                    // a roster of every table, so refetch it wholesale rather
                    // than trying to patch one table from the payload; the
                    // payload names at most the table that changed, and a
                    // cleanup that freed no current-round seat names none.
                    this._fetchTableOverview();
                } else if (type === "quiz.table_scored") {
                    // Track which tables have been scored (no correctness info yet)
                    if (data.table_id) {
                        this.scoredTables[String(data.table_id)] = "scored";
                        if (data.scored_count !== undefined)
                            this.scoredCount = data.scored_count;
                        if (data.total_tables !== undefined)
                            this.totalTables = data.total_tables;
                        this._updateTableButtons();
                    }
                } else if (type === "quiz.score_hold") {
                    // Another host holds (or undid) the last score.
                    this._followRemoteHold(data);
                } else if (type === "quiz.reveal_scores") {
                    // All tables scored — reveal correct/incorrect
                    this._cancelHold();
                    var results = data.results || [];
                    for (var i = 0; i < results.length; i++) {
                        this.scoredTables[String(results[i].table_id)] =
                            results[i].is_correct;
                    }
                    this._updateTableButtons();
                } else if (type === "quiz.table_dissolved") {
                    // The scoring grid is server-rendered from the
                    // `tables` queryset, so a structural change (a
                    // table going away) needs a hard reload to rebuild
                    // it. Refetching the table overview alone would
                    // leave the scoring grid out of sync.
                    window.location.reload();
                } else if (type === "quiz.tables_consolidated") {
                    // Same reason as quiz.table_dissolved — the scoring grid
                    // is server-rendered from `tables`; reload to rebuild it.
                    // The client that applied it reloads from its own response
                    // path instead (after showing any warnings), so it skips
                    // this immediate reload; every other client still reloads.
                    if (!this._consolidationApplyInFlight) {
                        window.location.reload();
                    }
                } else if (type === "quiz.error") {
                    this.showError(data.message || "An error occurred");
                }
            },

            showError: function (message) {
                var self = this;
                this.errorMessage = message;
                if (this.errorTimer) clearTimeout(this.errorTimer);
                this.errorTimer = setTimeout(function () {
                    self.errorMessage = "";
                }, 5000);
            },

            // --- Host actions ---

            _getCsrfToken: function () {
                // Hidden form input first (works with CSRF_COOKIE_HTTPONLY=True)
                var input = document.querySelector('input[name="csrfmiddlewaretoken"]');
                if (input && input.value) return input.value;
                // Fallback to cookie
                var cookie = document.cookie.split("; ").find(function (row) {
                    return row.startsWith("csrftoken=");
                });
                return cookie ? cookie.split("=")[1] : "";
            },

            _fetchTableOverview: function () {
                var self = this;
                fetch(
                    "/api/quiz/" +
                        this.quizId +
                        "/tables/?round=" +
                        this._currentRoundNumber,
                )
                    .then(function (resp) {
                        return resp.json();
                    })
                    .then(function (data) {
                        self.tableMembers = data;
                        self._renderTableOverview();
                    })
                    .catch(function () {});
            },

            // --- Manual seating: assign an unassigned attendee to a table ---

            assignAttendeeFromEl: function () {
                var btn = this.$el;
                var userId = parseInt(btn.getAttribute("data-user-id"), 10);
                if (!userId) return;
                var sel = document.querySelector(
                    'select[data-assign-select="' + userId + '"]',
                );
                if (!sel) return;
                var tableNumber = parseInt(sel.value, 10);
                if (!tableNumber) return;
                btn.disabled = true;
                var self = this;
                fetch("/api/quiz/" + this.quizId + "/assign-table/", {
                    method: "POST",
                    credentials: "same-origin",
                    headers: {
                        "Content-Type": "application/json",
                        "X-CSRFToken": this._getCsrfToken(),
                    },
                    body: JSON.stringify({
                        user_id: userId,
                        table_number: tableNumber,
                    }),
                })
                    .then(function (resp) {
                        return resp.json().then(function (data) {
                            return { ok: resp.ok, data: data };
                        });
                    })
                    .then(function (res) {
                        if (!res.ok) {
                            btn.disabled = false;
                            self.showError(
                                res.data && res.data.error
                                    ? res.data.error
                                    : "Assignment failed.",
                            );
                            return;
                        }
                        // Reload to refresh the orphan list + table overview.
                        // A move onto a table with a blocked counterpart is
                        // allowed but warned about; show it (showError binds via
                        // x-text, never innerHTML) and delay the reload so the
                        // host actually sees it.
                        var warnings =
                            res.data && Array.isArray(res.data.warnings)
                                ? res.data.warnings
                                : [];
                        if (warnings.length > 0) {
                            self.showError(warnings.join(" "));
                            setTimeout(function () {
                                window.location.reload();
                            }, 5000);
                        } else {
                            window.location.reload();
                        }
                    })
                    .catch(function () {
                        btn.disabled = false;
                        self.showError("Assignment failed.");
                    });
            },

            // --- Table consolidation (compact after no-shows) ---

            previewConsolidation: function () {
                this._callConsolidate(false);
            },

            applyConsolidation: function () {
                this._callConsolidate(true);
            },

            cancelConsolidation: function () {
                this.consolidationPreview = null;
            },

            _callConsolidate: function (apply) {
                var self = this;
                if (this.consolidationLoading) return;
                this.consolidationLoading = true;
                // The apply broadcast reaches this client too; mark it so the
                // WebSocket handler leaves the (delayed) reload to our response.
                this._consolidationApplyInFlight = !!apply;
                var payload = { apply: !!apply };
                if (
                    apply &&
                    this.consolidationPreview &&
                    this.consolidationPreview.moves
                ) {
                    // Send the coach's (possibly edited) destination per user.
                    payload.moves = this.consolidationPreview.moves.map(function (m) {
                        return { user_id: m.user_id, to_table: m.to_table };
                    });
                }
                fetch("/api/quiz/" + this.quizId + "/consolidate-tables/", {
                    method: "POST",
                    credentials: "same-origin",
                    headers: {
                        "Content-Type": "application/json",
                        "X-CSRFToken": this._getCsrfToken(),
                    },
                    body: JSON.stringify(payload),
                })
                    .then(function (resp) {
                        return resp.json().then(function (data) {
                            return { ok: resp.ok, data: data };
                        });
                    })
                    .then(function (res) {
                        self.consolidationLoading = false;
                        if (!res.ok) {
                            self._consolidationApplyInFlight = false;
                            self.consolidationPreview = null;
                            self.showError(
                                res.data && res.data.error
                                    ? res.data.error
                                    : self._i18n.consolidateFailed,
                            );
                            return;
                        }
                        if (apply) {
                            // Hard reload — the server-rendered scoring grid
                            // (`{% for table in tables %}`) needs to be rebuilt
                            // after num_tables shrinks. If the applied layout
                            // left a blocked pair at one table, show that
                            // first so the reload does not erase it.
                            var warnings =
                                res.data && Array.isArray(res.data.warnings)
                                    ? res.data.warnings
                                    : [];
                            if (warnings.length > 0) {
                                self.showError(warnings.join(" "));
                                setTimeout(function () {
                                    window.location.reload();
                                }, 5000);
                            } else {
                                window.location.reload();
                            }
                        } else {
                            self.consolidationPreview = res.data;
                            // Render the move list into the preview <ul>.
                            self._renderConsolidationMoves();
                        }
                    })
                    .catch(function () {
                        self.consolidationLoading = false;
                        self._consolidationApplyInFlight = false;
                        self.consolidationPreview = null;
                        self.showError(self._i18n.consolidateFailed);
                        // An apply that fails ambiguously (response lost or
                        // unparseable) may still have committed, and the
                        // broadcast's own reload was skipped while the request
                        // was in flight. Reloading is safe either way.
                        if (apply) {
                            setTimeout(function () {
                                window.location.reload();
                            }, 3000);
                        }
                    });
            },

            _renderConsolidationMoves: function () {
                // CSP-safe DOM render — Alpine x-for is not allowed with @alpinejs/csp.
                var ul = this.$refs.consolidationMoves;
                if (!ul) return;
                ul.innerHTML = "";
                if (!this.consolidationPreview) return;
                var moves = this.consolidationPreview.moves || [];
                var newNumTables = this.consolidationPreview.new_num_tables || 0;
                var self = this;
                for (var i = 0; i < moves.length; i++) {
                    var m = moves[i];
                    var li = document.createElement("li");
                    li.className = "flex flex-wrap items-center gap-1";

                    var nameSpan = document.createElement("span");
                    nameSpan.className = "font-medium";
                    nameSpan.textContent = m.display_name;
                    li.appendChild(nameSpan);

                    var fromSpan = document.createElement("span");
                    fromSpan.textContent =
                        ": " + self._i18n.table + " " + m.from_table + " →";
                    li.appendChild(fromSpan);

                    // Editable destination — coach can override the suggested table.
                    var sel = document.createElement("select");
                    sel.className =
                        "rounded bg-slate-800 border border-amber-700 px-1 py-0.5 text-xs text-amber-100";
                    sel.setAttribute("data-move-index", String(i));
                    for (var t = 1; t <= newNumTables; t++) {
                        var opt = document.createElement("option");
                        opt.value = String(t);
                        opt.textContent = self._i18n.table + " " + t;
                        if (t === m.to_table) opt.selected = true;
                        sel.appendChild(opt);
                    }
                    sel.addEventListener("change", function () {
                        var idx = parseInt(this.getAttribute("data-move-index"), 10);
                        var val = parseInt(this.value, 10);
                        if (
                            self.consolidationPreview &&
                            self.consolidationPreview.moves &&
                            self.consolidationPreview.moves[idx]
                        ) {
                            self.consolidationPreview.moves[idx].to_table = val;
                            self.consolidationPreview.edited = true;
                        }
                    });
                    li.appendChild(sel);

                    var roleSpan = document.createElement("span");
                    roleSpan.className = "text-amber-200/80";
                    roleSpan.textContent = "(" + m.role + ")";
                    li.appendChild(roleSpan);

                    ul.appendChild(li);
                }
            },

            nextQuestion: function () {
                if (this.ws && this.connected) {
                    this.ws.send(JSON.stringify({ action: "next_question" }));
                }
            },

            showLeaderboard: function () {
                if (this.ws && this.connected) {
                    this.ws.send(JSON.stringify({ action: "show_leaderboard" }));
                }
            },

            triggerRotate: function () {
                if (this.ws && this.connected) {
                    this.ws.send(JSON.stringify({ action: "rotate" }));
                    this.roundComplete = false;
                    this.currentQuestion = null;
                }
            },

            startQuiz: function () {
                if (this.ws && this.connected) {
                    this.ws.send(JSON.stringify({ action: "start_quiz" }));
                }
            },

            resumeQuiz: function () {
                if (this.ws && this.connected) {
                    this.ws.send(JSON.stringify({ action: "resume_quiz" }));
                }
            },

            pauseQuiz: function () {
                if (this.ws && this.connected) {
                    this.ws.send(JSON.stringify({ action: "pause_quiz" }));
                }
            },

            endQuiz: function () {
                if (!this.confirmingEnd) {
                    // First click: show confirmation
                    this.confirmingEnd = true;
                    var self = this;
                    this._confirmTimer = setTimeout(function () {
                        self.confirmingEnd = false;
                    }, 5000);
                    return;
                }
                // Second click: confirmed
                this.confirmingEnd = false;
                if (this._confirmTimer) clearTimeout(this._confirmTimer);
                if (this.ws && this.connected) {
                    this.ws.send(JSON.stringify({ action: "end_quiz" }));
                }
            },

            reopenQuiz: function () {
                // Finished -> paused, scores and position kept. Same two-tap
                // confirmation as End and Reset; Resume then continues play.
                if (!this.confirmingReopen) {
                    this.confirmingReopen = true;
                    var self = this;
                    this._confirmReopenTimer = setTimeout(function () {
                        self.confirmingReopen = false;
                    }, 5000);
                    return;
                }
                this.confirmingReopen = false;
                if (this._confirmReopenTimer) clearTimeout(this._confirmReopenTimer);
                if (this.ws && this.connected) {
                    this.ws.send(JSON.stringify({ action: "reopen_quiz" }));
                }
            },

            resetQuiz: function () {
                // Two-tap confirmation. Reset always clears scoring —
                // otherwise the re-score lock from the previous run
                // (scored_count >= total_tables on each played
                // question) would prevent the host from re-playing
                // those questions, which defeats the purpose of a
                // reset. Coaches who need to preserve scores have no
                // current path other than not resetting in the first
                // place.
                if (!this.confirmingReset) {
                    this.confirmingReset = true;
                    var self = this;
                    this._confirmResetTimer = setTimeout(function () {
                        self.confirmingReset = false;
                    }, 5000);
                    return;
                }
                this.confirmingReset = false;
                if (this._confirmResetTimer) clearTimeout(this._confirmResetTimer);
                if (this.ws && this.connected) {
                    this.ws.send(
                        JSON.stringify({
                            action: "reset_quiz",
                            clear_scores: true,
                        }),
                    );
                }
            },

            // --- Staging-only rehearsal tools (buttons are server-gated) ---

            _rehearsalPost: function (path, payload) {
                fetch("/api/quiz/" + this.quizId + "/rehearsal/" + path + "/", {
                    method: "POST",
                    credentials: "same-origin",
                    headers: {
                        "Content-Type": "application/json",
                        "X-CSRFToken": this._getCsrfToken(),
                    },
                    body: JSON.stringify(payload || {}),
                })
                    .then(function (resp) {
                        if (resp.ok) window.location.reload();
                    })
                    .catch(function () {});
            },

            rehearsalReset: function () {
                // Two-tap confirm, same pattern as resetQuiz.
                if (!this.confirmingRehearsalReset) {
                    this.confirmingRehearsalReset = true;
                    var self = this;
                    setTimeout(function () {
                        self.confirmingRehearsalReset = false;
                    }, 5000);
                    return;
                }
                this.confirmingRehearsalReset = false;
                this._rehearsalPost("reset", {});
            },

            rehearsalAddGuests: function () {
                this._rehearsalPost("add-guests", { count: 8 });
            },

            get isNotConfirmingRehearsalReset() {
                return !this.confirmingRehearsalReset;
            },

            get isConfirmingRehearsalReset() {
                return this.confirmingRehearsalReset;
            },

            // --- Shared table answers (scoreless evenings) ---

            _resetGroupAnswers: function (questionId) {
                if (questionId === this.groupAnswersQuestionId) return;
                this.groupAnswersQuestionId = questionId;
                this.groupAnswers = {};
                this.answersShown = false;
                this._renderGroupAnswers();
            },

            _setGroupAnswers: function (answers) {
                var map = {};
                for (var i = 0; i < answers.length; i++) {
                    map[answers[i].table_number] = answers[i].text;
                }
                this.groupAnswers = map;
                this._renderGroupAnswers();
            },

            _renderGroupAnswers: function () {
                var box = this.$refs.groupanswers;
                if (!box) return;
                while (box.firstChild) box.removeChild(box.firstChild);
                var numbers = Object.keys(this.groupAnswers)
                    .map(function (n) {
                        return parseInt(n, 10);
                    })
                    .sort(function (a, b) {
                        return a - b;
                    });
                for (var i = 0; i < numbers.length; i++) {
                    var row = document.createElement("li");
                    row.className = "quiz-group-answer-row rounded-lg bg-slate-700/50 p-3";
                    var label = document.createElement("p");
                    label.className =
                        "text-xs font-bold uppercase tracking-wider text-crush-pink";
                    label.textContent = this._i18n.table + " " + numbers[i];
                    var text = document.createElement("p");
                    text.className = "mt-1 break-words text-sm text-white";
                    text.textContent = this.groupAnswers[numbers[i]];
                    row.appendChild(label);
                    row.appendChild(text);
                    box.appendChild(row);
                }
            },

            showAnswers: function () {
                if (this.ws && this.connected) {
                    this.ws.send(JSON.stringify({ action: "show_answers" }));
                }
            },

            hideAnswers: function () {
                if (this.ws && this.connected) {
                    this.ws.send(JSON.stringify({ action: "hide_answers" }));
                }
            },

            // --- Table scoring (quiz night) ---

            _followQuestion: function (questionId) {
                // Own choices and any held tap belong to one question only.
                if (questionId !== this.scoringQuestionId) {
                    this.myChoices = {};
                    this._cancelHold();
                }
                this.scoringQuestionId = questionId;
            },

            _scoreTable: function (tableId, isCorrect) {
                if (!this.currentQuestion) return;
                var key = String(tableId);
                var state = this.scoredTables[key];
                // Revealed (true/false), in flight, or held: nothing to do.
                if (
                    state === true ||
                    state === false ||
                    state === "pending" ||
                    state === "held"
                )
                    return;

                if (state === "scored") {
                    // Already scored, not revealed yet: the other button sends a
                    // correction. After a page reload the choice is unknown, so
                    // either button goes through (the server no-ops a same value).
                    if (this.myChoices[key] === isCorrect) return;
                    this._sendScore(tableId, isCorrect, true);
                    return;
                }

                // Unscored. If this tap would score the last table, the reveal
                // goes to the whole room, so hold it briefly with an Undo.
                // Count taps still in flight too ("pending" entries), not only
                // the scores the server has confirmed: two quick taps on the
                // last two tables must not skip the hold.
                var unscored = Math.min(
                    this.totalTables - this.scoredCount - (this.heldScore ? 1 : 0),
                    this.totalTables - Object.keys(this.scoredTables).length,
                );
                if (this.totalTables > 0 && unscored <= 1) {
                    this._holdScore(tableId, isCorrect);
                    return;
                }
                this._sendScore(tableId, isCorrect, false);
            },

            // `remote`: the hold belongs to another host's screen. This one
            // only shows the countdown and the Undo; it never sends the score.
            _holdScore: function (tableId, isCorrect, remote, seconds) {
                var self = this;
                this._cancelHold();
                this.myChoices[String(tableId)] = isCorrect;
                this.scoredTables[String(tableId)] = "held";
                this.heldScore = {
                    tableId: tableId,
                    isCorrect: isCorrect,
                    questionId: this.currentQuestion.id,
                    remote: !!remote,
                };
                this.holdSecondsLeft = seconds || 3;
                this._updateTableButtons();
                if (!remote) this._sendHold("hold_score", this.heldScore);
                this._holdTimer = setInterval(function () {
                    self.holdSecondsLeft--;
                    if (self.heldScore && self.heldScore.remote) {
                        // The score comes from the other screen. If it never
                        // does (that host went offline), free the table.
                        if (self.holdSecondsLeft <= -3) self._cancelHold();
                    } else if (self.holdSecondsLeft <= 0) {
                        self._releaseHold();
                    }
                }, 1000);
            },

            _sendHold: function (action, held) {
                if (!this.ws || !this.connected || !held) return;
                this.ws.send(
                    JSON.stringify({
                        action: action,
                        table_id: held.tableId,
                        question_id: held.questionId,
                        is_correct: held.isCorrect,
                        seconds: this.holdSecondsLeft,
                    }),
                );
            },

            _followRemoteHold: function (data) {
                if (!this.currentQuestion || data.question_id !== this.currentQuestion.id)
                    return;
                var key = String(data.table_id);
                if (!data.active) {
                    // Undo from another screen: drop the hold, ours or theirs.
                    if (this.heldScore && String(this.heldScore.tableId) === key) {
                        this._cancelHold();
                    }
                    return;
                }
                // Keep our own hold; never touch a table that is already scored.
                if (this.heldScore || this.scoredTables[key] !== undefined) return;
                this._holdScore(data.table_id, !!data.is_correct, true, data.seconds);
            },

            _releaseHold: function () {
                var held = this.heldScore;
                this._stopHoldTimer();
                this.heldScore = null;
                this.holdSecondsLeft = 0;
                if (!held) return;
                if (
                    !this.currentQuestion ||
                    this.currentQuestion.id !== held.questionId
                ) {
                    delete this.scoredTables[String(held.tableId)];
                    this._updateTableButtons();
                    return;
                }
                this._sendScore(held.tableId, held.isCorrect, false);
            },

            _stopHoldTimer: function () {
                if (this._holdTimer) {
                    clearInterval(this._holdTimer);
                    this._holdTimer = null;
                }
            },

            _cancelHold: function () {
                // Drop a held tap without sending it (Undo, new question, reveal
                // from elsewhere, pause/end).
                var held = this.heldScore;
                this._stopHoldTimer();
                this.heldScore = null;
                this.holdSecondsLeft = 0;
                if (held) {
                    var key = String(held.tableId);
                    if (this.scoredTables[key] === "held") {
                        delete this.scoredTables[key];
                        delete this.myChoices[key];
                    }
                    this._updateTableButtons();
                }
            },

            undoHeldScore: function () {
                // Any host can undo; the others drop the hold too.
                this._sendHold("cancel_hold", this.heldScore);
                this._cancelHold();
            },

            _sendScore: function (tableId, isCorrect, isChange) {
                var key = String(tableId);
                var previous = this.myChoices[key];
                this.myChoices[key] = isCorrect;
                if (!isChange) this.scoredTables[key] = "pending";
                this._updateTableButtons();

                if (this.ws && this.connected) {
                    this.ws.send(
                        JSON.stringify({
                            action: "score_table",
                            table_id: tableId,
                            question_id: this.currentQuestion.id,
                            is_correct: isCorrect,
                        }),
                    );
                } else {
                    // HTTP fallback when WebSocket is not available
                    var self = this;
                    fetch("/api/quiz/" + this.quizId + "/score-table/", {
                        method: "POST",
                        headers: {
                            "Content-Type": "application/json",
                            "X-CSRFToken": this._getCsrfToken(),
                        },
                        body: JSON.stringify({
                            table_id: tableId,
                            question_id: this.currentQuestion.id,
                            is_correct: isCorrect,
                        }),
                    })
                        .then(function (r) {
                            return r.json();
                        })
                        .then(function (data) {
                            if (data.scored_count !== undefined) {
                                self.scoredCount = data.scored_count;
                            }
                            if (data.total_tables !== undefined) {
                                self.totalTables = data.total_tables;
                            }
                            self.scoredTables[key] = "scored";
                            self._updateTableButtons();
                        })
                        .catch(function () {
                            // Revert on failure
                            if (isChange) {
                                if (previous === undefined) {
                                    delete self.myChoices[key];
                                } else {
                                    self.myChoices[key] = previous;
                                }
                            } else {
                                delete self.scoredTables[key];
                                delete self.myChoices[key];
                            }
                            self._updateTableButtons();
                        });
                }
            },

            scoreTableCorrectFromEl: function () {
                var tid = parseInt(this.$el.getAttribute("data-table-id"), 10);
                this._scoreTable(tid, true);
            },

            scoreTableWrongFromEl: function () {
                var tid = parseInt(this.$el.getAttribute("data-table-id"), 10);
                this._scoreTable(tid, false);
            },

            // clearScoring removed — scoring is locked after reveal

            _updateTableButtons: function () {
                var root = this._root;
                var cards = root.querySelectorAll(".quiz-table-card[data-table-id]");
                for (var i = 0; i < cards.length; i++) {
                    var tid = cards[i].getAttribute("data-table-id");
                    var state = this.scoredTables[String(tid)];
                    var correctBtn = cards[i].querySelector(".quiz-table-correct");
                    var wrongBtn = cards[i].querySelector(".quiz-table-wrong");
                    if (!correctBtn || !wrongBtn) continue;

                    // Reset card background
                    cards[i].className = cards[i].className
                        .replace(/bg-\S+/g, "")
                        .replace(/ring-\S+/g, "")
                        .replace(/\s+/g, " ")
                        .trim();

                    // Reset both buttons
                    var btns = [correctBtn, wrongBtn];
                    for (var b = 0; b < btns.length; b++) {
                        btns[b].className = btns[b].className
                            .replace(/bg-\S+/g, "")
                            .replace(/ring-\S+/g, "")
                            .replace(/text-\S+/g, "")
                            .replace(/hover:\S+/g, "")
                            .replace(/opacity-\S+/g, "")
                            .replace(/cursor-\S+/g, "")
                            .replace(/scale-\S+/g, "")
                            .replace(/\s+/g, " ")
                            .trim();
                    }

                    if (state === true) {
                        // Confirmed correct — card gets green glow, correct btn highlighted
                        cards[i].classList.add(
                            "bg-green-900/40",
                            "ring-2",
                            "ring-green-500/50",
                        );
                        this._addClasses(
                            correctBtn,
                            "bg-green-600 ring-2 ring-green-400 text-white scale-105 cursor-not-allowed",
                        );
                        this._addClasses(
                            wrongBtn,
                            "bg-slate-700 text-gray-600 opacity-30 cursor-not-allowed",
                        );
                        correctBtn.disabled = true;
                        wrongBtn.disabled = true;
                    } else if (state === false) {
                        // Confirmed wrong — card gets red glow, wrong btn highlighted
                        cards[i].classList.add(
                            "bg-red-900/40",
                            "ring-2",
                            "ring-red-500/50",
                        );
                        this._addClasses(
                            correctBtn,
                            "bg-slate-700 text-gray-600 opacity-30 cursor-not-allowed",
                        );
                        this._addClasses(
                            wrongBtn,
                            "bg-red-600 ring-2 ring-red-400 text-white scale-105 cursor-not-allowed",
                        );
                        correctBtn.disabled = true;
                        wrongBtn.disabled = true;
                    } else if (
                        (state === "scored" || state === "held") &&
                        this.myChoices[String(tid)] !== undefined
                    ) {
                        // Scored this session, not revealed yet: show the choice.
                        // A scored table other button stays live (correction);
                        // a held table is locked until the hold resolves.
                        var mineCorrect = this.myChoices[String(tid)] === true;
                        var chosenBtn = mineCorrect ? correctBtn : wrongBtn;
                        var otherBtn = mineCorrect ? wrongBtn : correctBtn;
                        cards[i].classList.add(
                            "bg-amber-900/30",
                            "ring-2",
                            "ring-amber-500/50",
                        );
                        this._addClasses(
                            chosenBtn,
                            mineCorrect
                                ? "bg-green-600 ring-2 ring-green-400 text-white scale-105 cursor-not-allowed"
                                : "bg-red-600 ring-2 ring-red-400 text-white scale-105 cursor-not-allowed",
                        );
                        chosenBtn.disabled = true;
                        if (state === "held") {
                            this._addClasses(
                                otherBtn,
                                "bg-slate-700 text-gray-600 opacity-30 cursor-not-allowed",
                            );
                            otherBtn.disabled = true;
                        } else {
                            this._addClasses(
                                otherBtn,
                                mineCorrect
                                    ? "bg-slate-600 text-gray-300 hover:bg-red-600 hover:text-white"
                                    : "bg-slate-600 text-gray-300 hover:bg-green-600 hover:text-white",
                            );
                            otherBtn.disabled = false;
                        }
                    } else if (state === "scored") {
                        // Scored, but the choice is unknown (page reloaded):
                        // either button may send a correction.
                        cards[i].classList.add(
                            "bg-amber-900/30",
                            "ring-2",
                            "ring-amber-500/50",
                        );
                        this._addClasses(
                            correctBtn,
                            "bg-amber-700 text-white hover:bg-green-600",
                        );
                        this._addClasses(
                            wrongBtn,
                            "bg-amber-700 text-white hover:bg-red-600",
                        );
                        correctBtn.disabled = false;
                        wrongBtn.disabled = false;
                    } else if (state === "pending" || state === "held") {
                        // Pending confirmation
                        cards[i].classList.add(
                            "bg-amber-900/30",
                            "ring-2",
                            "ring-amber-500/50",
                        );
                        this._addClasses(
                            correctBtn,
                            "bg-amber-700 text-white opacity-60 cursor-not-allowed",
                        );
                        this._addClasses(
                            wrongBtn,
                            "bg-amber-700 text-white opacity-60 cursor-not-allowed",
                        );
                        correctBtn.disabled = true;
                        wrongBtn.disabled = true;
                    } else {
                        // Unscored — default idle state
                        cards[i].classList.add("bg-slate-700/50");
                        this._addClasses(
                            correctBtn,
                            "bg-slate-600 text-gray-300 hover:bg-green-600 hover:text-white",
                        );
                        this._addClasses(
                            wrongBtn,
                            "bg-slate-600 text-gray-300 hover:bg-red-600 hover:text-white",
                        );
                        correctBtn.disabled = false;
                        wrongBtn.disabled = false;
                    }
                }
            },

            _addClasses: function (el, classStr) {
                var parts = classStr.split(" ");
                for (var i = 0; i < parts.length; i++) {
                    el.classList.add(parts[i]);
                }
            },

            selectRoundFromEl: function () {
                // Round buttons are informational only. Rounds advance through
                // the rotate_tables flow (which enforces "all tables scored"),
                // never via direct selection.
            },

            // --- Guided flow: round status tracking ---

            // The round is over and the tables have not rotated yet.
            _enterRoundComplete: function () {
                this._cancelHold();
                this.currentQuestion = null;
                this.roundComplete = true;
                // Mark current round as done in guided flow
                this._markCurrentRoundDone();
            },

            _markCurrentRoundDone: function () {
                for (var i = 0; i < this.rounds.length; i++) {
                    if (this.rounds[i].status === "current") {
                        this.rounds[i].status = "done";
                        break;
                    }
                }
                this._renderRoundButtons();
            },

            _updateRoundCurrent: function (roundId) {
                for (var i = 0; i < this.rounds.length; i++) {
                    if (this.rounds[i].id === roundId) {
                        this.rounds[i].status = "current";
                    }
                }
                this._renderRoundButtons();
            },

            _advanceRoundsByNumber: function (roundNumber) {
                // After rotation: mark all rounds before roundNumber as done,
                // the round at roundNumber as current
                for (var i = 0; i < this.rounds.length; i++) {
                    if (i < roundNumber) {
                        this.rounds[i].status = "done";
                    } else if (i === roundNumber) {
                        this.rounds[i].status = "current";
                        this.selectedRoundId = this.rounds[i].id;
                        this.currentRound = this.rounds[i];
                    } else {
                        this.rounds[i].status = "upcoming";
                    }
                }
                this._renderRoundButtons();
            },

            _renderMedia: function () {
                var container = this.$refs.media;
                if (!container) return;
                var media = this.currentQuestion && this.currentQuestion.media;
                if (window.QuizMedia) {
                    window.QuizMedia.render(container, media, {
                        size: "player",
                        loadingLabel: this._i18n.loadingMedia,
                        readyLabel: this._i18n.previewReady,
                        unavailableLabel: this._i18n.mediaUnavailable,
                        mediaLabel: this._i18n.mediaLabel,
                        showReadyStatus: true,
                    });
                }
            },

            _renderRoundButtons: function () {
                var root = this._root;
                var buttons = root.querySelectorAll(".quiz-round-btn[data-round-id]");
                for (var i = 0; i < buttons.length; i++) {
                    var rid = parseInt(buttons[i].getAttribute("data-round-id"), 10);
                    // Find round info
                    var roundInfo = null;
                    for (var j = 0; j < this.rounds.length; j++) {
                        if (this.rounds[j].id === rid) {
                            roundInfo = this.rounds[j];
                            break;
                        }
                    }
                    var status = roundInfo ? roundInfo.status : "upcoming";

                    // Reset classes on button
                    buttons[i].className = buttons[i].className
                        .replace(/bg-\S+/g, "")
                        .replace(/ring-\S+/g, "")
                        .replace(/text-\S+/g, "")
                        .replace(/hover:\S+/g, "")
                        .replace(/border-\S+/g, "")
                        .replace(/opacity-\S+/g, "")
                        .replace(/cursor-\S+/g, "")
                        .replace(/\s+/g, " ")
                        .trim();

                    var cls;
                    if (status === "current") {
                        cls = "bg-crush-purple/30 text-white ring-2 ring-crush-purple";
                    } else if (status === "done") {
                        cls =
                            "bg-green-900/30 text-green-300 ring-1 ring-green-700 cursor-not-allowed opacity-50";
                    } else {
                        cls =
                            "bg-slate-800 text-gray-500 cursor-not-allowed opacity-50";
                    }
                    var parts = cls.split(" ");
                    for (var k = 0; k < parts.length; k++) {
                        buttons[i].classList.add(parts[k]);
                    }

                    // Update round number circle styling
                    var numCircle = buttons[i].querySelector(".quiz-round-number");
                    if (numCircle) {
                        numCircle.className = numCircle.className
                            .replace(/bg-\S+/g, "")
                            .replace(/text-\S+/g, "")
                            .replace(/\s+/g, " ")
                            .trim();
                        var numCls;
                        if (status === "current") {
                            numCls = "bg-crush-purple text-white";
                        } else if (status === "done") {
                            numCls = "bg-green-700 text-green-200";
                        } else {
                            numCls = "bg-slate-600 text-gray-400";
                        }
                        var numParts = numCls.split(" ");
                        for (var m = 0; m < numParts.length; m++) {
                            numCircle.classList.add(numParts[m]);
                        }
                    }

                    // Update or create status badge
                    var badge = buttons[i].querySelector(".round-status-badge");
                    if (!badge) {
                        badge = document.createElement("span");
                        badge.className =
                            "round-status-badge text-xs font-semibold px-2 py-0.5 rounded-full";
                        var flexRow = buttons[i].querySelector(
                            ".flex.items-center.justify-between",
                        );
                        if (flexRow) {
                            flexRow.appendChild(badge);
                        }
                    }
                    if (status === "current") {
                        badge.textContent = "\u25B6 " + this._i18n.now;
                        badge.className =
                            "round-status-badge text-xs font-semibold px-2 py-0.5 rounded-full bg-crush-purple text-white";
                    } else if (status === "done") {
                        badge.textContent = "\u2713 " + this._i18n.done;
                        badge.className =
                            "round-status-badge text-xs font-semibold px-2 py-0.5 rounded-full bg-green-700 text-green-200";
                    } else {
                        badge.textContent = "";
                        badge.className = "round-status-badge hidden";
                    }
                }
                // Update progress bar and counter
                this._updateRoundProgress();
            },

            _updateRoundButtons: function () {
                // Alias for backward compat — delegates to guided flow renderer
                this._renderRoundButtons();
            },

            _updateRoundProgress: function () {
                var root = this._root;
                var total = this.rounds.length;
                var done = 0;
                for (var i = 0; i < this.rounds.length; i++) {
                    if (this.rounds[i].status === "done") done++;
                }
                // Update progress text
                var progressText = root.querySelector(".quiz-round-progress-text");
                if (progressText) {
                    progressText.textContent =
                        done + " / " + total + " " + this._i18n.complete;
                }
                // Update progress bar width
                var progressBar = root.querySelector(".quiz-round-progress-bar");
                if (progressBar) {
                    var pct = total > 0 ? Math.round((done / total) * 100) : 0;
                    progressBar.style.width = pct + "%";
                }
            },

            // --- DOM rendering (CSP-safe replacement for x-for) ---

            _renderTableLeaderboard: function () {
                var container = this.$refs.tableboard;
                if (!container) return;
                container.innerHTML = "";
                for (var i = 0; i < this.tables.length; i++) {
                    var row = document.createElement("div");
                    row.className =
                        "flex items-center justify-between rounded-lg bg-slate-700/50 px-4 py-2";

                    var left = document.createElement("div");
                    left.className = "flex items-center gap-2";

                    var rank = document.createElement("span");
                    rank.className = "text-sm font-bold text-crush-purple";
                    rank.textContent = "#" + (i + 1);

                    var label = document.createElement("span");
                    label.className = "text-sm text-white";
                    label.textContent =
                        this._i18n.table + " " + this.tables[i].table_number;

                    left.appendChild(rank);
                    left.appendChild(label);

                    var score = document.createElement("span");
                    score.className = "text-sm font-medium text-crush-pink";
                    score.textContent =
                        this.tables[i].total_score + " " + this._i18n.pts;

                    row.appendChild(left);
                    row.appendChild(score);
                    container.appendChild(row);
                }
            },

            _updateTableScores: function () {
                // Sync scores from leaderboard data into tableMembers
                for (var i = 0; i < this.tables.length; i++) {
                    var tn = this.tables[i].table_number;
                    for (var j = 0; j < this.tableMembers.length; j++) {
                        if (this.tableMembers[j].table_number === tn) {
                            this.tableMembers[j].total_score =
                                this.tables[i].total_score;
                            break;
                        }
                    }
                }
                this._renderTableOverview();
            },

            _rebuildTableMembersFromAssignments: function (assignments) {
                // assignments = { userId: { table_number, table_id, role, display_name } }
                var byTable = {};
                for (var uid in assignments) {
                    var a = assignments[uid];
                    var tn = a.table_number;
                    if (!byTable[tn])
                        byTable[tn] = {
                            table_number: tn,
                            table_id: a.table_id,
                            members: [],
                            total_score: 0,
                        };
                    byTable[tn].members.push({
                        display_name: a.display_name,
                        role: a.role,
                    });
                }
                // Preserve scores from current tableMembers
                for (var i = 0; i < this.tableMembers.length; i++) {
                    var tm = this.tableMembers[i];
                    if (byTable[tm.table_number]) {
                        byTable[tm.table_number].total_score = tm.total_score;
                    }
                }
                // Sort by table number
                var result = [];
                var keys = Object.keys(byTable).sort(function (a, b) {
                    return a - b;
                });
                for (var k = 0; k < keys.length; k++) {
                    result.push(byTable[keys[k]]);
                }
                this.tableMembers = result;
            },

            _renderTableOverview: function () {
                var container = this.$refs.tableoverview;
                if (!container) return;
                container.innerHTML = "";
                for (var i = 0; i < this.tableMembers.length; i++) {
                    var t = this.tableMembers[i];
                    var card = document.createElement("div");
                    card.className =
                        "rounded-lg bg-slate-700/50 p-3 ring-1 ring-white/5";

                    // Header: table number + score
                    var header = document.createElement("div");
                    header.className = "mb-2 flex items-center justify-between";

                    var titleWrap = document.createElement("div");
                    titleWrap.className = "flex items-center gap-2";

                    var numBadge = document.createElement("span");
                    numBadge.className =
                        "flex h-8 w-8 items-center justify-center rounded-lg bg-crush-purple/20 text-sm font-bold text-crush-purple";
                    numBadge.textContent = "T" + t.table_number;

                    var title = document.createElement("span");
                    title.className = "font-semibold text-white";
                    title.textContent = this._i18n.table + " " + t.table_number;

                    titleWrap.appendChild(numBadge);
                    titleWrap.appendChild(title);

                    var scoreBadge = document.createElement("span");
                    scoreBadge.className =
                        "rounded-full bg-crush-pink/20 px-2 py-0.5 text-xs font-medium text-crush-pink";
                    scoreBadge.textContent = t.total_score + " " + this._i18n.pts;

                    header.appendChild(titleWrap);
                    header.appendChild(scoreBadge);
                    card.appendChild(header);

                    // Members list
                    var memberList = document.createElement("div");
                    memberList.className = "space-y-1";

                    for (var j = 0; j < t.members.length; j++) {
                        var m = t.members[j];
                        var memberRow = document.createElement("div");
                        memberRow.className =
                            "flex items-center justify-between text-sm";

                        var nameSpan = document.createElement("span");
                        nameSpan.className = "text-gray-300";
                        nameSpan.textContent = m.display_name;

                        memberRow.appendChild(nameSpan);

                        if (m.role) {
                            var roleBadge = document.createElement("span");
                            if (m.role === "anchor") {
                                roleBadge.className =
                                    "rounded-full bg-blue-900/40 px-2 py-0.5 text-xs text-blue-300";
                                roleBadge.textContent =
                                    "\u{1F4CC} " + this._i18n.anchor;
                            } else {
                                roleBadge.className =
                                    "rounded-full bg-amber-900/40 px-2 py-0.5 text-xs text-amber-300";
                                roleBadge.textContent =
                                    "\u{1F504} " + this._i18n.rotator;
                            }
                            memberRow.appendChild(roleBadge);
                        }

                        memberList.appendChild(memberRow);
                    }

                    if (t.members.length === 0) {
                        var emptyMsg = document.createElement("p");
                        emptyMsg.className = "text-xs italic text-gray-500";
                        emptyMsg.textContent = this._i18n.noMembers;
                        memberList.appendChild(emptyMsg);
                    }

                    card.appendChild(memberList);

                    // Dissolve button: only on the highest-numbered table
                    // when it's empty in the current round. Service-side
                    // guards still validate, but the UI hides the button
                    // outside this case to avoid coach confusion.
                    var isTopTable = i === this.tableMembers.length - 1;
                    if (
                        isTopTable &&
                        t.members.length === 0 &&
                        this.tableMembers.length > 2
                    ) {
                        var btn = document.createElement("button");
                        btn.type = "button";
                        btn.className =
                            "mt-2 w-full rounded-lg bg-slate-700 px-3 py-1.5 " +
                            "text-xs font-medium text-rose-300 ring-1 " +
                            "ring-rose-500/30 transition-all hover:bg-rose-900/30 " +
                            "hover:text-rose-200 active:scale-95";
                        btn.setAttribute("data-table-number", t.table_number);
                        btn.textContent = this._i18n.dissolveTable;
                        var self = this;
                        btn.addEventListener("click", function (e) {
                            var num = parseInt(
                                e.currentTarget.getAttribute("data-table-number"),
                                10,
                            );
                            self.dissolveTable(num, e.currentTarget);
                        });
                        card.appendChild(btn);
                    }

                    container.appendChild(card);
                }
            },

            dissolveTable: function (tableNumber, btnEl) {
                if (!this.ws || !this.connected) return;
                // Two-tap confirmation: first tap arms, second tap fires.
                if (btnEl && btnEl.getAttribute("data-arming") !== "1") {
                    btnEl.setAttribute("data-arming", "1");
                    btnEl.textContent = this._i18n.confirmDissolve;
                    var self = this;
                    setTimeout(function () {
                        if (btnEl.getAttribute("data-arming") === "1") {
                            btnEl.removeAttribute("data-arming");
                            btnEl.textContent = self._i18n.dissolveTable;
                        }
                    }, 4000);
                    return;
                }
                this.ws.send(
                    JSON.stringify({
                        action: "dissolve_table",
                        table_number: tableNumber,
                    }),
                );
            },

            // Cleanup
            destroy: function () {
                if (this.ws) this.ws.close();
            },
        };
    });
});
