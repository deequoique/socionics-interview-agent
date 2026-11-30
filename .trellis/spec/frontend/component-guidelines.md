# Component Guidelines

> How the web UI under `socionics_agent/web/static/` is built. Visual direction: `.trellis/tasks/11-30-frontend-redesign/design.md`; reference mock: `mockup.html` in the same folder.

---

## Overview

- **Stack**:
  - plain ES modules (`app.js`, `pages/*.js`, `components/*.js`, `api.js`) and one `styles.css`;
  - no framework, no build step, no external fonts, scripts or CDN (a test forbids external URLs);
  - every user-facing string lives in `strings.js`.
- **Pages**:
  - `pages/login.js`;
  - `pages/interview.js`: the chat, the agent notebook and the care card;
  - `pages/history.js`: the run list; completed rows link to `/report/<run_id>` (no inline card);
  - `pages/report.js`: `/report/<run_id>`, a loading view with the coarse `stage` (document, panel, scribe) polled from `GET /api/runs/{id}/report`, then the report card. The interview page navigates there when the run becomes `completed`.
- **Components**:
  - `components/thinking.js`: the notebook and the technical-details renderer;
  - `components/report.js`: the report card. Pure helpers such as `candidateRows`, `panelGridRows` and `dedupeQuotes` are exported so tests can pin them.
- **Visual language** (owner decisions, 2026-11-30):
  - system sans only;
  - **plain grey, no colour anywhere**, errors included: no red;
  - ruled-paper background;
  - light-weight large headings;
  - small bracketed uppercase labels (`.eyebrow`);
  - 2px corners, hairlines and "(*)" notes.

---

## Component Structure

- A page module exports `render…Page(root, deps)` and returns a cleanup function (pollers, listeners).
- Build DOM with the local `el(tag, className, text)` helper. Never use `innerHTML` with server or user text.
- **Agent notebook** (`renderNotebook(traceTurn, context)`): four sections in execution order, 感知 Perceive / 推理 Reason / 行动 Act / 学习 Learn. They are built only from the `/trace` turn (`summary`, `timings`, `internals`):

  | Section | Fields |
  |---|---|
  | 感知 | `guardrail` (action, category, judge label and confidence), `route_kind` (Chinese label for every `RouteKind`), `guardrail.pii_counts` |
  | 推理 | `accepted_facts`, `withdrawn_facts`, `new_observations`, `gate`, `planner_decision`; when the turn was a guardrail block or pause: 「本轮不做内容分析」 |
  | 行动 | `response_kind` label, `summary.provider_calls`, total ms |
  | 学习 | `route_examples` count and per-kind tally, running fact count |

  **Free flow** (trace turn carries `internals.analyst` or `internals.interviewer`; old traces keep the rows above):

  | Section | Fields |
  |---|---|
  | 感知 | unchanged |
  | 推理 | analyst `unresolved` and `learn` (with `kind_of_experience` / `anchor_quote` in small text; a note when `analyst.status` is `stale`/`failed`/`absent`); on a review turn (`interviewer.reply_kind == "review"`) 「进入复核：请用户确认记下的几件事」. No accepted/withdrawn-fact rows |
  | 行动 | `interviewer.reply_kind` label, whether the intent was used, analyst `tool_calls`, call count and total ms |
  | 学习 | `route_examples` only; no running fact count |

  `analyst.leaning` appears only inside 「技术细节」.

  The raw timings table and internals go in a collapsed 「技术细节」 `<details>`. Never show type codes or probabilities outside 技术细节; the interview must not reveal typing to the respondent.
- **Care card**:
  - Rendered only while `runtime_status === "paused_for_support"`, from the latest assistant message.
  - The help-line text comes from `rules.v2.json`. It is split into one line per clause on 「；」 and 「。」, and numbers found by regex become `tel:` and WhatsApp links. Numbers are never hard-coded in the UI.
  - The resume button (`:continue`) sits inside the card.
- **Review card**: shown while `runtime_status === "awaiting_final_review"`, from the transcript response's `review` field. One row per item with a 「删掉」 button (posts `:review_remove <item_id>`), a hint that typing in the composer corrects ("哪里不对就直接说"), and 「确认，生成报告」 (posts `:review_confirm`). Strings live in `strings.js`.
- **Report card**:
  - verdict header with 「(*) 判定 / 倾向」 and the agreement line;
  - discussion grid: rows are panelists, columns are rounds; a change gets an arrow and 「改判依据：<vendor>的理由」, never a raw reason id; an early stop is one spanning note; below 600px it becomes a compact `LSE 55% → LSE 50%` list;
  - evidence, de-duplicated with `dedupeQuotes` for legacy cards;
  - scribe passages showing titles only, with the raw id in `title`;
  - candidates greater than 0 only;
  - "(*)" notes;
  - scribe and panel prose passes through `humanizeReasonRefs(text, panel)`, which turns reason ids (`A-r0-1`, `[B-r1-2]`) into 「<vendor>的理由」 (unknown label: 「另一位评审的理由」).

---

## Props Conventions

Components take plain data objects straight from the API: the report card JSON and the trace turn. They never fetch. Pages own fetching and polling.

---

## Styling Patterns

- **Tokens** on `:root`, with a dark override under `prefers-color-scheme`:
  - light: paper `#F2F2F0`, sheet `#F9F9F8`, ink `#1F1F22`, graphite `#6E6E6A`, rule `#DEDEDA`, accent `#2A2A2E`, soft `#E6E6E3`;
  - dark: `#18191B` / `#202124` / `#E8E8E6` / `#A0A09B` / `#333437`, accent `#D8D8D4`, soft `#2C2C2E`.
- Single-class selectors. Spacing with `gap`.
- **Layout**:
  - from 1024px the interview is app-height: a two-column 6fr/4fr grid, with the chat list and the notebook scrolling on their own and the composer at the bottom of the chat column;
  - below 768px the notebook is a bottom drawer, and `--soc-handle-height` reserves space so the closed handle never covers the composer.
- **Motion**: notebook sections fade in and the busy dot breathes. Both are off under `prefers-reduced-motion`.

---

## Accessibility

- Visible `:focus-visible` on every control.
- Touch targets are at least 44px.
- Errors use `role="alert"` and a "(!)" prefix, never colour alone.
- The current nav link has `aria-current`.
- The busy line is one fixed honest string (「正在处理你的回答…」), not rotating fake stage names.

---

## Common Mistakes

- **A `display` rule overriding `[hidden]`.** Any block that sets `display` and is toggled with `hidden` needs `.x[hidden] { display: none; }`. On 2026-11-30 the resume bar showed on every run because of this.
- **Page-level scrolling on desktop.** It pushes new replies below the fold. Keep the chat list as the scroll container and auto-scroll unless the person scrolled up.
- **Leaking internal ids** (reason ids like `A-r0-1`, passage ids like `rules:…`) into visible text. Map them to vendor names or titles.
