# Versioned Runtime Rules

This directory contains machine-readable, versioned rule registries consumed by or prepared for the runtime.

- [`quadra-language-rules.v0.1.json`](quadra-language-rules.v0.1.json) — Frozen-for-design Quadra language axes, four-Quadra profiles, 16-type membership, and the 24Q-only verification gate.
- [`information-theory-rules.v0.1.json`](information-theory-rules.v0.1.json) — Observable information-element features, context-dependent 1D–4D assessment rules, and adaptive question-route metadata.
- [`information-observation-schema.v0.1.json`](information-observation-schema.v0.1.json) — Answer-grounded observation fields and prohibited type-evidence fields.
- [`model-a-structure.v0.1.json`](model-a-structure.v0.1.json) — Reference-only Model A position properties; no type-function mapping is frozen here.
- [`information-inference-policy.v0.1.json`](information-inference-policy.v0.1.json) — Staged handoff from answer observations to structural hypotheses and later Model A comparison.

Human-readable explanations and source interpretation live under [`docs/theory/`](../../docs/theory/quadra-language-reference.md). Runtime loaders are kept in separate modules from provider policy and loop code. Do not copy raw private source documents or local filesystem paths into this directory.
