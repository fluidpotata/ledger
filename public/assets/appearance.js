(() => {
  const root = document.documentElement;
  const preference = window.matchMedia("(prefers-color-scheme: dark)");
  let choice = null;

  try {
    const saved = localStorage.getItem("potata-appearance");
    if (saved === "light" || saved === "dark") choice = saved;
  } catch {
    // The toggle also works when browser storage is unavailable.
  }

  function applyAppearance() {
    const dark = choice ? choice === "dark" : preference.matches;
    root.dataset.appearance = dark ? "dark" : "light";

    for (const button of document.querySelectorAll(".appearance-toggle")) {
      button.setAttribute("aria-pressed", String(dark));
      button.setAttribute("aria-label", dark ? "Switch to light mode" : "Switch to dark mode");
      button.title = dark ? "Light mode" : "Dark mode";
    }

    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) {
      meta.content = getComputedStyle(document.body ?? root).getPropertyValue("--canvas").trim();
    }
  }

  // This script runs before the stylesheet to apply the preference before paint.
  root.dataset.appearance = choice ?? (preference.matches ? "dark" : "light");

  document.addEventListener("DOMContentLoaded", () => {
    applyAppearance();
    for (const button of document.querySelectorAll(".appearance-toggle")) {
      button.addEventListener("click", () => {
        choice = root.dataset.appearance === "dark" ? "light" : "dark";
        try {
          localStorage.setItem("potata-appearance", choice);
        } catch {
          // Keep the selected appearance for this page.
        }
        applyAppearance();
      });
    }
  });

  preference.addEventListener("change", () => {
    if (choice === null) applyAppearance();
  });
})();
