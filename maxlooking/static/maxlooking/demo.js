// Fictional content only. No account data, network requests or persistent balance.
(() => {
  const find = (selector) => document.querySelector(selector);
  const buttons = document.querySelectorAll("#review .photo");
  const feedback = find("#feedback");
  const history = find("#history");
  const examples = [
    [
      65,
      "A relaxed smile helps start a conversation. Try a tighter crop to emphasize your expression.",
    ],
    [
      35,
      "Direct eye contact makes a strong first impression. Try a simpler background.",
    ],
    [
      70,
      "Soft daylight brings out natural colours. Keep that light when you change the framing.",
    ],
  ];
  let credits = 15;
  let round = 0;
  let pick = null;

  function show(screen, message = "") {
    if (screen === "review" && round === examples.length) screen = "complete";
    document.querySelectorAll(".review section").forEach((section) => {
      section.hidden = section.id !== screen;
    });
    document.querySelectorAll(".demo nav button").forEach((button) => {
      button.classList.toggle("active", button.dataset.screen === screen);
    });
    find("#status").textContent = message;
  }

  function record(label, amount) {
    credits += amount;
    find("#credits").textContent = credits;
    const item = document.createElement("li");
    item.className = "line";
    const value = document.createElement("strong");
    value.textContent = amount > 0 ? "+" + amount : amount;
    item.append(label, value);
    find("#ledger").prepend(item);
  }

  function choose(index) {
    pick = index;
    buttons.forEach((button, j) => {
      button.classList.toggle("picked", j === index);
      button.setAttribute("aria-pressed", j === index);
    });
    feedback.reset();
    feedback.hidden = index === null;
    find("#prompt").textContent =
      index === null
        ? "Choose a portrait to give feedback."
        : "Photo " + "AB"[index] + " selected";
  }

  function displayResult() {
    const [score, tip] = examples[history.value];
    find("#score-a").textContent = "A · " + score + "%";
    find("#score-b").textContent = "B · " + (100 - score) + "%";
    find("progress").value = score;
    find("#tip").textContent = tip;
  }

  document.querySelectorAll("[data-screen]").forEach((button) => {
    button.addEventListener("click", () => show(button.dataset.screen));
  });
  buttons.forEach((button, index) =>
    button.addEventListener("click", () => choose(index)),
  );
  feedback.addEventListener("submit", (event) => {
    event.preventDefault();
    if (pick === null || round >= examples.length) return;
    record(
      "Review " +
        (round + 1) +
        " · " +
        "AB"[pick] +
        " · " +
        feedback.elements.reason.value,
      2,
    );
    round++;
    choose(null);
    find("#review").dataset.round = round;
    find("#quality").textContent = round === 1 ? "confident?" : "natural?";
    show("review", "Thanks! You earned 2 demo credits.");
  });
  find("#spend").addEventListener("click", () => {
    if (credits < 5)
      return show(
        "wallet",
        "You need 5 credits. Review a pair or reset the demo by refreshing.",
      );
    const goal = find("#goal");
    record("Comparison · " + goal.value, -5);
    history.add(
      new Option(goal.value + " · #" + history.length, goal.selectedIndex),
    );
    history.selectedIndex = history.length - 1;
    displayResult();
    show("insights", "Sample results ready · 5 credits spent");
  });
  history.addEventListener("change", displayResult);
  displayResult();
  show("review");
  const initial = new URLSearchParams(location.search).get("pick");
  if (initial === "A" || initial === "B") choose(initial === "A" ? 0 : 1);
})();
