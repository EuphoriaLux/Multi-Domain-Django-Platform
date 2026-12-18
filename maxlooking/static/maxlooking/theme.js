(() => {
  const root = document.documentElement;
  const key = "maxlooking-dark";
  try {
    root.classList.toggle("dark", localStorage.getItem(key) === "true");
  } catch {
    // Browsers may block storage. The toggle still works for this page.
  }
  document.addEventListener("DOMContentLoaded", () => {
    const toggle = document.querySelector("#theme");
    toggle.hidden = false;
    toggle.setAttribute("aria-pressed", root.classList.contains("dark"));
    toggle.addEventListener("click", () => {
      const dark = root.classList.toggle("dark");
      toggle.setAttribute("aria-pressed", dark);
      try {
        localStorage.setItem(key, dark);
      } catch {
        // Keep this preference in memory only.
      }
    });
  });
})();
