// Journey is loaded after tailwind.css. Drop only byte-identical Tailwind
// property registrations, keeping any new, nested or differing definitions.
const fs = require("node:fs");
const path = require("node:path");
const dir = path.join(__dirname, "../crush_lu/static/crush_lu/css");
const base = path.join(dir, "tailwind.css");
const feature = path.join(dir, "journey.css");
if (fs.existsSync(base)) {
  const registration = /@property --tw-[\w-]+\{[^{}]*\}/g;
  const shared = new Set(fs.readFileSync(base, "utf8").match(registration));
  const css = fs.readFileSync(feature, "utf8");
  fs.writeFileSync(feature, css.replace(registration, rule => shared.has(rule) ? "" : rule));
}
