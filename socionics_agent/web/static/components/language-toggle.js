// EN / 中文 switch shown in the app header (and so on the login and consent
// screens too). The language is decided in the browser (strings.js reads
// localStorage at load), so switching saves the choice, keeps any unsent
// composer text, and reloads; the server transcript restores everything else.

import { LANGUAGE, LANGUAGE_STORAGE_KEY } from "../strings.js";

export const DRAFT_STASH_KEY = "socionics.language_draft";
const COMPOSER_SELECTOR = ".composer__input";

// Language names are shown in their own language on purpose, so they are not
// part of the translated string tables.
const OPTIONS = [
  { code: "en", text: "EN", label: "English" },
  { code: "zh", text: "中文", label: "中文" },
];

function stashComposerDraft() {
  const composer = document.querySelector(COMPOSER_SELECTOR);
  if (!composer || !composer.value) return;
  try {
    window.sessionStorage.setItem(DRAFT_STASH_KEY, composer.value);
  } catch {
    // Losing the draft is better than blocking the switch.
  }
}

/** Returns the stashed composer draft once, clearing it. */
export function takeStashedDraft() {
  try {
    const draft = window.sessionStorage.getItem(DRAFT_STASH_KEY);
    if (draft !== null) window.sessionStorage.removeItem(DRAFT_STASH_KEY);
    return draft || "";
  } catch {
    return "";
  }
}

export function switchLanguage(code) {
  if (code === LANGUAGE) return;
  try {
    window.localStorage.setItem(LANGUAGE_STORAGE_KEY, code);
  } catch {
    // Storage blocked: the page reloads in the default language.
  }
  stashComposerDraft();
  window.location.reload();
}

/** Fills `container` with one button per language; the current one is pressed. */
export function mountLanguageToggle(container) {
  container.textContent = "";
  for (const option of OPTIONS) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "link-button language-toggle__option";
    button.textContent = option.text;
    button.lang = option.code;
    button.setAttribute("aria-label", option.label);
    button.setAttribute("aria-pressed", String(option.code === LANGUAGE));
    button.addEventListener("click", () => switchLanguage(option.code));
    container.appendChild(button);
  }
}
