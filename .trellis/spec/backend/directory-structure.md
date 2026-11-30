# Directory Structure

> How backend code is organized in this project.

---

## Overview

The repository separates executable Python code, versioned runtime data,
human-readable project documentation, tests, and Trellis workflow artifacts.
Frozen project knowledge must not remain only in a task research directory.

## Directory Layout

```text
socionics_agent/        Python runtime, policies, schemas, adapters, and CLI
data/
├── question-banks/     Frozen questionnaire inputs
├── rules/              Machine-readable, versioned runtime rule registries
└── normalized/         Gitignored derived questionnaire artifacts and metadata
docs/
└── theory/             Human-readable theory references and evidence boundaries
tests/                  Unit, integration, privacy, and deterministic smoke tests
.trellis/
├── spec/               Durable engineering conventions
└── tasks/              Planning, decisions, and implementation history
```

## Module Organization

- Put executable business logic and stable public contracts in
  `socionics_agent/`.
- Put frozen machine-readable inputs under a versioned `data/` subdirectory.
  Runtime code should load these files explicitly and bind their version or
  digest into checkpoint identity when they affect semantics.
- Put human-readable theory interpretation, provenance, and caveats in
  `docs/theory/`. Link to the canonical registry rather than copying it.
- Keep derived questionnaire artifacts under `data/normalized/`. The normalizer
  must bind source inventory, question-bank, alias, normalizer, grouping, and
  freeze-policy digests in a safe metadata sidecar. Visible answer exports,
  evaluator labels, manifests, and aggregate audits are separate projections.
  Generate them in a sibling staging directory and publish with a directory
  swap so a failed validation cannot leave a mixed artifact set.
- Keep raw private source documents outside the repository. Record only a safe
  source class or document name when needed for provenance.
- Use `.trellis/tasks/` for task-scoped planning and research history. Once a
  rule or reference is frozen for project use, move its canonical copy into
  `data/` or `docs/` and leave links in the task artifacts.

## Naming Conventions

- Use lowercase kebab-case for documentation and data files.
- Include semantic versions in behavior-affecting registries, for example
  `quadra-language-rules.v0.1.json`.
- Keep Python modules in lowercase snake_case.
- Do not put local absolute paths, participant identifiers, raw answers, or
  private provider payloads into committed documentation or rule registries.

## Examples

- `data/question-banks/core_24q.v1.json` — frozen questionnaire data.
- `data/rules/quadra-language-rules.v0.1.json` — versioned theory registry.
- `docs/theory/quadra-language-reference.md` — human-readable interpretation.
- `socionics_agent/policy.py` — assessment-policy boundaries.
