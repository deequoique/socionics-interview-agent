# Quality Guidelines

> Code quality standards for backend development.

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

Code should be modular, cohesive, and easy to review. Prefer clear boundaries
over large files that mix unrelated responsibilities. File length is not a
hard numeric limit: keep a file together when splitting it would obscure the
domain or create artificial indirection, but split it when multiple concerns
can evolve independently.

---

## Forbidden Patterns

<!-- Patterns that should never be used and why -->

Avoid:

- Large modules that combine domain logic, I/O, configuration, and formatting
  without a clear reason.
- Copy-pasted business rules, validators, serializers, or constants when a
  shared owner is appropriate.
- Circular dependencies, hidden global state, and imports across unrelated
  layers.
- Clever control flow or dense one-liners that reduce readability.
- Comments that restate the implementation or describe obvious operations.

---

## Required Patterns

<!-- Patterns that must always be used -->

Require:

- One clear responsibility per module, with functions kept focused and
  cohesive.
- Existing utilities and contracts to be searched before introducing new
  helpers or duplicate types.
- Explicit boundaries for validation, transformation, persistence, and I/O.
- Concise comments for non-obvious decisions, invariants, external
  constraints, compatibility workarounds, and complex algorithms.
- Related code to follow the established directory, naming, and dependency
  direction conventions.

---

## Testing Requirements

<!-- What level of testing is expected -->

Add focused tests for new or changed behavior, especially for shared modules,
boundary conversions, error handling, and edge cases. When a refactor changes
module boundaries without changing behavior, retain the existing coverage and
run the relevant test suite.

---

## Code Review Checklist

<!-- What reviewers should check -->

Reviewers should check:

- Responsibilities and dependencies are split at sensible boundaries.
- The change does not introduce an unnecessarily long or mixed-responsibility
  file.
- Existing code was reused where appropriate and duplicated logic was not
  introduced.
- Names, control flow, and comments are clear without being verbose.
- Tests cover changed behavior and important failure or boundary cases.
