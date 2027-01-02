import dark from "@/app/icon-dark.svg";
import light from "@/app/icon-light.svg";

export type Theme = "system" | "day" | "night" | "radar";
export const THEMES: [Theme, string][] = [["system", "System"], ["day", "Day"], ["night", "Night"], ["radar", "Radar"]];

/** Runs before paint so a saved dark theme doesn't flash light. "light" and "dark" were saved by the old toggle. */
export const THEME_SCRIPT = `(function(){var t;try{t=localStorage.getItem("theme")}catch(e){}t={light:"day",dark:"night"}[t]||t;
if(!/^(day|night|radar)$/.test(t))t=matchMedia("(prefers-color-scheme: dark)").matches?"night":"day";document.documentElement.dataset.theme=t})()`;

/** The tab's icon goes by the browser's light or dark setting, not the app's theme, because the tab does too. Two files, not one with a
 *  media query: browsers keep a drawn icon by its address, so one file could come back in the color of the last time it was drawn. */
export const ICON_SCRIPT = `(function(){var q=matchMedia("(prefers-color-scheme: dark)"),l=document.createElement("link");l.rel="icon";l.type="image/svg+xml";
function set(){l.href=q.matches?${JSON.stringify(dark.src)}:${JSON.stringify(light.src)}}set();document.head.appendChild(l);q.addEventListener("change",set)})()`;

const CHANGED = "flightlens-theme";

export function savedTheme(): Theme {
  let saved: string | null = null;
  try { saved = localStorage.getItem("theme"); } catch { /* storage blocked: match the system */ }
  if (saved === "light") return "day";
  if (saved === "dark") return "night";
  return THEMES.some(([t]) => t === saved) ? (saved as Theme) : "system";
}

function apply(theme: Theme) {
  document.documentElement.dataset.theme = theme !== "system" ? theme : matchMedia("(prefers-color-scheme: dark)").matches ? "night" : "day";
}

export function chooseTheme(theme: Theme) {
  try { localStorage.setItem("theme", theme); } catch { /* still applies until the page is reloaded */ }
  apply(theme);
  window.dispatchEvent(new CustomEvent(CHANGED, { detail: theme }));
}

/** For useSyncExternalStore: follows this page, other tabs, and the system setting. */
export function onTheme(change: () => void) {
  const system = matchMedia("(prefers-color-scheme: dark)");
  const update = () => { apply(savedTheme()); change(); };
  system.addEventListener("change", update);
  window.addEventListener("storage", update);
  window.addEventListener(CHANGED, change);
  return () => {
    system.removeEventListener("change", update);
    window.removeEventListener("storage", update);
    window.removeEventListener(CHANGED, change);
  };
}
