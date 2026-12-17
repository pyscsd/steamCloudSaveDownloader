const themeStorageKey = "scsd-theme";
const root = document.documentElement;
type Theme = "system" | "light" | "dark";

function applyTheme(theme: string | null) {
  if (theme === "light" || theme === "dark") {
    root.dataset.theme = theme;
  } else {
    delete root.dataset.theme;
  }
}

function currentTheme(): Theme {
  const theme = root.dataset.theme;
  return theme === "light" || theme === "dark" ? theme : "system";
}

try {
  applyTheme(localStorage.getItem(themeStorageKey));
} catch {
  // The system theme still applies when browser storage is unavailable.
}

document.addEventListener("DOMContentLoaded", () => {
  const themeToggle = document.querySelector<HTMLButtonElement>("#theme-toggle");
  if (!themeToggle) return;
  const labels: Record<Theme, string> = { system: "System theme", light: "Light theme", dark: "Dark theme" };
  const systemTheme = matchMedia("(prefers-color-scheme: dark)");

  const updateToggleLabel = () => {
    const label = labels[currentTheme()];
    themeToggle.title = label;
    themeToggle.setAttribute("aria-label", `Switch theme (${label})`);
  };

  updateToggleLabel();
  themeToggle.addEventListener("click", () => {
    const themes: Theme[] = systemTheme.matches ? ["system", "light", "dark"] : ["system", "dark", "light"];
    const currentIndex = themes.indexOf(currentTheme());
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
