const toggle = document.getElementById("eye");
const password = document.getElementById(toggle.getAttribute("aria-controls"));
toggle.hidden = false;
toggle.addEventListener("click", () => {
    const reveal = password.type === "password";
    password.type = reveal ? "text" : "password";
    toggle.setAttribute("aria-pressed", String(reveal));
});
