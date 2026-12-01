// Report card renderer (`GET /api/runs/{id}/report`'s 200 body -- see
// socionics_agent/report/builder.py's `ReportCard.to_dict`). Pure DOM
// building, no fetching: history.js owns the polling/status branching.

import { STRINGS } from "../strings.js";

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function verdictLabel(verdict) {
  return STRINGS.report.verdictLabels[verdict.kind] || "";
}

// Reconstructs "N 次独立判定中出现 K 次" from the raw per-sample provenance
// rather than rounding `share * total` -- exact, and mirrors the same
// numerator/denominator `report/sampling.py:decide` itself used.
function validSamples(report) {
  const samples = (report.provenance && report.provenance.samples) || [];
  return samples.filter((sample) => sample.valid);
}

function firstPlaceCount(report, typeCode) {
  return validSamples(report).filter((sample) => sample.top3 && sample.top3[0] && sample.top3[0][0] === typeCode).length;
}

function isPanelCard(report) {
  return Boolean(report.panel) && report.panel.path === "panel";
}

function vendorName(panel, label) {
  const info = panel.labels && panel.labels[label];
  if (!info) return label;
  return STRINGS.report.panelVendorNames[info.vendor] || info.vendor;
}

/**
 * Replace reason ids (A-r0-1, [B-r1-2]) in scribe/panel prose with the
 * panelist's vendor name; unknown labels get a neutral phrase.
 */
export function humanizeReasonRefs(text, panel) {
  if (!text) return text;
  return String(text).replace(/\[?\b([A-Z])-r\d+-\d+\b\]?/g, (_m, label) => {
    const info = panel && panel.labels && panel.labels[label];
    if (!info) return STRINGS.report.panelUnknownReason;
    const name = STRINGS.report.panelVendorNames[info.vendor] || info.vendor;
    return STRINGS.report.panelVendorReason(name);
  });
}

function typeLabel(candidate) {
  const name = candidate.display ? candidate.display.name_zh : null;
  return name ? STRINGS.report.typeWithName(candidate.type_code, name) : candidate.type_code;
}

// A type code with its Chinese display name when the card already carries
// one (candidates only list the top 3; anything else shows the bare code).
function typeWithName(report, typeCode) {
  const match = (report.candidates || []).find((candidate) => candidate.type_code === typeCode);
  return match ? typeLabel(match) : typeCode;
}

/**
 * Candidate bars: only types with something behind them. Panel path: mean
 * probability; single-model path: first-place count out of valid samples
 * (never a row of "100% / 0% / 0%"). Pure, so a test can pin it.
 * @returns {{label: string, fraction: number, valueText: string}[]}
 */
export function candidateRows(report) {
  const candidates = report.candidates || [];
  if (isPanelCard(report)) {
    return candidates
      .filter((candidate) => candidate.share > 0)
      .map((candidate) => ({
        label: typeLabel(candidate),
        fraction: candidate.share,
        valueText: `${(candidate.share * 100).toFixed(0)}%`,
      }));
  }
  const total = validSamples(report).length;
  if (total === 0) return [];
  return candidates
    .map((candidate) => ({ candidate, count: firstPlaceCount(report, candidate.type_code) }))
    .filter((row) => row.count > 0)
    .map((row) => ({
      label: typeLabel(row.candidate),
      fraction: row.count / total,
      valueText: STRINGS.report.candidateCount(row.count, total),
    }));
}

/**
 * Discussion grid model: one row per panelist, one cell per round
 * (independent judgement, round 1, round 2). A cell is a position, an
 * abstention, or "ended" once the discussion stopped before that round. A
 * changed position carries the change's `because`. Pure.
 */
export function panelGridRows(report, columnCount = 3) {
  const panel = report.panel;
  const rounds = panel.rounds || [];
  const rows = [];
  for (const label of Object.keys(panel.labels || {}).sort()) {
    const cells = [];
    for (let index = 0; index < columnCount; index += 1) {
      const round = rounds[index];
      if (!round) {
        cells.push({ kind: "ended" });
        continue;
      }
      const position = round.positions[label];
      if (!position) {
        cells.push({ kind: "absent" });
        continue;
      }
      const change = (panel.changes || []).find((item) => item.label === label && item.round === round.round);
      cells.push({
        kind: "position",
        top1: position.top1,
        probability: position.probability,
        change: change || null,
      });
    }
    rows.push({ label, who: vendorName(panel, label), cells });
  }
  return rows;
}

// Short label for a change: only the vendor name of the cited panelist (never
// the raw reason id), or "原话" with the quote itself kept for the tooltip.
function becauseLabel(panel, change) {
  const because = change.because || {};
  if (because.reason_ref) {
    return {
      text: STRINGS.report.gridBecauseReason(vendorName(panel, because.reason_ref.split("-")[0])),
      detail: "",
    };
  }
  if (because.quote) return { text: STRINGS.report.gridBecauseQuote, detail: because.quote };
  return { text: "", detail: "" };
}

const QUOTE_TRAILING_RE = /[\s。，！？.,!?；;、…]+$/u;

function normalizeQuote(text) {
  return String(text).trim().replace(QUOTE_TRAILING_RE, "");
}

/**
 * Display-level mirror of the backend's containment de-dup, for report cards
 * stored before it existed: within one reason, a quote fully contained in
 * another is dropped (compared after trimming whitespace and trailing
 * punctuation). The longer quote survives; it takes the position of the
 * earliest quote it absorbed, and the remaining order is kept. Pure.
 * @param {{text: string}[]} quotes
 */
export function dedupeQuotes(quotes) {
  const norms = quotes.map((quote) => normalizeQuote(quote.text));
  const absorbed = norms.map((norm, index) =>
    norms.some((other, otherIndex) => {
      if (otherIndex === index || !other.includes(norm)) return false;
      // Equal text: the earlier one survives. Strictly longer always wins.
      return other.length > norm.length || otherIndex < index;
    }),
  );
  const position = quotes.map((_, index) => index);
  quotes.forEach((_, index) => {
    if (!absorbed[index]) return;
    norms.forEach((other, survivor) => {
      if (absorbed[survivor] || !other.includes(norms[index])) return;
      position[survivor] = Math.min(position[survivor], index);
    });
  });
  return quotes
    .map((quote, index) => ({ quote, index }))
    .filter((entry) => !absorbed[entry.index])
    .sort((a, b) => position[a.index] - position[b.index] || a.index - b.index)
    .map((entry) => entry.quote);
}

function section(titleText) {
  const node = el("section", "report-card__section");
  if (titleText) node.appendChild(el("h3", "eyebrow", titleText));
  return node;
}

function renderHead(report) {
  const verdict = report.verdict;
  const head = el("header", "report-card__head");
  const type = el("div", "report-card__type");
  if (verdict.type_code) {
    type.appendChild(el("span", "report-card__code", verdict.type_code));
    const name = verdict.display ? verdict.display.name_zh : null;
    if (name) type.appendChild(el("span", "report-card__name", name));
  } else {
    type.appendChild(el("span", "report-card__name", verdictLabel(verdict)));
  }
  head.appendChild(type);

  const agree = el("div", "report-card__agree");
  if (verdict.type_code) {
    agree.appendChild(el("p", "report-card__verdict", STRINGS.report.verdictShort[verdict.kind] || ""));
  }
  if (isPanelCard(report)) {
    if (verdict.type_code && report.panel.agreement) {
      const seated = Object.keys(report.panel.labels || {}).length;
      agree.appendChild(el("p", "report-card__share", STRINGS.report.panelShareSentence(seated, report.panel.agreement)));
    }
  } else if (verdict.type_code) {
    const total = validSamples(report).length;
    if (total > 0) {
      agree.appendChild(
        el("p", "report-card__share", STRINGS.report.singleShareSentence(total, firstPlaceCount(report, verdict.type_code))),
      );
    }
  }
  head.appendChild(agree);

  if (verdict.display && verdict.display.one_line_zh) {
    head.appendChild(el("p", "report-card__display", verdict.display.one_line_zh));
  }
  return head;
}

function renderGridCell(panel, cell, hasPrevious) {
  const wrap = el("div", "panel-grid__cell");
  if (cell.kind === "absent") {
    wrap.appendChild(el("span", "panel-grid__pos panel-grid__pos--absent", STRINGS.report.gridAbsent));
    return wrap;
  }
  const line = el("div", "panel-grid__line");
  if (hasPrevious) {
    // Connector from the previous round's cell; an arrow when the position changed.
    line.appendChild(el("span", cell.change ? "panel-grid__arrow" : "panel-grid__link"));
  }
  const pos = el(cell.change ? "button" : "span", "panel-grid__pos");
  pos.appendChild(el("b", null, cell.top1));
  pos.appendChild(el("span", null, `${(cell.probability * 100).toFixed(0)}%`));
  line.appendChild(pos);
  wrap.appendChild(line);
  if (cell.change) {
    const because = becauseLabel(panel, cell.change);
    pos.type = "button";
    pos.classList.add("panel-grid__pos--changed");
    pos.title = because.detail || because.text;
    pos.setAttribute("aria-label", STRINGS.report.gridAriaLabel(cell.change.from, cell.top1, because.text));
    const label = el("span", "panel-grid__because", because.text);
    if (because.detail) label.title = because.detail;
    wrap.appendChild(label);
  }
  return wrap;
}

// One panelist as a compact chain for phones: "LSE 55% → LSE 50%", with the
// change label underneath.
function renderChainRow(panel, row) {
  const item = el("li", "panel-chain__row");
  item.appendChild(el("span", "panel-chain__who", row.who));
  const parts = row.cells
    .filter((cell) => cell.kind !== "ended")
    .map((cell) => (cell.kind === "absent" ? STRINGS.report.gridAbsent : `${cell.top1} ${(cell.probability * 100).toFixed(0)}%`));
  item.appendChild(el("span", "panel-chain__steps", parts.join(" → ")));
  for (const cell of row.cells) {
    if (cell.kind !== "position" || !cell.change) continue;
    const because = becauseLabel(panel, cell.change);
    const note = el("span", "panel-chain__because", because.text);
    if (because.detail) note.title = because.detail;
    item.appendChild(note);
  }
  return item;
}

function renderPanelGrid(report) {
  const panel = report.panel;
  const block = section(STRINGS.report.panelTitle);
  const scroller = el("div", "panel-grid");
  const grid = el("div", "panel-grid__table");
  const columns = 3;
  grid.style.gridTemplateColumns = `110px repeat(${columns}, minmax(150px, 1fr))`;
  const place = (node, row, column, span = 1) => {
    node.style.gridRow = String(row);
    node.style.gridColumn = span === 1 ? String(column) : `${column} / span ${span}`;
    grid.appendChild(node);
  };
  place(el("span", "panel-grid__col", STRINGS.report.gridWho), 1, 1);
  for (let round = 0; round < columns; round += 1) {
    place(el("span", "panel-grid__col", STRINGS.report.panelRoundLabel(round)), 1, round + 2);
  }
  const rows = panelGridRows(report, columns);
  // Every row shares the same stop point, so the early-stop note is one cell
  // spanning all panelist rows of the remaining round columns.
  const endedStart = rows.length ? rows[0].cells.findIndex((cell) => cell.kind === "ended") : -1;
  rows.forEach((row, rowIndex) => {
    place(el("span", "panel-grid__who", row.who), rowIndex + 2, 1);
    row.cells.forEach((cell, index) => {
      if (cell.kind === "ended") return;
      const previous = index > 0 && row.cells[index - 1].kind === "position";
      place(renderGridCell(panel, cell, previous), rowIndex + 2, index + 2);
    });
  });
  if (endedStart !== -1) {
    const ended = el("div", "panel-grid__ended", STRINGS.report.gridEnded);
    ended.style.gridRow = `2 / span ${rows.length}`;
    ended.style.gridColumn = `${endedStart + 2} / -1`;
    grid.appendChild(ended);
  }
  scroller.appendChild(grid);
  block.appendChild(scroller);

  const chain = el("ul", "panel-chain");
  for (const row of rows) chain.appendChild(renderChainRow(panel, row));
  block.appendChild(chain);

  if (panel.minority) {
    const minority = el("div", "report-card__minority");
    minority.appendChild(el("h4", null, STRINGS.report.panelMinorityTitle));
    const who = panel.minority.labels.map((label) => vendorName(panel, label)).join(STRINGS.report.listSeparator);
    minority.appendChild(el("p", null, STRINGS.report.panelMinoritySentence(who, typeWithName(report, panel.minority.type))));
    const list = el("ul", "report-card__quotes");
    for (const reason of panel.minority.reasons || []) {
      list.appendChild(el("li", null, reason.claim_zh));
      for (const quote of reason.quotes) list.appendChild(el("li", "report-card__quote", quote));
    }
    minority.appendChild(list);
    block.appendChild(minority);
  }
  return block;
}

function renderEvidence(report) {
  const block = section(STRINGS.report.reasonsTitle);
  const list = el("ol", "report-card__reasons");
  for (const reason of report.reasons) {
    const item = el("li");
    item.appendChild(el("p", "report-card__claim", reason.claim_zh));
    const quotes = el("ul", "report-card__quotes");
    for (const quote of dedupeQuotes(reason.quotes)) {
      // segment_ref is a document-internal id; it stays in the JSON for tooling but is not shown.
      quotes.appendChild(el("li", "report-card__quote", quote.text));
    }
    item.appendChild(quotes);
    list.appendChild(item);
  }
  block.appendChild(list);
  return block;
}

function renderCandidates(rows) {
  const block = section(STRINGS.report.candidatesTitle);
  const list = el("ul", "report-card__candidates");
  for (const row of rows) {
    const item = el("li", "bar");
    item.appendChild(el("span", null, row.label));
    const track = el("span", "bar__track");
    const fill = el("span", "bar__fill");
    fill.style.display = "block";
    fill.style.width = `${Math.max(Math.min(row.fraction, 1), 0) * 100}%`;
    track.appendChild(fill);
    item.appendChild(track);
    item.appendChild(el("span", "bar__value", row.valueText));
    list.appendChild(item);
  }
  block.appendChild(list);
  return block;
}

// Human titles only; the raw passage id stays in a tooltip.
function passageNode(passages) {
  const node = el("small", "report-card__passages");
  (passages || []).forEach((passage, index) => {
    if (index > 0) node.append(STRINGS.report.clauseSeparator);
    const span = el("span", null, passage.title);
    span.title = passage.id;
    node.appendChild(span);
  });
  return node;
}

// Shown only when the scribe finished ("ok"); skipped/failed leave no trace on the card.
function renderScribeBlocks(card, scribe, panel) {
  if (scribe.theory_basis && scribe.theory_basis.length) {
    card.appendChild(el("h3", "eyebrow", STRINGS.report.scribeTheoryTitle));
    const list = el("ul", "report-card__theory");
    for (const item of scribe.theory_basis) {
      const li = el("li");
      li.appendChild(el("p", "report-card__claim", humanizeReasonRefs(item.claim_zh, panel)));
      li.appendChild(passageNode(item.passages));
      list.appendChild(li);
    }
    card.appendChild(list);
  }
  if (scribe.discussion_summary_zh) {
    card.appendChild(el("h3", "eyebrow", STRINGS.report.scribeSummaryTitle));
    card.appendChild(el("p", "report-card__summary", humanizeReasonRefs(scribe.discussion_summary_zh, panel)));
  }
  if (scribe.checked_claims && scribe.checked_claims.length) {
    card.appendChild(el("h4", null, STRINGS.report.scribeCheckedTitle));
    const list = el("ul", "report-card__checked");
    for (const item of scribe.checked_claims) {
      const li = el("li");
      const status = STRINGS.report.scribeCheckStatus[item.status] || item.status;
      li.appendChild(el("p", null, STRINGS.report.checkedClaim(status, humanizeReasonRefs(item.note_zh, panel))));
      li.appendChild(passageNode(item.passages));
      list.appendChild(li);
    }
    card.appendChild(list);
  }
}

export function renderReportCard(report) {
  const card = el("div", "report-card");
  card.appendChild(renderHead(report));

  if (isPanelCard(report)) card.appendChild(renderPanelGrid(report));
  if (report.panel && report.panel.path === "single_model_vote" && report.panel.fallback_reason) {
    const note = section(null);
    note.appendChild(el("p", "report-card__panel-note", STRINGS.report.panelFallbackNote));
    card.appendChild(note);
  }

  if (report.reasons && report.reasons.length) card.appendChild(renderEvidence(report));

  if (report.scribe && report.scribe.status === "ok") {
    const scribeBlock = section(null);
    renderScribeBlocks(scribeBlock, report.scribe, report.panel);
    card.appendChild(scribeBlock);
  }

  const rows = candidateRows(report);
  if (rows.length) card.appendChild(renderCandidates(rows));

  if (report.caveats_zh && report.caveats_zh.length) {
    const foot = section(null);
    const list = el("ul", "report-card__caveats");
    for (const caveat of report.caveats_zh) {
      list.appendChild(el("li", null, caveat));
    }
    foot.appendChild(list);
    card.appendChild(foot);
  }

  return card;
}
