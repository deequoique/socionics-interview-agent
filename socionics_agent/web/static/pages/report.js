// Report page for "/report/<run_id>": a loading view with the coarse stage
// while the report is generated, then the report card in place. Polls the
// existing GET /api/runs/{id}/report (202 pending with `stage`, 200 ready,
// 409 report_failed, 404 not found).

import { api, createPollLoop, errorMessage } from "../api.js";
import { STRINGS } from "../strings.js";
import { renderReportCard } from "../components/report.js";

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function navLink(href, label) {
  const link = el("a", "button", label);
  link.href = href;
  link.dataset.nav = "true";
  return link;
}

/** Pure: row state ("done" | "current" | "todo") for each stage given the reported one. */
export function stageRows(currentKey) {
  const stages = STRINGS.reportPage.stages;
  const currentIndex = currentKey === "done" ? stages.length : stages.findIndex((s) => s.key === currentKey);
  return stages.map((stage, index) => ({
    key: stage.key,
    label: stage.label,
    state: index < currentIndex ? "done" : index === currentIndex ? "current" : "todo",
  }));
}

/** @returns {() => void} teardown */
export function renderReportPage(container, { requireLogin, runId }) {
  const root = el("section", "report-page");
  root.setAttribute("aria-labelledby", "report-heading");
  const heading = el("h1", null, STRINGS.reportPage.loadingTitle);
  heading.id = "report-heading";
  const body = el("div", "report-page__body");
  const footer = el("nav", "report-page__footer");
  footer.append(navLink("/interview", STRINGS.reportPage.again), navLink("/history", STRINGS.reportPage.history));
  root.append(heading, body, footer);
  container.appendChild(root);

  function showLoading(stage) {
    heading.textContent = STRINGS.reportPage.loadingTitle;
    heading.className = "";
    body.innerHTML = "";
    const list = el("ol", "report-stages");
    for (const row of stageRows(stage)) {
      const item = el("li", `report-stages__item report-stages__item--${row.state}`, row.label);
      if (row.state === "current") item.setAttribute("aria-current", "step");
      if (row.state === "done") item.appendChild(el("span", "report-stages__mark", ` ${STRINGS.reportPage.stageDone}`));
      list.appendChild(item);
    }
    body.append(list, el("p", "spinner-text", STRINGS.reportPage.eta));
  }

  function showMessage(title, text) {
    heading.textContent = title;
    heading.className = "";
    body.innerHTML = "";
    const p = el("p", "form-error", text);
    p.setAttribute("role", "alert");
    body.appendChild(p);
  }

  showLoading(null);

  let poller = null;
  poller = createPollLoop({
    task: () => api.get(`/api/runs/${runId}/report`),
    onResult: ({ status, data }) => {
      if (status === 200) {
        heading.textContent = STRINGS.reportPage.readyTitle;
        heading.className = "sr-only";
        body.innerHTML = "";
        body.appendChild(renderReportCard(data));
        return false;
      }
      showLoading(data && data.stage);
      return true;
    },
    onError: (error) => {
      if (error.errorCode === "unauthenticated") {
        if (poller) poller.stop();
        requireLogin(`/report/${runId}`);
        return;
      }
      if (error.errorCode === "run_not_found" || error.errorCode === "report_not_found") {
        if (poller) poller.stop();
        showMessage(STRINGS.reportPage.notFoundTitle, STRINGS.reportPage.notFound);
        return;
      }
      if (error.errorCode === "report_failed") {
        if (poller) poller.stop();
        showMessage(STRINGS.reportPage.failedTitle, `${errorMessage(error)} ${STRINGS.reportPage.failedHint}`);
        return;
      }
      // Anything else is a transient failure: the loop backs off and retries.
    },
    successDelayMs: 3000,
    minErrorDelayMs: 3000,
    maxErrorDelayMs: 8000,
  });

  return () => poller.stop();
}
