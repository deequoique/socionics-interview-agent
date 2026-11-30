# Project Documentation

## Theory references

- [`theory/quadra-language-reference.md`](theory/quadra-language-reference.md) — Human-readable Quadra language signals, mappings, evidence boundaries, and conflict handling.
- [`theory/information-theory-reference.md`](theory/information-theory-reference.md) — Information elements, 1D–4D evidence boundaries, and adaptive low-information routing.

Runtime ownership is split into `socionics_agent/information_theory.py` for
theory interpretation and `socionics_agent/quadra.py` for Quadra verification;
neither module imports the provider loop.

Machine-readable, versioned runtime rules live under [`data/rules/`](../data/rules/README.md). Trellis task folders contain planning history and link back to these project-owned files; they are not the canonical storage location for frozen runtime knowledge.
