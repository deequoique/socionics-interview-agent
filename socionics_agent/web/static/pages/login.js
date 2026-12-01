// Login page: contact -> code (+ consent) -> verified. Also renders the
// post-login consent-only fallback step when a session exists but GET
// /api/me still reports consent_required (PRD R2's "if /me later says
// consent_required show the checkbox and call POST /api/me/consent").

import { api, errorMessage } from "../api.js";
import { CONSENT_VERSION, STRINGS } from "../strings.js";

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

/**
 * @param {HTMLElement} container
 * @param {{
 *   step?: "contact"|"consent",
 *   intendedPath?: string,
 *   onLoggedIn: (path: string) => void,
 * }} options
 */
export function renderLogin(container, { step: initialStep = "contact", intendedPath = "/interview", onLoggedIn }) {
  let step = initialStep; // "contact" | "code" | "consent"
  let contact = "";
  let pending = false;
  let errorText = "";

  render();

  function render() {
    container.innerHTML = "";
    const section = el("section", "auth-card");
    section.setAttribute("aria-labelledby", "login-heading");
    section.appendChild(el("h1", null, STRINGS.login.title)).id = "login-heading";

    if (errorText) {
      const alert = el("p", "form-error", errorText);
      alert.setAttribute("role", "alert");
      section.appendChild(alert);
    }

    if (step === "contact") section.appendChild(renderContactForm());
    else if (step === "code") section.appendChild(renderCodeForm());
    else section.appendChild(renderConsentForm());

    container.appendChild(section);
  }

  function renderContactForm() {
    const form = document.createElement("form");
    form.noValidate = true;

    const label = el("label", null, STRINGS.login.contactLabel);
    label.htmlFor = "contact-input";
    const input = document.createElement("input");
    input.id = "contact-input";
    input.name = "contact";
    input.type = "email";
    input.required = true;
    input.autocomplete = "email";
    input.placeholder = STRINGS.login.contactPlaceholder;
    input.value = contact;

    const submit = el("button", "button button--primary", pending ? STRINGS.login.requestingCode : STRINGS.login.requestCode);
    submit.type = "submit";
    submit.disabled = pending;

    form.append(label, input, submit);
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const value = input.value.trim();
      if (!value) return;
      contact = value;
      pending = true;
      errorText = "";
      render();
      try {
        await api.post("/api/auth/code", { contact });
        step = "code";
      } catch (error) {
        errorText = errorMessage(error);
      } finally {
        pending = false;
        render();
      }
    });
    return form;
  }

  function renderCodeForm() {
    const form = document.createElement("form");
    form.noValidate = true;

    form.appendChild(el("p", "form-hint", STRINGS.login.codeSentHint));

    const codeLabel = el("label", null, STRINGS.login.codeLabel);
    codeLabel.htmlFor = "code-input";
    const codeInput = document.createElement("input");
    codeInput.id = "code-input";
    codeInput.name = "code";
    codeInput.type = "text";
    codeInput.inputMode = "numeric";
    codeInput.autocomplete = "one-time-code";
    codeInput.required = true;
    codeInput.placeholder = STRINGS.login.codePlaceholder;

    const consentLabel = el("label", "consent-check");
    const consentInput = document.createElement("input");
    consentInput.type = "checkbox";
    consentInput.id = "consent-checkbox";
    consentLabel.htmlFor = "consent-checkbox";
    const consentText = el("span", null, STRINGS.login.consentSentence(STRINGS.login.consentPrefix, STRINGS.login.consentLinkText, STRINGS.login.consentProviderNotice));
    consentLabel.append(consentInput, consentText);

    const submit = el("button", "button button--primary", pending ? STRINGS.login.verifying : STRINGS.login.verify);
    submit.type = "submit";
    submit.disabled = pending;

    const back = el("button", "link-button", STRINGS.login.changeContact);
    back.type = "button";
    back.addEventListener("click", () => {
      step = "contact";
      errorText = "";
      render();
    });

    form.append(codeLabel, codeInput, consentLabel, submit, back);
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (!consentInput.checked) {
        errorText = STRINGS.login.consentRequired;
        render();
        return;
      }
      pending = true;
      errorText = "";
      render();
      try {
        const { data } = await api.post("/api/auth/verify", {
          contact,
          code: codeInput.value.trim(),
          consent_version: CONSENT_VERSION,
        });
        if (data && data.consent_required) {
          step = "consent";
          pending = false;
          render();
          return;
        }
        onLoggedIn(intendedPath);
      } catch (error) {
        errorText = errorMessage(error);
        pending = false;
        render();
      }
    });
    return form;
  }

  function renderConsentForm() {
    const form = document.createElement("form");
    form.noValidate = true;

    const consentLabel = el("label", "consent-check");
    const consentInput = document.createElement("input");
    consentInput.type = "checkbox";
    consentInput.id = "consent-checkbox-fallback";
    consentLabel.htmlFor = "consent-checkbox-fallback";
    const consentText = el("span", null, STRINGS.login.consentSentence(STRINGS.login.consentPrefix, STRINGS.login.consentLinkText, STRINGS.login.consentProviderNotice));
    consentLabel.append(consentInput, consentText);

    const submit = el("button", "button button--primary", pending ? STRINGS.login.verifying : STRINGS.login.verify);
    submit.type = "submit";
    submit.disabled = pending;

    form.append(consentLabel, submit);
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (!consentInput.checked) {
        errorText = STRINGS.login.consentRequired;
        render();
        return;
      }
      pending = true;
      errorText = "";
      render();
      try {
        await api.post("/api/me/consent", { version: CONSENT_VERSION });
        onLoggedIn(intendedPath);
      } catch (error) {
        errorText = errorMessage(error);
        pending = false;
        render();
      }
    });
    return form;
  }
}
