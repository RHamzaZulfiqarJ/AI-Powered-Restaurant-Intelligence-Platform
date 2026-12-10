// Light or dark theme (3.15b): the system's setting by default; the header's button
// cycles system → light → dark (remembered in this browser). Loaded in <head>, before the
// page is drawn, so a dark page never flashes white.
"use strict";

(function () {
  const KEY = "theme";
  const ORDER = ["system", "light", "dark"];
  const ICON = { system: "◐", light: "☀", dark: "☾" };
  const root = document.documentElement;
  const media = window.matchMedia("(prefers-color-scheme: dark)");
  let memory = null; // when the browser's storage is blocked: this page only

  function chosen() {
    let stored = null;
    try { stored = localStorage.getItem(KEY); } catch { /* blocked */ }
    const mode = ORDER.includes(stored) ? stored : memory;
    return ORDER.includes(mode) ? mode : "system";
  }

  function apply() {
    const mode = chosen();
    root.dataset.theme = mode;
    root.classList.toggle("dark", mode === "dark" || (mode === "system" && media.matches));
    const button = document.getElementById("theme");
    if (button) {
      button.textContent = ICON[mode];
      button.title = `Theme: ${mode === "system" ? "as the system" : mode} (click to change)`;
      button.setAttribute("aria-label", button.title);
    }
  }

  apply();
  media.addEventListener("change", apply);
  document.addEventListener("DOMContentLoaded", () => {
    apply();
    const button = document.getElementById("theme");
    if (button) {
      button.addEventListener("click", () => {
        const next = ORDER[(ORDER.indexOf(chosen()) + 1) % ORDER.length];
        memory = next;
        try { localStorage.setItem(KEY, next); } catch { /* blocked: kept in memory */ }
        apply();
      });
    }
  });
})();
