const themeStorageKey = "scsd-theme";
const root = document.documentElement;

function applyTheme(theme) {
  if (theme === "light" || theme === "dark") {
    root.dataset.theme = theme;
  } else {
    delete root.dataset.theme;
  }
}

try {
  applyTheme(localStorage.getItem(themeStorageKey));
} catch {
  // The system theme still applies when browser storage is unavailable.
}

document.addEventListener("DOMContentLoaded", () => {
  const themeToggle = document.querySelector("#theme-toggle");
  const labels = { system: "System theme", light: "Light theme", dark: "Dark theme" };
  const systemTheme = matchMedia("(prefers-color-scheme: dark)");

  function updateToggleLabel() {
    const label = labels[root.dataset.theme ?? "system"];
    themeToggle.title = label;
    themeToggle.setAttribute("aria-label", `Switch theme (${label})`);
  }

  updateToggleLabel();
  themeToggle.addEventListener("click", () => {
    const themes = systemTheme.matches ? ["system", "light", "dark"] : ["system", "dark", "light"];
    const currentIndex = themes.indexOf(root.dataset.theme ?? "system");
    const nextTheme = themes[(currentIndex + 1) % themes.length];
    applyTheme(nextTheme);
    updateToggleLabel();
    try {
      localStorage.setItem(themeStorageKey, nextTheme);
    } catch {
      // Keep the selected theme for the current page.
    }
  });
  themeToggle.hidden = false;
});
