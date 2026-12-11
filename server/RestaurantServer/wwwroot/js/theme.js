// Light or dark theme (3.15b, 3.17): the system's setting by default, or Light / Dark from
// the header's theme menu (remembered in this browser). Loaded in <head>, before the page
// is drawn, so a dark page never flashes white. One class ("dark" on <html>) switches every
// colour, as the stylesheet's tokens follow it; colour animations are paused for that moment.
// Also closes the header's menus (<details class="menu">) on a click outside or Escape.
"use strict";

(function () {
  const KEY = "theme";
  const MODES = ["light", "dark", "system"];
  const root = document.documentElement;
  const media = window.matchMedia("(prefers-color-scheme: dark)");
  let memory = null; // when the browser's storage is blocked: this page only

  function chosen() {
    let stored = null;
    try { stored = localStorage.getItem(KEY); } catch { /* blocked */ }
    const mode = MODES.includes(stored) ? stored : memory;
    return MODES.includes(mode) ? mode : "system";
  }

  function apply(animate) {
    const mode = chosen();
    const dark = mode === "dark" || (mode === "system" && media.matches);
    if (root.classList.contains("dark") !== dark && !animate) {
      root.classList.add("theme-switching");
      requestAnimationFrame(() => requestAnimationFrame(() => root.classList.remove("theme-switching")));
    }
    root.dataset.theme = mode;
    root.classList.toggle("dark", dark);
    for (const item of document.querySelectorAll("#theme-menu [data-theme]")) {
      item.setAttribute("aria-checked", String(item.dataset.theme === mode));
    }
  }

  function choose(mode) {
    memory = mode;
    try { localStorage.setItem(KEY, mode); } catch { /* blocked: kept in memory */ }
    apply(false);
  }

  apply(true);
  media.addEventListener("change", () => apply(false));
  window.addEventListener("storage", (e) => { if (e.key === KEY) apply(false); }); // other tabs

  document.addEventListener("DOMContentLoaded", () => {
    apply(true);
    for (const item of document.querySelectorAll("#theme-menu [data-theme]")) {
      item.addEventListener("click", () => {
        choose(item.dataset.theme);
        item.closest("details").open = false;
      });
    }
    const menus = () => document.querySelectorAll("details.menu[open]");
    document.addEventListener("click", (e) => {
      for (const menu of menus()) if (!menu.contains(e.target)) menu.open = false;
    });
    document.addEventListener("keydown", (e) => {
      if (e.key !== "Escape") return;
      for (const menu of menus()) { menu.open = false; menu.querySelector("summary").focus(); }
    });
  });
})();
