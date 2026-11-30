# Discriminator question bank: storage format and preparation (draft for discussion)

Follows the repo convention for question banks: a JSON bank under `data/question-banks/`, versioned in the
filename, `status` field, sha-pinned sidecars, loaded through a registry class with digest checks
(`socionics_agent/theory_metadata.py` pattern). Bank text must never contain type labels shown to the user.

## File: `data/question-banks/discriminators.v0.1.json`

```json
{
  "registry_id": "discriminator_bank",
  "version": "discriminators.v0.1",
  "status": "draft_for_human_review",
  "language": "zh-CN",
  "purpose": "Situational prompts that separate two positions of one information element; never type-labelled.",
  "contrast_keys": ["<element>:<position_a>_vs_<position_b>"],
  "items": [
    {
      "item_id": "disc_se_vulnerable_vs_suggestive_001",
      "element": "Se",
      "contrast": {"position_a": "vulnerable", "position_b": "suggestive"},
      "attitude_contrast": {"a": "avoided", "b": "sought_from_others"},
      "dimension_contrast": null,
      "dimension_note": "both 1D; discriminate on attitude, not competence",
      "prompt_zh": "有没有一次别人替你拍板、推着事情往前走？当时你是松了口气，还是不太舒服？后来你怎么做的？",
      "prompt_style": "situational_open",
      "expected_observations": {
        "a": {"attitude": "avoided", "markers": ["回避正面施压", "被推动时不适", "事后抱怨或退出"]},
        "b": {"attitude": "sought_from_others", "markers": ["欣赏被推动", "主动找人拍板", "依赖外部推力"]}
      },
      "targets_relations": ["quasi_identical", "kindred"],
      "source": {"origin": "<bank name or author>", "original_id": "<id>", "original_lang": "ru", "licence": "unknown", "adapted": true},
      "review": {"status": "unreviewed", "reviewer": null, "notes": null}
    }
  ]
}
```

Field rules:
- `element` ∈ 8 elements; `contrast.position_*` ∈ Model A position names (`leading`, `creative`, `role`,
  `vulnerable`, `suggestive`, `mobilising`, `ignoring`, `demonstrative`).
- `attitude_contrast` is nullable: values, when present, ∈ the ledger attitude vocabulary (`acted_with`,
  `sought_from_others`, `avoided`, `silent_competent`, `unclear`) with `a != b`. `dimension_contrast` is an
  optional sibling field, `{"a": <marker>, "b": <marker>}` with values ∈ the dimension-marker vocabulary
  (`precedent_only`, `cites_norms`, `situational_adaptation`, `temporal_framing`, `unknown`) and `a != b`.
  Every item must carry at least one of the two: two strong (mental, valued) positions such as `leading` vs
  `creative` cannot be separated by the 5-value attitude vocabulary (both are typically `acted_with`), so
  that contrast is classified on dimensionality instead (`leading`=4D `temporal_framing` vs
  `creative`=3D `situational_adaptation`) and `attitude_contrast` is `null`. `role` vs `ignoring` accepts
  either axis (`cites_norms` vs `situational_adaptation`, or `acted_with` vs `silent_competent`).
- `prompt_zh` is what the compose layer paraphrases into the live conversation. It must be open and
  situational (Gulenko: no either/or, no taste questions), must not name types, elements, or functions.
- `expected_observations` is what the ledger extractor should be able to see in each pole's answer. It is the
  bridge to sufficiency/convergence: a PSER-style check ("can this item still move the top-2 margin?") is
  computed from it.
- `targets_relations` is derived, not authored: every contrast implies which confusable relations it separates.
- `source` keeps provenance and licence; `adapted: true` when the text was rewritten from a forced-choice or
  agree/disagree item.

Sidecar (optional, later): `discriminators.v0.1.coverage.json` — per contrast key, the item count and which
type pairs remain without a discriminator.

## Preparation pipeline for a found bank

1. Ingest raw items (CSV/JSON/text) with original id, language, source, licence.
2. Translate/adapt to Chinese; convert agree/disagree or A/B items into open situational prompts about a
   real past event ("有没有一次…你当时怎么做的？"). Keep the original for audit.
3. Tag each item: `element`, `contrast` positions, `attitude_contrast`, `dimension_note`. Items that only
   measure element *content* (e.g. "do you like sports") without a position contrast are rejected.
4. Strip type/element/function names from `prompt_zh`; run the same label validator used by expression.
5. Write `expected_observations` for both poles in ledger vocabulary.
6. Dedupe by contrast key + semantic similarity; keep 3–6 items per contrast key (8 elements × ~4 contrasts
   ≈ 32 keys → 100–200 items is plenty).
7. Validate with a loader (schema, enum, no label leakage, sha256) and mark `review.status`.

An LLM-assisted pass can do steps 2–5 in bulk; the reviewer only checks tags and label leakage.
