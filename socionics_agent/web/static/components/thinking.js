// Thinking panel: state store fed by GET /api/runs/{id}/trace, and the DOM
// renderers for the agent notebook (design.md §4 and the 11-30 redesign). The server already computes each turn's summary and internals
// (spec/backend/web-service.md "Turn trace"); this module only merges pages
// of the API response together and renders them -- "the frontend stays
// dumb" (trace_api.py's own docstring).
//
// Two distinct numbering spaces meet here, and must not be confused:
//   - "trace seq" (a trace turn's own `seq`, and every `timings`/`records`
//     entry's `turn_seq`): the web-level turn counter (0 = the coordinator's
//     initial build/opening, 1/2/3 = each POST .../turns or /finish call).
//   - "transcript seq": `InterviewState.sequence`, the number on every
//     transcript message (GET /transcript's `turns[].seq`).
// `matchTraceToAssistantSeq` is the only place that bridges them, using each
// trace turn's own `sequence_before`/`sequence_after` range.

import { STRINGS } from "../strings.js";

export function createThinkingStore() {
  return {
    turnsBySeq: new Map(),
    afterSeq: 0,
    afterRecord: 0,
    visibility: "full",
  };
}

function sameTimingRecord(a, b) {
  return a.stage === b.stage && a.reason === b.reason && a.at === b.at && a.turn_seq === b.turn_seq;
}

/** Mutates `store` with one GET /trace response (design.md §4). */
export function applyTraceResponse(store, response) {
  store.visibility = response.visibility;
  for (const turn of response.turns || []) {
    store.turnsBySeq.set(turn.seq, { ...turn, timings: (turn.timings || []).slice() });
    if (turn.seq > store.afterSeq) store.afterSeq = turn.seq;
  }
  // A judge/observation call submitted by an earlier turn but only drained
  // by a later one is never written back into its own turn's file, but it
  // always carries its true `turn_seq` here -- attach it to that turn's
  // already-known entry so a late arrival still shows up (server-side
  // `summary` already accounts for it; this keeps the client's own timings
  // table consistent with that summary).
  for (const record of response.records || []) {
    const turnSeq = record.turn_seq;
    if (turnSeq === null || turnSeq === undefined) continue;
    const existing = store.turnsBySeq.get(turnSeq);
    if (!existing) continue;
    if (existing.timings.some((item) => sameTimingRecord(item, record))) continue;
    existing.timings.push(record);
  }
  if (typeof response.records_total === "number") {
    store.afterRecord = response.records_total;
  }
}

/**
 * Maps each assistant transcript `seq` to the trace turn that produced it:
 * primarily by range (`sequence_before < seq <= sequence_after`), falling
 * back to assigning unmatched trace turns to unmatched assistant messages in
 * ascending order (design.md §4's "falling back to order") when a stored
 * trace file predates these two fields.
 */
export function matchTraceToAssistantSeq(store, transcriptTurns) {
  const traceTurns = [...store.turnsBySeq.values()].sort((a, b) => a.seq - b.seq);
  const assistantSeqs = transcriptTurns
    .filter((turn) => turn.speaker === "assistant")
    .map((turn) => turn.seq)
    .sort((a, b) => a - b);

  const map = new Map();
  const claimed = new Set();
  for (const seq of assistantSeqs) {
    const hit = traceTurns.find(
      (turn) =>
        !claimed.has(turn.seq) &&
        typeof turn.sequence_before === "number" &&
        typeof turn.sequence_after === "number" &&
        turn.sequence_before < seq &&
        seq <= turn.sequence_after,
    );
    if (hit) {
      map.set(seq, hit);
      claimed.add(hit.seq);
    }
  }

  const unmatched = assistantSeqs.filter((seq) => !map.has(seq));
  const leftover = traceTurns.filter((turn) => !claimed.has(turn.seq));
  unmatched.forEach((seq, index) => {
    const fallback = leftover[index];
    if (fallback) map.set(seq, fallback);
  });
  return map;
}

function formatScore(value) {
  return typeof value === "number" ? value.toFixed(2) : String(value ?? "");
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function renderSummaryLine(summary) {
  if (!summary) return el("p", "thinking-summary", STRINGS.interview.thinkingNoData);
  const parts = [
    STRINGS.interview.thinkingSummaryTotal(Math.round(summary.total_ms || 0)),
    STRINGS.interview.thinkingSummaryProviderCalls(summary.provider_calls || 0),
  ];
  if (summary.slowest_stage) {
    parts.push(
      STRINGS.interview.thinkingSummarySlowest(
        summary.slowest_stage.stage,
        Math.round(summary.slowest_stage.elapsed_ms),
      ),
    );
  }
  return el("p", "thinking-summary", parts.join(" · "));
}

// Technical-details wording (hard-coded Chinese before the English locale).
const RAW = STRINGS.interview.notebook.raw;

function renderTimingsTable(timings) {
  const table = el("table", "thinking-timings");
  const headRow = el("tr");
  for (const label of STRINGS.interview.thinkingTimingsHeaders) {
    headRow.appendChild(el("th", null, label));
  }
  const head = el("thead");
  head.appendChild(headRow);
  table.appendChild(head);

  const body = el("tbody");
  for (const timing of timings || []) {
    const row = el("tr");
    row.appendChild(el("td", null, timing.stage));
    row.appendChild(el("td", null, timing.reason));
    row.appendChild(el("td", null, `${Math.round(timing.elapsed_ms)} ms`));
    row.appendChild(el("td", null, timing.background ? RAW.backgroundThread(timing.thread_role) : timing.thread_role));
    body.appendChild(row);
  }
  table.appendChild(body);
  return table;
}

function appendListBlock(container, title, items, formatItem) {
  if (!items || items.length === 0) return;
  container.appendChild(el("h4", null, title));
  const list = el("ul");
  for (const item of items) {
    list.appendChild(el("li", null, formatItem(item)));
  }
  container.appendChild(list);
}

function appendGateBlock(container, gate) {
  if (!gate) return;
  container.appendChild(el("h4", null, STRINGS.interview.internals.gate));
  const missing = gate.missing && gate.missing.length ? gate.missing.join(", ") : RAW.none;
  const targets = gate.next_probe_targets && gate.next_probe_targets.length ? gate.next_probe_targets.join(", ") : RAW.none;
  container.appendChild(
    el("p", null, RAW.gateLine(gate.open, missing, targets)),
  );
}

function appendPlannerBlock(container, decision) {
  if (!decision) return;
  container.appendChild(el("h4", null, STRINGS.interview.internals.planner));
  const text =
    decision === "generic"
      ? RAW.plannerGeneric
      : `${decision.element} / ${decision.prompt_style}${decision.contrast_key ? ` / ${decision.contrast_key}` : ""}`;
  container.appendChild(el("p", null, text));
}

function appendJudgementsBlock(container, judgements) {
  if (!judgements || judgements.length === 0) return;
  container.appendChild(el("h4", null, STRINGS.interview.internals.judgements));
  const list = el("ul");
  for (const item of judgements) {
    const top3 = (item.top3 || []).map(([code, score]) => `${code}(${formatScore(score)})`).join(", ");
    const undecided =
      item.undecided_between && item.undecided_between.length ? item.undecided_between.join("/") : "";
    const li = el("li", null, RAW.judgementLine(top3, formatScore(item.confidence), item.cited_count, undecided));
    if (item.pairwise && item.pairwise.length) {
      const sub = el("ul");
      for (const note of item.pairwise) {
        sub.appendChild(
          el(
            "li",
            null,
            RAW.pairwiseLine(note.a, note.b, note.distinguishing_element, note.contrast?.pos_a, note.contrast?.pos_b),
          ),
        );
      }
      li.appendChild(sub);
    }
    list.appendChild(li);
  }
  container.appendChild(list);
}

function appendLeaningBlock(container, analyst) {
  if (!analyst || !analyst.leaning || analyst.leaning.length === 0) return;
  container.appendChild(el("h4", null, STRINGS.interview.internals.leaning));
  const text = analyst.leaning.map((item) => `${item.type}(${formatScore(item.confidence)})`).join(", ");
  container.appendChild(el("p", null, text));
}

function appendShadowPosteriorBlock(container, posterior) {
  if (!posterior) return;
  container.appendChild(el("h4", null, STRINGS.interview.internals.shadowPosterior));
  const top3 = (posterior.top3 || []).map((entry) => `${entry.type}(${formatScore(entry.probability)})`).join(", ");
  container.appendChild(
    el("p", null, RAW.shadowLine(top3, formatScore(posterior.entropy), formatScore(posterior.margin))),
  );
}

function appendGuardrailBlock(container, guardrail) {
  if (!guardrail || (guardrail.action === "pass" && !guardrail.judge)) return;
  container.appendChild(el("h4", null, STRINGS.interview.internals.guardrail));
  const bits = [RAW.guardrailAction(guardrail.action), RAW.guardrailCategory(guardrail.category)];
  if (guardrail.rule_ids && guardrail.rule_ids.length) bits.push(RAW.guardrailRules(guardrail.rule_ids.join(", ")));
  const kinds = Object.entries(guardrail.pii_counts || {}).map(([kind, count]) => `${kind}×${count}`);
  if (kinds.length) bits.push(RAW.guardrailRedacted(kinds.join(", ")));
  container.appendChild(el("p", null, bits.join(" · ")));
  const judge = guardrail.judge;
  if (judge) {
    const judgeBits = [
      RAW.judgeStatus(judge.status),
      RAW.judgeLabel(judge.label),
      RAW.judgeConfidence(judge.confidence),
      `${judge.elapsed_ms} ms`,
    ];
    if (judge.overrode_route) judgeBits.push(RAW.judgeOverrode);
    container.appendChild(el("p", null, judgeBits.join(" · ")));
  }
}

function appendRouteExamplesBlock(container, ids) {
  if (!ids || !ids.length) return;
  container.appendChild(el("h4", null, STRINGS.interview.internals.routeExamples));
  container.appendChild(el("p", null, ids.join(", ")));
}

function appendStatusBlock(container, internals) {
  container.appendChild(el("h4", null, STRINGS.interview.internals.status));
  const bits = [RAW.statusRuntime(internals.runtime_status)];
  if (internals.response_kind) bits.push(RAW.statusReplyKind(internals.response_kind));
  if (internals.expression_fallback) bits.push(RAW.statusFallback);
  if (internals.error_code) bits.push(RAW.statusError(internals.error_code));
  container.appendChild(el("p", null, bits.join(" · ")));
}

function renderInternals(internals) {
  const container = el("div", "thinking-internals");
  appendListBlock(
    container,
    STRINGS.interview.internals.acceptedFacts,
    internals.accepted_facts,
    (item) => RAW.acceptedFact(item.event_id, item.situation, item.actual_action, item.outcome),
  );
  appendListBlock(
    container,
    STRINGS.interview.internals.withdrawnFacts,
    internals.withdrawn_facts,
    (item) => RAW.withdrawnFact(item.event_id, item.reason),
  );
  appendListBlock(
    container,
    STRINGS.interview.internals.newObservations,
    internals.new_observations,
    (item) =>
      RAW.newObservation(
        item.element,
        item.attitude,
        item.dimension_marker,
        formatScore(item.confidence),
        item.source_kind,
        item.evidence_span,
      ),
  );
  appendGateBlock(container, internals.gate);
  appendPlannerBlock(container, internals.planner_decision);
  appendJudgementsBlock(container, internals.judgements);
  appendShadowPosteriorBlock(container, internals.shadow_posterior);
  appendLeaningBlock(container, internals.analyst);
  appendListBlock(
    container,
    STRINGS.interview.internals.substitutionHints,
    internals.substitution_hints,
    (item) => RAW.substitutionHint(item.element, (item.observed_elements || []).join(", "), item.probe_item_id),
  );
  appendGuardrailBlock(container, internals.guardrail);
  appendRouteExamplesBlock(container, internals.route_examples);
  appendStatusBlock(container, internals);
  return container;
}

/** The raw panel body (summary, timings table, internals); lives under 「技术细节」. */
export function renderThinkingBody(traceTurn) {
  const body = el("div", "thinking-body");
  if (!traceTurn) {
    body.appendChild(el("p", "thinking-empty", STRINGS.interview.thinkingNoData));
    return body;
  }
  body.appendChild(renderSummaryLine(traceTurn.summary));
  body.appendChild(renderTimingsTable(traceTurn.timings));
  if (traceTurn.internals) {
    body.appendChild(renderInternals(traceTurn.internals));
  }
  return body;
}

// ---------------------------------------------------------------------
// Agent notebook: the same trace data, grouped as perceive / reason / act /
// learn. Visibility is unchanged: `internals` is absent unless the server's
// thinking-panel mode is "full", and the sections degrade to "—" without it.
// ---------------------------------------------------------------------

const NB = STRINGS.interview.notebook;

function laneElement(key) {
  const lane = el("section", "lane");
  const name = el("h3", "lane__name");
  name.appendChild(el("b", null, NB.sections[key].zh));
  // The second (italic) label is empty in English, where one label is enough.
  if (NB.sections[key].en) name.appendChild(el("i", null, NB.sections[key].en));
  lane.appendChild(name);
  return lane;
}

function kvList(rows) {
  const list = el("dl", "kv");
  for (const [label, value] of rows) {
    list.appendChild(el("dt", null, label));
    const dd = el("dd");
    if (value instanceof Node) dd.appendChild(value);
    else if (Array.isArray(value)) value.forEach((part) => dd.append(part));
    else dd.textContent = value;
    list.appendChild(dd);
  }
  return list;
}

function chip(text) {
  return el("span", "chip", text);
}

/** Few-shot example ids look like `ex.<route kind>.NN`; returns the kind. */
export function exampleKindOf(exampleId) {
  const parts = String(exampleId).split(".");
  return parts.length >= 3 ? parts[1] : "";
}

/** "讲事 ×3 · 混合 ×2" from a list of example ids. */
export function tallyExampleKinds(ids) {
  const counts = new Map();
  for (const id of ids || []) {
    const kind = exampleKindOf(id);
    counts.set(kind, (counts.get(kind) || 0) + 1);
  }
  return [...counts.entries()]
    .map(([kind, count]) => `${NB.exampleKinds[kind] || kind} ×${count}`)
    .join(" · ");
}

/** Confirmed facts so far: accepted minus withdrawn over trace turns up to `seq`. */
export function cumulativeFactCount(store, seq) {
  let total = 0;
  for (const turn of store.turnsBySeq.values()) {
    if (turn.seq > seq || !turn.internals) continue;
    total += (turn.internals.accepted_facts || []).length;
    total -= (turn.internals.withdrawn_facts || []).length;
  }
  return Math.max(total, 0);
}

function perceiveLane(internals) {
  const lane = laneElement("perceive");
  if (!internals) {
    lane.appendChild(kvList([[NB.guardrailLabel, NB.none]]));
    return lane;
  }
  const guardrail = internals.guardrail;
  const rows = [];
  const guardNode = document.createDocumentFragment();
  if (guardrail) {
    const action = NB.guardrailActions[guardrail.action] || guardrail.action;
    const category = NB.guardrailCategories[guardrail.category] || guardrail.category;
    guardNode.appendChild(chip(guardrail.action === "pass" ? action : `${action} · ${category}`));
    if (guardrail.judge) {
      const judge = guardrail.judge;
      const text = NB.judgeLine(judge.label, judge.confidence) + (judge.overrode_route ? NB.judgeOverrode : "");
      guardNode.appendChild(el("span", "mono", text));
    }
  } else {
    guardNode.append(NB.none);
  }
  rows.push([NB.guardrailLabel, guardNode]);
  if (internals.route_kind) {
    rows.push([NB.understoodLabel, NB.routeKinds[internals.route_kind] || internals.route_kind]);
  }
  const piiTotal = Object.values((guardrail && guardrail.pii_counts) || {}).reduce((sum, n) => sum + n, 0);
  rows.push([NB.piiLabel, piiTotal > 0 ? NB.piiRedacted(piiTotal) : NB.piiNone]);
  lane.appendChild(kvList(rows));
  return lane;
}

function plannerText(decision) {
  if (!decision) return null;
  if (decision === "generic") return NB.plannerGeneric;
  return NB.plannerProbe(decision.element, decision.prompt_style);
}

// The analyst's `leaning` is deliberately not read here: type codes stay in
// 技术细节 (appendLeaningBlock). Element codes in `unresolved` follow the same
// `internals`-only visibility as observations.
function analystRows(analyst) {
  const rows = [];
  const notes = {
    stale: NB.analystStale,
    failed: NB.analystFailed,
    absent: NB.analystAbsent,
  };
  if (notes[analyst.status]) rows.push([NB.analystLabel, notes[analyst.status]]);
  const unresolved = analyst.unresolved || [];
  if (unresolved.length) {
    const list = el("div");
    for (const item of unresolved) {
      const [a, b] = item.between || [];
      list.appendChild(el("div", null, NB.unresolvedLine(a, b, item.why)));
    }
    rows.push([NB.unresolvedLabel, list]);
  }
  if (analyst.learn) {
    const node = document.createDocumentFragment();
    node.appendChild(el("div", null, analyst.learn));
    if (analyst.kind_of_experience) node.appendChild(el("div", "mono", analyst.kind_of_experience));
    if (analyst.anchor_quote) node.appendChild(el("div", "mono", `“${analyst.anchor_quote}”`));
    rows.push([NB.learnLabel, node]);
  }
  if (analyst.enough_to_type) rows.push([NB.analystLabel, NB.enoughToType]);
  return rows;
}

function toolCallText(call) {
  const kind = call.tool === "probe_intents" ? NB.toolNames.probe : NB.toolNames.theory;
  return NB.toolLine(kind, call.query || "");
}

function reasonLane(internals) {
  const lane = laneElement("reason");
  if (!internals) {
    lane.appendChild(el("p", "mono", NB.noInternals));
    return lane;
  }
  const guardAction = internals.guardrail && internals.guardrail.action;
  if (guardAction === "block" || guardAction === "pause") {
    lane.appendChild(kvList([[NB.actLabel, NB.reasonSkipped]]));
    return lane;
  }
  const analyst = internals.analyst;
  // Free flow (analyst/interviewer present): no fact gate, so no fact rows.
  const freeFlow = Boolean(analyst || internals.interviewer);
  const accepted = freeFlow ? [] : internals.accepted_facts || [];
  for (const fact of accepted) {
    const block = el("dl", "fact");
    for (const [label, value] of [
      [NB.situation, fact.situation],
      [NB.action, fact.actual_action],
      [NB.outcome, fact.outcome],
    ]) {
      block.appendChild(el("dt", null, label));
      block.appendChild(el("dd", null, value || NB.none));
    }
    lane.appendChild(block);
  }
  const rows = [];
  if (internals.interviewer && internals.interviewer.reply_kind === "review") {
    rows.push([NB.actLabel, NB.reviewEntered]);
  }
  if (accepted.length === 0 && !freeFlow) rows.push([NB.factsTotalLabel, NB.factsNone]);
  if (analyst) rows.push(...analystRows(analyst));
  const withdrawn = freeFlow ? [] : internals.withdrawn_facts || [];
  if (withdrawn.length) rows.push([NB.factsTotalLabel, NB.withdrawn(withdrawn.length)]);
  const observations = internals.new_observations || [];
  if (observations.length) {
    const list = el("div");
    for (const item of observations) {
      list.appendChild(el("div", null, NB.observationLine(item.element, item.attitude, item.evidence_span)));
    }
    rows.push([NB.observationsLabel, list]);
  }
  const judgements = internals.judgements || [];
  if (judgements.length) rows.push([NB.judgementsLabel, NB.judgementsCount(judgements.length)]);
  const gate = internals.gate;
  if (gate) {
    const missing = gate.missing && gate.missing.length ? NB.gateMissing(gate.missing.join(", ")) : "";
    rows.push([NB.gateLabel, `${gate.open ? NB.gateOpen : NB.gateClosed}${missing}`]);
  }
  const planned = plannerText(internals.planner_decision);
  if (planned) rows.push([NB.nextLabel, planned]);
  lane.appendChild(kvList(rows));
  return lane;
}

function actLane(traceTurn) {
  const lane = laneElement("act");
  const internals = traceTurn.internals;
  const rows = [];
  if (internals) {
    const kindText = NB.responseKinds[internals.response_kind] || internals.response_kind || NB.none;
    const value = document.createDocumentFragment();
    value.appendChild(chip(kindText));
    const notes = [];
    if (internals.expression_fallback) notes.push(NB.fallbackUsed);
    if (internals.error_code) notes.push(NB.errorCode(internals.error_code));
    if (notes.length) value.appendChild(el("span", "mono", notes.join(" · ")));
    rows.push([NB.actLabel, value]);
  }
  const interviewer = internals && internals.interviewer;
  if (interviewer) {
    const value = document.createDocumentFragment();
    value.appendChild(chip(NB.replyKinds[interviewer.reply_kind] || interviewer.reply_kind || NB.none));
    value.appendChild(el("span", "mono", interviewer.used_intent ? NB.intentUsed : NB.intentNotUsed));
    rows.push([NB.replyKindLabel, value]);
  }
  const toolCalls = (internals && internals.analyst && internals.analyst.tool_calls) || [];
  if (toolCalls.length) {
    const list = el("div");
    for (const call of toolCalls) list.appendChild(el("div", null, toolCallText(call)));
    rows.push([NB.toolsLabel, list]);
  }
  const summary = traceTurn.summary;
  if (summary) {
    rows.push([NB.callsLabel, NB.callsValue(summary.provider_calls || 0, Math.round(summary.total_ms || 0))]);
  }
  if (rows.length === 0) rows.push([NB.actLabel, NB.none]);
  lane.appendChild(kvList(rows));
  return lane;
}

function learnLane(internals, factTotal) {
  const lane = laneElement("learn");
  const rows = [];
  if (internals) {
    const ids = internals.route_examples || [];
    rows.push([NB.examplesLabel, ids.length ? NB.examplesValue(ids.length, tallyExampleKinds(ids)) : NB.examplesNone]);
  }
  const freeFlow = Boolean(internals && (internals.analyst || internals.interviewer));
  if (!freeFlow) rows.push([NB.factsTotalLabel, NB.factsTotalValue(factTotal)]);
  lane.appendChild(kvList(rows));
  return lane;
}

/**
 * The four-section notebook body for one trace turn (or an empty note when
 * the turn's trace has not arrived yet). `factTotal` is the running count of
 * confirmed facts, computed by the caller from the whole store.
 */
export function renderNotebook(traceTurn, { factTotal = 0 } = {}) {
  const body = el("div", "notebook__body");
  if (!traceTurn) {
    body.appendChild(el("p", "thinking-empty", STRINGS.interview.thinkingNoData));
    return body;
  }
  body.appendChild(perceiveLane(traceTurn.internals));
  body.appendChild(reasonLane(traceTurn.internals));
  body.appendChild(actLane(traceTurn));
  body.appendChild(learnLane(traceTurn.internals, factTotal));

  const tech = el("details", "notebook__tech");
  tech.appendChild(el("summary", null, NB.techDetails));
  tech.appendChild(renderThinkingBody(traceTurn));
  body.appendChild(tech);
  return body;
}
