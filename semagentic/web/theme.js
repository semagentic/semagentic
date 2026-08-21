/* Which of the two themes this page is drawn in, and where that is remembered.
 *
 * Loaded from `<head>`, before the stylesheet has anything to paint. That is
 * the whole reason this is its own file: a light-theme user whose theme were
 * applied by a script at the end of the body would watch the page arrive dark
 * and then turn over. A blocking script this small costs less than that flash.
 *
 * **`data-theme` always holds a resolved theme**, `light` or `dark`, never
 * `system`. Working out what the system means is done here, so the stylesheet
 * has one block of tokens per theme and no media query — a `prefers-color-scheme`
 * rule would be a second place the light palette lived.
 *
 * **The setting is this browser's, not the install's.** A theme is a fact about
 * where somebody is sitting — the room, the screen, the hour — rather than
 * about the graph they are editing, so two tabs on two machines may honestly
 * disagree and the supervisor is not asked to arbitrate. `localStorage` is
 * therefore right and a settings file would not be.
 */

"use strict";

const THEME_KEY = "semagentic.theme";

// What may be chosen, and what is meant by each. `system` is not a theme; it is
// a standing instruction to keep asking the browser what the theme is.
const THEMES = ["system", "light", "dark"];
const DEFAULT_THEME = "system";

/** What the user chose: `system`, `light` or `dark`.
 *
 * Storage that refuses to answer — a browser with it turned off, a page opened
 * in a mode that has none — means the default rather than an error. Losing a
 * theme is not worth a page that will not draw.
 */
function themeSetting() {
  let stored = null;
  try {
    stored = window.localStorage.getItem(THEME_KEY);
  } catch (e) {
    stored = null;
  }
  return THEMES.includes(stored) ? stored : DEFAULT_THEME;
}

/** The theme a setting actually means, now.
 *
 * `system` is answered by asking the browser, which is the only thing that
 * knows — and the answer changes under a page that stays open, which is what
 * the listener at the bottom is for.
 */
function resolveTheme(setting) {
  if (setting === "light" || setting === "dark") return setting;
  return window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches
    ? "light"
    : "dark";
}

/** The theme being drawn right now, as the stylesheet sees it. */
function activeTheme() {
  return document.documentElement.dataset.theme === "light" ? "light" : "dark";
}

/** Remember a choice and draw in it. Returns the theme that is now showing.
 *
 * `onThemeChange` is what the rest of the page hangs off: the stylesheet
 * follows the attribute on its own, but the two swatch tables in `workflow.js`
 * are javascript and have to be redrawn.
 */
function setTheme(setting) {
  const chosen = THEMES.includes(setting) ? setting : DEFAULT_THEME;
  try {
    window.localStorage.setItem(THEME_KEY, chosen);
  } catch (e) {
    // A theme that cannot be remembered still applies for this page's life.
  }
  return applyTheme();
}

function applyTheme() {
  const was = document.documentElement.dataset.theme;
  const theme = resolveTheme(themeSetting());
  document.documentElement.dataset.theme = theme;
  if (theme !== was && typeof window.onThemeChange === "function") window.onThemeChange(theme);
  return theme;
}

applyTheme();

// The system's answer changes under a page that is already open — at dusk, on a
// laptop lid closing, when somebody flips a switch. Followed only while the
// setting is `system`, which `applyTheme` decides for itself.
if (window.matchMedia) {
  window.matchMedia("(prefers-color-scheme: light)").addEventListener("change", applyTheme);
}
