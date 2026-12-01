// Interview page: pre-start panel (import + prior result + demographics),
// then the chat itself (transcript long-poll, optimistic send with a
// localStorage draft, thinking panel/drawer). See
// .trellis/tasks/09-26-web-frontend/{prd,design}.md.

import { api, bindVisualViewportOffset, createPollLoop, errorMessage } from "../api.js";
import { LANGUAGE, SOCIONICS_TYPE_CODES, STRINGS } from "../strings.js";
import { takeStashedDraft } from "../components/language-toggle.js";
import {
  applyTraceResponse,
  createThinkingStore,
  matchTraceToAssistantSeq,
  cumulativeFactCount,
  renderNotebook,
} from "../components/thinking.js";

const POLL_WAIT_SECONDS = 20;
const DRAFT_KEY_PREFIX = "soc_draft_";

// One care-card line per clause. Chinese splits after 「；」/「。」; English
// after ". " / "; " (a dot inside a word or number does not split).
const CLAUSE_RE_ZH = /[^；。\n]+[；。]?/g;
const CLAUSE_RE_EN = /[^\n]+?(?:[.;](?=\s)|(?=\n)|$)/g;
const CLAUSE_RE = LANGUAGE === "zh" ? CLAUSE_RE_ZH : CLAUSE_RE_EN;

// Phone numbers are never written in the front end: the paused reply's own
// text (from data/guardrails/rules.v2.json) is scanned for them. Longest
// alternatives first; digit look-arounds stop a number matching inside a longer one.
const HELPLINE_NUMBER_RE = /(?<!\d)(9151\s?1767|12356|1767|995|120)(?!\d)/g;

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function cryptoRandomId() {
  if (window.crypto && typeof window.crypto.randomUUID === "function") {
    return window.crypto.randomUUID();
  }
  return `id-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

function isTouchDevice() {
  return "ontouchstart" in window || navigator.maxTouchPoints > 0;
}

function loadDraft(runId) {
  try {
    const raw = window.localStorage.getItem(DRAFT_KEY_PREFIX + runId);
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

// Options show under the newest assistant message only while it is the last
// transcript turn (nothing answered yet), no send is in flight and the run is
// in ordinary conversation (not paused for support, not in the final review).
export function visibleOptions(turns, { draft, runStatus, runtimeStatus }) {
  if (draft || runStatus !== "active") return [];
  if (runtimeStatus === "paused_for_support" || runtimeStatus === "awaiting_final_review") return [];
  const last = turns[turns.length - 1];
  if (!last || last.speaker !== "assistant" || !Array.isArray(last.options)) return [];
  return last.options;
}

function saveDraft(runId, draft) {
  try {
    window.localStorage.setItem(DRAFT_KEY_PREFIX + runId, JSON.stringify(draft));
  } catch {
    // Storage unavailable (private mode, quota): the draft simply will not
    // survive a reload -- never fatal to sending.
  }
}

function clearDraft(runId) {
  try {
    window.localStorage.removeItem(DRAFT_KEY_PREFIX + runId);
  } catch {
    // ignore
  }
}

/**
 * Splits a crisis reply into plain text and recognised helpline numbers.
 * Each number gets a `tel:` href, except an 8-digit one (a WhatsApp line),
 * which opens a WhatsApp chat instead.
 */
export function findHelplines(text) {
  const matches = [];
  for (const match of String(text).matchAll(HELPLINE_NUMBER_RE)) {
    const display = match[1];
    const digits = display.replace(/\s/g, "");
    const href = digits.length === 8 ? `https://wa.me/65${digits}` : `tel:${digits}`;
    matches.push({ index: match.index, display, digits, href, whatsapp: digits.length === 8 });
  }
  return matches;
}

/** @returns {() => void} teardown */
export function renderInterviewPage(container, { requireLogin, navigate }) {
  const page = el("section", "interview-page");
  page.setAttribute("aria-labelledby", "interview-heading");
  container.appendChild(page);

  let teardownChat = null;

  bootstrap();

  async function bootstrap() {
    try {
      const response = await api.get("/api/runs/active");
      if (response.status === 204) {
        const lastReport = await findLastReport();
        if (lastReport && lastReport.pending) {
          navigate(`/report/${lastReport.runId}`, { replace: true });
          return;
        }
        renderPreStart(lastReport && lastReport.ready ? lastReport : null);
      } else {
        enterChat(response.data.run_id);
      }
    } catch (error) {
      if (error.errorCode === "unauthenticated") {
        requireLogin("/interview");
        return;
      }
      renderFatalError(error);
    }
  }

  // The newest run decides: a completed one whose report is still being
  // written sends the person to its loading page; a finished report only
  // shows a link on the start page. Best effort, never blocks starting.
  async function findLastReport() {
    try {
      const { data } = await api.get("/api/runs");
      const latest = data.runs[0];
      if (!latest || latest.status !== "completed" || !latest.report) return null;
      const status = latest.report.status;
      return {
        runId: latest.run_id,
        pending: status === "pending" || status === "running",
        ready: status === "ready",
      };
    } catch {
      return null;
    }
  }

  function renderFatalError(error) {
    page.innerHTML = "";
    const p = el("p", "form-error", errorMessage(error));
    p.setAttribute("role", "alert");
    page.appendChild(p);
  }

  // ---------------------------------------------------------------------
  // Pre-start panel
  // ---------------------------------------------------------------------

  function renderPreStart(lastReport) {
    page.innerHTML = "";
    page.appendChild(el("h1", null, STRINGS.interview.preStartTitle)).id = "interview-heading";
    if (lastReport) {
      const note = el("p", "banner banner--last-report", `${STRINGS.interview.lastReportReady} `);
      const link = el("a", null, STRINGS.interview.lastReportLink);
      link.href = `/report/${lastReport.runId}`;
      link.dataset.nav = "true";
      note.appendChild(link);
      page.appendChild(note);
    }

    const form = document.createElement("form");
    form.className = "prestart-form";
    form.noValidate = true;

    const importSection = buildImportSection();
    const priorSection = buildPriorResultSection();
    const demographicsSection = buildDemographicsSection();

    const errorParagraph = el("p", "form-error");
    errorParagraph.setAttribute("role", "alert");
    errorParagraph.hidden = true;

    const submit = el("button", "button button--primary", STRINGS.interview.start);
    submit.type = "submit";

    form.append(importSection.fieldset, priorSection.fieldset, demographicsSection.details, errorParagraph, submit);

    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (importSection.hasFile() && importSection.hasText()) {
        errorParagraph.hidden = false;
        errorParagraph.textContent = STRINGS.interview.importConflict;
        return;
      }
      submit.disabled = true;
      submit.textContent = STRINGS.interview.starting;
      errorParagraph.hidden = true;
      try {
        const formData = new FormData();
        importSection.appendTo(formData);
        priorSection.appendTo(formData);
        demographicsSection.appendTo(formData);
        const { data } = await api.post("/api/runs", formData);
        enterChat(data.run_id);
      } catch (error) {
        if (error.errorCode === "unauthenticated") {
          requireLogin("/interview");
          return;
        }
        errorParagraph.hidden = false;
        errorParagraph.textContent = errorMessage(error);
        submit.disabled = false;
        submit.textContent = STRINGS.interview.start;
      }
    });

    page.appendChild(form);
  }

  function buildImportSection() {
    const fieldset = document.createElement("fieldset");
    fieldset.className = "field-group";
    const legend = document.createElement("legend");
    legend.textContent = STRINGS.interview.importSectionTitle;
    const hint = el("p", "field-hint", STRINGS.interview.importHint);

    const textLabel = el("label", null, STRINGS.interview.importTextLabel);
    textLabel.htmlFor = "import-text";
    const textarea = document.createElement("textarea");
    textarea.id = "import-text";
    textarea.name = "import_text";
    textarea.rows = 6;

    const fileLabel = el("label", null, STRINGS.interview.importFileLabel);
    fileLabel.htmlFor = "import-file";
    const fileInput = document.createElement("input");
    fileInput.id = "import-file";
    fileInput.name = "import_file";
    fileInput.type = "file";
    fileInput.accept = ".docx,.txt";
    // The native control's button/status text follows the browser UI language,
    // so hide it and draw our own label + file name from STRINGS.
    fileInput.className = "visually-hidden";
    const pickButton = el("label", "button file-picker__button", STRINGS.interview.importFileButton);
    pickButton.htmlFor = "import-file";
    // The field label above already names the input; avoid a second name.
    pickButton.setAttribute("aria-hidden", "true");
    const fileName = el("span", "file-picker__name", STRINGS.interview.importFileNone);
    const filePicker = el("div", "file-picker");
    filePicker.append(fileInput, pickButton, fileName);

    textarea.addEventListener("input", () => {
      if (textarea.value.trim()) {
        fileInput.value = "";
        fileName.textContent = STRINGS.interview.importFileNone;
      }
    });
    fileInput.addEventListener("change", () => {
      if (fileInput.files.length) {
        textarea.value = "";
        fileName.textContent = fileInput.files[0].name;
      } else {
        fileName.textContent = STRINGS.interview.importFileNone;
      }
    });

    fieldset.append(legend, hint, textLabel, textarea, fileLabel, filePicker);

    return {
      fieldset,
      hasText: () => textarea.value.trim() !== "",
      hasFile: () => fileInput.files.length > 0,
      appendTo(formData) {
        if (fileInput.files.length > 0) formData.append("import_file", fileInput.files[0]);
        else if (textarea.value.trim()) formData.append("import_text", textarea.value.trim());
      },
    };
  }

  function buildSelect(id, optionsMap, emptyText) {
    const select = document.createElement("select");
    select.id = id;
    if (emptyText !== undefined) {
      const empty = document.createElement("option");
      empty.value = "";
      empty.textContent = emptyText;
      select.appendChild(empty);
    }
    for (const [value, text] of Object.entries(optionsMap)) {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = text;
      select.appendChild(option);
    }
    return select;
  }

  function buildPriorResultSection() {
    const fieldset = document.createElement("fieldset");
    fieldset.className = "field-group";
    fieldset.appendChild(document.createElement("legend")).textContent = STRINGS.interview.priorResultTitle;

    const typeLabel = el("label", null, STRINGS.interview.priorResultTypeLabel);
    typeLabel.htmlFor = "prior-type";
    const typeOptions = Object.fromEntries(SOCIONICS_TYPE_CODES.map((code) => [code, code]));
    const typeSelect = buildSelect("prior-type", typeOptions, STRINGS.interview.priorResultTypeEmpty);

    const sourceLabel = el("label", null, STRINGS.interview.priorResultSourceLabel);
    sourceLabel.htmlFor = "prior-source";
    const sourceSelect = buildSelect("prior-source", STRINGS.interview.priorResultSource);

    const noteLabel = el("label", null, STRINGS.interview.priorResultNoteLabel);
    noteLabel.htmlFor = "prior-note";
    const noteInput = document.createElement("textarea");
    noteInput.id = "prior-note";
    noteInput.rows = 2;
    noteInput.maxLength = 500;

    fieldset.append(typeLabel, typeSelect, sourceLabel, sourceSelect, noteLabel, noteInput);

    return {
      fieldset,
      appendTo(formData) {
        const claimedType = typeSelect.value || null;
        const note = noteInput.value.trim() || null;
        if (!claimedType && !note) return;
        formData.append(
          "self_report",
          JSON.stringify({ claimed_type: claimedType, source_kind: sourceSelect.value, note }),
        );
      },
    };
  }

  function buildDemographicsSection() {
    const details = document.createElement("details");
    details.className = "field-group";
    details.appendChild(document.createElement("summary")).textContent = STRINGS.interview.demographicsTitle;

    const ageLabel = el("label", null, STRINGS.interview.demographicsAgeBand);
    ageLabel.htmlFor = "demo-age";
    const ageSelect = buildSelect("demo-age", STRINGS.interview.ageBandOptions, STRINGS.interview.priorResultTypeEmpty);

    const genderLabel = el("label", null, STRINGS.interview.demographicsGender);
    genderLabel.htmlFor = "demo-gender";
    const genderSelect = buildSelect("demo-gender", STRINGS.interview.genderOptions, STRINGS.interview.priorResultTypeEmpty);

    const occupationLabel = el("label", null, STRINGS.interview.demographicsOccupation);
    occupationLabel.htmlFor = "demo-occupation";
    const occupationInput = document.createElement("input");
    occupationInput.type = "text";
    occupationInput.id = "demo-occupation";
    occupationInput.maxLength = 100;

    const regionLabel = el("label", null, STRINGS.interview.demographicsRegion);
    regionLabel.htmlFor = "demo-region";
    const regionInput = document.createElement("input");
    regionInput.type = "text";
    regionInput.id = "demo-region";
    regionInput.maxLength = 100;

    details.append(ageLabel, ageSelect, genderLabel, genderSelect, occupationLabel, occupationInput, regionLabel, regionInput);

    return {
      details,
      appendTo(formData) {
        const profile = {
          age_band: ageSelect.value || null,
          gender: genderSelect.value || null,
          occupation: occupationInput.value.trim() || null,
          region: regionInput.value.trim() || null,
        };
        if (Object.values(profile).every((value) => value === null)) return;
        formData.append("profile", JSON.stringify(profile));
      },
    };
  }

  // ---------------------------------------------------------------------
  // Chat
  // ---------------------------------------------------------------------

  function enterChat(runId) {
    page.innerHTML = "";
    page.appendChild(el("h1", "sr-only", STRINGS.brand)).id = "interview-heading";
    teardownChat = mountChat(page, runId, { requireLogin, navigate });
  }

  return () => {
    if (teardownChat) teardownChat();
  };
}

function mountChat(root, runId, { requireLogin, navigate }) {
  const layout = el("div", "interview-layout");
  const chatColumn = el("div", "chat-column");

  const importInfo = el("p", "import-info");
  importInfo.hidden = true;

  const offlineBanner = el("p", "banner banner--offline", STRINGS.interview.reconnecting);
  offlineBanner.setAttribute("role", "status");
  offlineBanner.hidden = true;

  const completedBanner = el("p", "banner banner--completed");
  completedBanner.hidden = true;

  const messageList = document.createElement("ol");
  messageList.className = "chat-messages";
  messageList.setAttribute("aria-live", "polite");
  messageList.setAttribute("aria-label", STRINGS.interview.messagesLabel);

  const busyIndicator = el("p", "chat-busy", STRINGS.interview.busy);
  busyIndicator.hidden = true;

  const chatError = el("p", "form-error");
  chatError.setAttribute("role", "alert");
  chatError.hidden = true;

  const composer = document.createElement("form");
  composer.className = "composer";
  const textarea = document.createElement("textarea");
  textarea.className = "composer__input";
  textarea.placeholder = STRINGS.interview.composerPlaceholder;
  textarea.setAttribute("aria-label", STRINGS.interview.composerPlaceholder);
  textarea.rows = 1;
  // Text typed before an EN / 中文 switch comes back once after the reload.
  textarea.value = takeStashedDraft();
  const sendButton = el("button", "composer__send", STRINGS.interview.send);
  sendButton.type = "submit";
  const finishButton = el("button", "composer__finish", STRINGS.interview.finish);
  finishButton.type = "button";
  composer.append(textarea, sendButton, finishButton);

  // Only offered while the run is paused for support; sends the same
  // ":continue" command the CLI uses through the normal turn path.
  const resumeBar = el("div", "support-resume");
  resumeBar.hidden = true;
  const resumeButton = el("button", "support-resume__button", STRINGS.interview.resumeAfterSupport);
  resumeButton.type = "button";
  resumeBar.appendChild(resumeButton);

  // End-of-interview review (HITL): the list of "things I noted". Shown only
  // while the runtime waits in awaiting_final_review and the transcript
  // response carried the items; the buttons post ordinary command turns.
  const reviewCard = el("section", "review-card");
  reviewCard.hidden = true;

  chatColumn.append(importInfo, offlineBanner, completedBanner, messageList, busyIndicator, chatError, resumeBar, reviewCard, composer);

  const drawer = document.createElement("aside");
  drawer.className = "thinking-drawer";
  drawer.setAttribute("aria-label", STRINGS.interview.notebook.title);
  // Below 768px the notebook is a bottom drawer; the handle opens/closes it.
  const drawerHandle = el("button", "notebook__handle", STRINGS.interview.notebook.drawerOpen);
  drawerHandle.type = "button";
  drawerHandle.setAttribute("aria-expanded", "false");
  const notebook = el("div", "notebook");
  const notebookHead = el("div", "notebook__head");
  const notebookTitle = el("h2", "notebook__title", STRINGS.interview.notebook.title);
  const notebookMeta = el("span", "notebook__meta");
  const notebookLatest = el("button", "notebook__latest", STRINGS.interview.notebook.latest);
  notebookLatest.type = "button";
  notebookLatest.hidden = true;
  notebookHead.append(notebookTitle, notebookMeta, notebookLatest);
  const drawerBody = el("div", "thinking-drawer__body");
  notebook.append(notebookHead, drawerBody);
  drawer.append(drawerHandle, notebook);

  function setDrawerOpen(open) {
    drawer.classList.toggle("is-open", open);
    drawerHandle.setAttribute("aria-expanded", String(open));
    drawerHandle.textContent = open ? STRINGS.interview.notebook.drawerClose : STRINGS.interview.notebook.drawerOpen;
  }
  drawerHandle.addEventListener("click", () => setDrawerOpen(!drawer.classList.contains("is-open")));

  layout.append(chatColumn, drawer);
  root.appendChild(layout);

  const unbindViewport = bindVisualViewportOffset();

  // --- state ---
  let lastSeq = 0;
  const transcriptTurns = [];
  let runStatus = "active";
  let runtimeStatus = "";
  let reviewItems = null;
  let reviewBusy = false;
  let finishRequested = false;
  let draft = loadDraft(runId);
  let flushingDraft = false;
  const thinkingStore = createThinkingStore();
  let thinkingDisabled = false;
  // Trace seq of the turn the notebook shows; null follows the latest turn.
  let selectedTraceSeq = null;
  let stickToBottom = true;
  let renderedCount = 0;

  function showChatError(text) {
    chatError.hidden = !text;
    chatError.textContent = text || "";
  }

  function updateComposerState() {
    const paused = runStatus === "active" && runtimeStatus === "paused_for_support";
    const disabled = Boolean(draft) || runStatus !== "active" || paused;
    textarea.disabled = disabled;
    const reviewing = isReviewing();
    const placeholder = paused
      ? STRINGS.interview.composerPausedPlaceholder
      : reviewing
        ? STRINGS.interview.review.composerPlaceholder
        : STRINGS.interview.composerPlaceholder;
    textarea.placeholder = placeholder;
    textarea.setAttribute("aria-label", placeholder);
    sendButton.disabled = disabled;
    // After a successful finish post the button stays off until the run
    // leaves the state that finish was requested from (see applyTranscript).
    finishButton.disabled = finishRequested || runStatus !== "active";
    resumeBar.hidden = !(runStatus === "active" && runtimeStatus === "paused_for_support");
    renderReviewCard();
  }

  function isReviewing() {
    return runStatus === "active" && runtimeStatus === "awaiting_final_review" && Array.isArray(reviewItems);
  }

  async function postCommand(text) {
    reviewBusy = true;
    renderReviewCard();
    try {
      await api.post(`/api/runs/${runId}/turns`, { text, client_turn_id: cryptoRandomId() });
      showChatError("");
    } catch (error) {
      if (error.errorCode === "unauthenticated") {
        requireLogin("/interview");
        return;
      }
      if (error.errorCode !== "turn_in_progress") showChatError(errorMessage(error));
    } finally {
      reviewBusy = false;
      renderReviewCard();
    }
  }

  function renderReviewCard() {
    reviewCard.hidden = !isReviewing();
    reviewCard.innerHTML = "";
    if (!isReviewing()) return;
    const copy = STRINGS.interview.review;
    reviewCard.appendChild(el("h2", "review-card__title", copy.title));
    reviewCard.appendChild(el("p", "review-card__hint", copy.hint));
    const list = el("ul", "review-card__list");
    for (const item of reviewItems) {
      const row = el("li", item.removed ? "review-item is-removed" : "review-item");
      row.appendChild(el("span", "review-item__text", item.text));
      if (!item.removed) {
        const remove = el("button", "review-item__remove", copy.remove);
        remove.type = "button";
        remove.setAttribute("aria-label", copy.removeLabel(item.text));
        remove.disabled = reviewBusy;
        remove.addEventListener("click", () => postCommand(`:review_remove ${item.item_id}`));
        row.appendChild(remove);
      }
      list.appendChild(row);
    }
    reviewCard.appendChild(list);
    const confirm = el("button", "review-card__confirm", copy.confirm);
    confirm.type = "button";
    confirm.disabled = reviewBusy;
    confirm.addEventListener("click", () => postCommand(":review_confirm"));
    reviewCard.appendChild(confirm);
  }

  function renderMessages() {
    const previousScroll = messageList.scrollTop;
    messageList.innerHTML = "";
    const matches = thinkingDisabled ? new Map() : matchTraceToAssistantSeq(thinkingStore, transcriptTurns);
    const paused = runStatus === "active" && runtimeStatus === "paused_for_support";
    const lastAssistant = [...transcriptTurns].reverse().find((turn) => turn.speaker === "assistant");
    let careCard = null;
    for (const turn of transcriptTurns) {
      const traceTurn = matches.get(turn.seq);
      if (paused && lastAssistant && turn.seq === lastAssistant.seq) {
        careCard = renderCareCard(turn);
        messageList.appendChild(careCard);
      } else {
        messageList.appendChild(renderMessageItem(turn, traceTurn));
      }
    }
    if (draft) {
      messageList.appendChild(renderPendingMessageItem(draft));
    }
    const options = visibleOptions(transcriptTurns, { draft, runStatus, runtimeStatus });
    if (options.length) messageList.appendChild(renderOptionButtons(options));
    // The resume button lives inside the care card while paused; the node is
    // moved (not recreated) so its click handler and disabled state survive.
    if (careCard) careCard.appendChild(resumeBar);
    else chatColumn.insertBefore(resumeBar, composer);
    updateDrawer(matches);
    keepScrollPosition(previousScroll);
  }

  // The list rebuilds on every render. Follow the newest message unless the
  // person scrolled up; on a phone the list does not scroll itself, so the
  // window follows instead.
  function keepScrollPosition(previousScroll) {
    const count = messageList.children.length;
    const grew = count > renderedCount;
    renderedCount = count;
    if (stickToBottom) {
      messageList.scrollTop = messageList.scrollHeight;
      if (grew && messageList.scrollHeight <= messageList.clientHeight) {
        window.scrollTo(0, document.body.scrollHeight);
      }
    } else {
      messageList.scrollTop = previousScroll;
    }
  }

  messageList.addEventListener("scroll", () => {
    stickToBottom = messageList.scrollHeight - messageList.scrollTop - messageList.clientHeight < 40;
  });

  function renderMessageItem(turn, traceTurn) {
    const li = document.createElement("li");
    li.className = `message message--${turn.speaker}`;
    li.appendChild(el("p", "message__text", turn.text));
    if (turn.speaker === "assistant" && !thinkingDisabled && traceTurn) {
      const selected = selectedTraceSeq === traceTurn.seq;
      if (selected) li.classList.add("is-selected");
      const button = el(
        "button",
        "message__trace",
        selected ? STRINGS.interview.thinkingToggleSelected : STRINGS.interview.thinkingToggle,
      );
      button.type = "button";
      button.addEventListener("click", () => {
        selectedTraceSeq = traceTurn.seq;
        setDrawerOpen(true);
        renderMessages();
      });
      li.appendChild(button);
    }
    return li;
  }

  // The paused reply as a care card: its own text, one clause per line
  // (split after 「；」, 「。」 and English sentence ends), with helpline numbers found in that text
  // turned into emphasised links. The resume button is appended by
  // renderMessages.
  function renderCareCard(turn) {
    const li = document.createElement("li");
    li.className = "care-card";
    const helplines = findHelplines(turn.text);
    for (const clause of String(turn.text).matchAll(CLAUSE_RE)) {
      const start = clause.index;
      const end = start + clause[0].length;
      const line = el("p", "care-card__clause");
      let cursor = start;
      for (const helpline of helplines) {
        if (helpline.index < start || helpline.index >= end) continue;
        line.append(turn.text.slice(cursor, helpline.index));
        const link = el("a", "care-card__inline", helpline.display);
        link.href = helpline.href;
        if (helpline.whatsapp) {
          link.target = "_blank";
          link.rel = "noopener noreferrer";
        }
        line.append(link);
        cursor = helpline.index + helpline.display.length;
      }
      line.append(turn.text.slice(cursor, end));
      li.appendChild(line);
    }
    return li;
  }

  function renderOptionButtons(options) {
    const li = el("li", "message-options");
    li.setAttribute("role", "group");
    li.setAttribute("aria-label", STRINGS.interview.optionsLabel);
    for (const option of options) {
      const button = el("button", "message-option", option);
      button.type = "button";
      button.addEventListener("click", () => submitDraft(option));
      li.appendChild(button);
    }
    li.appendChild(el("span", "message-options__hint", STRINGS.interview.optionsHint));
    return li;
  }

  function renderPendingMessageItem(pendingDraft) {
    const li = document.createElement("li");
    li.className = "message message--user message--pending";
    li.appendChild(el("p", "message__text", pendingDraft.text));
    const statusText = pendingDraft.seq === null ? STRINGS.interview.sending : STRINGS.interview.sendingWaitingReply;
    li.appendChild(el("span", "message__status", statusText));
    return li;
  }

  function updateDrawer(matches) {
    drawerBody.innerHTML = "";
    if (thinkingDisabled) {
      notebookMeta.textContent = "";
      notebookLatest.hidden = true;
      drawerBody.appendChild(el("p", "thinking-empty", STRINGS.interview.thinkingDisabledNotice));
      return;
    }
    const lastAssistant = [...transcriptTurns].reverse().find((turn) => turn.speaker === "assistant");
    const latestTrace = lastAssistant ? matches.get(lastAssistant.seq) : undefined;
    const traceTurn =
      selectedTraceSeq === null ? latestTrace : thinkingStore.turnsBySeq.get(selectedTraceSeq) || latestTrace;
    notebookLatest.hidden = selectedTraceSeq === null;
    notebookMeta.textContent = traceTurn ? STRINGS.interview.notebook.turn(traceTurn.seq) : "";
    const factTotal = traceTurn ? cumulativeFactCount(thinkingStore, traceTurn.seq) : 0;
    drawerBody.appendChild(renderNotebook(traceTurn, { factTotal }));
  }

  notebookLatest.addEventListener("click", () => {
    selectedTraceSeq = null;
    renderMessages();
  });

  // One honest line: the trace only arrives after a turn, so no live stage
  // names are shown.
  function setBusy(busy) {
    busyIndicator.hidden = !busy;
  }

  function importSummaryText(importData) {
    if (importData.outcome === "full") return STRINGS.interview.importOutcomeFull;
    if (importData.outcome === "partial") return STRINGS.interview.importOutcomePartial(importData.question_count);
    return STRINGS.interview.importOutcomeUnrecognized;
  }

  // A finished interview goes straight to its report page (loading view
  // while the report is written); only an abandoned one stays here.
  let endHandled = false;
  function onRunEnded() {
    if (endHandled) return;
    endHandled = true;
    if (runStatus === "completed") {
      navigate(`/report/${runId}`, { replace: true });
      return;
    }
    completedBanner.hidden = false;
    completedBanner.textContent = STRINGS.interview.abandonedBanner;
    composer.hidden = true;
  }

  async function loadRunDetail() {
    try {
      const { data } = await api.get(`/api/runs/${runId}`);
      runStatus = data.status;
      runtimeStatus = data.runtime_status || "";
      if (data.import) {
        importInfo.hidden = false;
        importInfo.textContent = importSummaryText(data.import);
      }
      if (runStatus === "completed" || runStatus === "abandoned") onRunEnded();
      updateComposerState();
      renderMessages();
    } catch (error) {
      if (error.errorCode === "unauthenticated") requireLogin("/interview");
    }
  }

  async function flushDraftIfNeeded(busy) {
    // A draft that already has a server seq was accepted; it is only
    // waiting for the transcript to echo it, so never POST it again.
    if (!draft || draft.seq !== null || flushingDraft || busy) {
      updateComposerState();
      return;
    }
    flushingDraft = true;
    try {
      const { data } = await api.post(`/api/runs/${runId}/turns`, {
        text: draft.text,
        client_turn_id: draft.clientTurnId,
        answer_kind: draft.answerKind === "choice" ? "choice" : "free",
      });
      draft = { ...draft, seq: data.seq };
      saveDraft(runId, draft);
      showChatError("");
    } catch (error) {
      if (error.errorCode === "unauthenticated") {
        requireLogin("/interview");
        return;
      }
      if (error.errorCode !== "turn_in_progress") {
        showChatError(errorMessage(error));
      }
    } finally {
      flushingDraft = false;
      renderMessages();
      updateComposerState();
    }
  }

  function applyTranscript(data) {
    lastSeq = data.last_seq;
    runStatus = data.status;
    const previousRuntimeStatus = runtimeStatus;
    runtimeStatus = data.runtime_status || "";
    reviewItems = data.review && Array.isArray(data.review.items) ? data.review.items : null;
    // A finish that was accepted has been answered once the transcript moved
    // on; the final review leaves the run active, so the button must come
    // back then (a second finish closes the review).
    if (finishRequested && data.turns.length > 0 && !data.busy) finishRequested = false;
    if (previousRuntimeStatus === "paused_for_support" && runtimeStatus !== "paused_for_support") {
      resumeButton.disabled = false;
    }
    transcriptTurns.push(...data.turns);
    // Checked against the *full* accumulated transcript, not just this
    // poll's own delta: a draft's `seq` is only known once its POST
    // response arrives, which can (rarely -- e.g. a reload right after a
    // send whose response never reached this tab) land after the matching
    // transcript turn was already delivered by an earlier poll.
    // The POST's `seq` is the server's per-request counter, not a transcript
    // sequence number, so the echo is detected by content: a user turn with
    // the draft's exact text that appeared after the send.
    if (draft && isDraftEchoed(draft, transcriptTurns)) {
      clearDraft(runId);
      draft = null;
      showChatError("");
    }
    setBusy(Boolean(data.busy));
    renderMessages();
    updateComposerState();
    if (runStatus === "completed" || runStatus === "abandoned") {
      onRunEnded();
    }
    flushDraftIfNeeded(data.busy);
  }

  async function fetchTrace() {
    if (thinkingDisabled) return;
    try {
      const { data } = await api.get(
        `/api/runs/${runId}/trace?after_seq=${thinkingStore.afterSeq}&after_record=${thinkingStore.afterRecord}`,
      );
      applyTraceResponse(thinkingStore, data);
      renderMessages();
    } catch (error) {
      if (error.errorCode === "thinking_panel_disabled") {
        thinkingDisabled = true;
        renderMessages();
        return;
      }
      if (error.errorCode === "unauthenticated") requireLogin("/interview");
      // Any other trace failure is a nice-to-have gone missing for one
      // cycle, never a reason to interrupt the chat itself.
    }
  }

  const poller = createPollLoop({
    task: () => api.get(`/api/runs/${runId}/transcript?after=${lastSeq}&wait=${POLL_WAIT_SECONDS}`),
    onResult: ({ data }) => {
      offlineBanner.hidden = true;
      applyTranscript(data);
      fetchTrace();
      return data.status !== "completed" && data.status !== "abandoned";
    },
    onError: (error) => {
      if (error.errorCode === "unauthenticated") {
        requireLogin("/interview");
        return;
      }
      offlineBanner.hidden = false;
    },
    successDelayMs: 200,
    minErrorDelayMs: 1000,
    maxErrorDelayMs: 8000,
  });

  function isDraftEchoed(pendingDraft, turns) {
    const wanted = pendingDraft.text.trim();
    const afterSeq = typeof pendingDraft.afterSeq === "number" ? pendingDraft.afterSeq : -1;
    const laterUserTurns = turns.filter((turn) => turn.speaker === "user" && turn.seq > afterSeq);
    if (laterUserTurns.some((turn) => String(turn.text).trim() === wanted)) return true;
    // The server redacts PII (phone numbers, emails ...) before storing a turn,
    // so the echo's text can legitimately differ from what was typed. The
    // composer allows only one pending draft at a time and command turns are
    // not projected, so once the POST was accepted (seq set) any later user
    // turn is that draft's echo.
    return pendingDraft.seq !== null && pendingDraft.seq !== undefined && laterUserTurns.length > 0;
  }

  function submitDraft(choiceText) {
    if (draft || runStatus !== "active") return;
    const text = typeof choiceText === "string" ? choiceText : textarea.value.trim();
    if (!text) return;
    // A clicked option is sent as "choice"; the server downgrades it to free
    // unless the text matches an option the latest assistant message offered.
    draft = { clientTurnId: cryptoRandomId(), text, seq: null, afterSeq: lastSeq };
    if (typeof choiceText === "string") draft.answerKind = "choice";
    saveDraft(runId, draft);
    if (typeof choiceText !== "string") textarea.value = "";
    showChatError("");
    renderMessages();
    updateComposerState();
    textarea.focus();
    flushDraftIfNeeded(false);
  }

  composer.addEventListener("submit", (event) => {
    event.preventDefault();
    submitDraft();
  });

  // An IME Enter that commits composed text must not send the message; Safari
  // fires compositionend before that keydown (isComposing false, keyCode 229).
  let justComposed = false;
  textarea.addEventListener("compositionstart", () => {
    justComposed = false;
  });
  textarea.addEventListener("compositionend", () => {
    justComposed = true;
    setTimeout(() => {
      justComposed = false;
    }, 0);
  });

  textarea.addEventListener("keydown", (event) => {
    if (event.isComposing || event.keyCode === 229 || justComposed) return;
    if (event.key === "Enter" && !event.shiftKey && !isTouchDevice()) {
      event.preventDefault();
      submitDraft();
    }
  });

  finishButton.addEventListener("click", async () => {
    if (runStatus !== "active" || finishRequested) return;
    finishRequested = true;
    updateComposerState();
    try {
      await api.post(`/api/runs/${runId}/finish`);
      // Success: stay disabled; applyTranscript re-enables it once the
      // finish turn has been answered.
    } catch (error) {
      finishRequested = false;
      if (error.errorCode === "unauthenticated") {
        requireLogin("/interview");
        return;
      }
      if (error.errorCode !== "run_not_active") {
        showChatError(errorMessage(error));
      }
    } finally {
      updateComposerState();
    }
  });

  resumeButton.addEventListener("click", async () => {
    resumeButton.disabled = true;
    try {
      await api.post(`/api/runs/${runId}/turns`, { text: ":continue", client_turn_id: cryptoRandomId() });
      showChatError("");
    } catch (error) {
      resumeButton.disabled = false;
      if (error.errorCode === "unauthenticated") {
        requireLogin("/interview");
        return;
      }
      if (error.errorCode !== "turn_in_progress") {
        showChatError(errorMessage(error));
      }
    }
  });

  renderMessages();
  updateComposerState();
  loadRunDetail();

  return () => {
    poller.stop();
    unbindViewport();
  };
}
