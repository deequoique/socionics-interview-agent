// History page: run list newest-first, "继续" for an unfinished run, and a
// link to the report page (/report/<run_id>) for a completed one.

import { api, errorMessage } from "../api.js";
import { STRINGS } from "../strings.js";

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function formatDate(value) {
  if (!value) return "";
  // Server timestamps are "YYYY-MM-DD HH:MM:SS" UTC with no offset marker
  // (security.py:_format_ts) -- without a "Z", `Date` would parse them as
  // local time, silently shifting the displayed time by the browser's own
  // offset.
  const isoLike = value.includes("T") ? value : `${value.replace(" ", "T")}Z`;
  const date = new Date(isoLike);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString(STRINGS.history.dateLocale, {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

/** @returns {() => void} teardown */
export function renderHistoryPage(container, { requireLogin }) {
  const root = el("section", "history-page");
  root.setAttribute("aria-labelledby", "history-heading");
  root.appendChild(el("h1", null, STRINGS.history.title)).id = "history-heading";
  const list = document.createElement("ul");
  list.className = "history-list";
  root.appendChild(list);
  container.appendChild(root);

  function reportBadgeText(report) {
    if (!report) return STRINGS.history.reportMissing;
    if (report.status === "ready") return report.type_code || STRINGS.history.viewReport;
    if (report.status === "failed") return STRINGS.history.reportFailed;
    return STRINGS.history.reportPending;
  }

  function renderItem(run) {
    const item = document.createElement("li");
    item.className = "history-item";
    const summary = el("div", "history-item__summary");
    summary.appendChild(el("span", "history-item__date", formatDate(run.created_at)));
    summary.appendChild(
      el("span", `history-item__status history-item__status--${run.status}`, STRINGS.history.statusLabels[run.status] || run.status),
    );
    summary.appendChild(el("span", "history-item__turns", STRINGS.history.turnCount(run.turn_count)));
    if (run.has_import) {
      summary.appendChild(el("span", "badge", STRINGS.history.hasImport));
    }
    item.appendChild(summary);

    if (run.status === "active") {
      const link = document.createElement("a");
      link.href = "/interview";
      link.dataset.nav = "true";
      link.className = "button";
      link.textContent = STRINGS.history.continueLabel;
      item.appendChild(link);
      return item;
    }

    if (run.status === "completed") {
      summary.appendChild(el("span", "history-item__report-state", reportBadgeText(run.report)));
      const link = document.createElement("a");
      link.href = `/report/${run.run_id}`;
      link.dataset.nav = "true";
      link.className = "button";
      link.textContent = STRINGS.history.viewReport;
      item.appendChild(link);
    }

    return item;
  }

  function renderList(runs) {
    list.innerHTML = "";
    if (runs.length === 0) {
      list.appendChild(el("li", "history-empty", STRINGS.history.empty));
      return;
    }
    for (const run of runs) {
      list.appendChild(renderItem(run));
    }
  }

  async function load() {
    try {
      const { data } = await api.get("/api/runs");
      renderList(data.runs);
    } catch (error) {
      if (error.errorCode === "unauthenticated") {
        requireLogin("/history");
        return;
      }
      list.innerHTML = "";
      list.appendChild(el("li", "form-error", errorMessage(error)));
    }
  }

  load();

  return () => {};
}
