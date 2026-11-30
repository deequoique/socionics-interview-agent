# Quality Guidelines

> Code quality standards for frontend development.

---

## Overview

<!--
Document your project's quality standards here.

Questions to answer:
- What patterns are forbidden?
- What linting rules do you enforce?
- What are your testing requirements?
- What code review standards apply?
-->

(To be filled by the team)

---

## Forbidden Patterns

- External URLs in `index.html`, `styles.css` or the JS modules: fonts, CDNs, analytics. The only links out are user-clicked `tel:` and WhatsApp help-line links in the care card.
- Colour of any hue. The owner chose plain grey; see the component guidelines for the tokens.
- `innerHTML` with server or user text.
- Hard-coded help-line numbers. They come from `rules.v2.json` text.
- Type codes, probabilities or characterisations in the interview view outside the collapsed 技术细节.

---

## Required Patterns

- Every user-facing string goes in `strings.js`, and every backend `error_code` has an entry. A test checks this.
- `[hidden] { display: none; }` overrides for display-styled toggled blocks.
- Pure, exported helpers for logic worth testing, such as `dedupeQuotes`, `candidateRows` and `panelGridRows`. The backend keeps the authoritative quote de-duplication in `report/reasons.py`; the frontend copy only cleans legacy cards.

---

## Testing Requirements

- `tests/test_web_frontend.py` pins frontend behaviour by reading the sources:
  - layout heights;
  - the `[hidden]` overrides;
  - the care-card gating and link detection;
  - the notebook section strings and route-kind coverage;
  - the report grid, candidate filter and quote de-dup;
  - the finish de-duplication;
  - the consent version;
  - no external URLs.
- Rename a pinned class or id only together with its test, and say so in the change.
- Browser check before committing visible changes (main session):
  - 1280×720 for the interview, care card and report;
  - 375×812 with the drawer;
  - dark mode;
  - no horizontal overflow.

---

## Code Review Checklist

- [ ] Strings are in `strings.js`, with no colour and no external URL.
- [ ] `[hidden]` overrides exist for any new toggled block.
- [ ] No internal ids or type labels leak into visible interview text.
- [ ] Reduced-motion and keyboard focus are checked.
- [ ] Desktop and phone screenshots were looked at.
