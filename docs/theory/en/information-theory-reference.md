# Information Elements and Dimensionality Reference (v0.1)

> English translation of ../information-theory-reference.md. Section order mirrors the Chinese source one to one.

This document defines the language boundary for A1 observation information. It is reference material, not a line-by-line prompt, and it does not prescribe a direct answer for any of the 16 types.

## Layering Principle

When typing, three things must be recorded separately:

1. whether the answer provides evidence for a given information element;
2. whether the current question and answer are sufficient to begin judging that element's dimensionality;
3. whether the answer carries enough information.

A short answer is not negative evidence. A switch of dimension in questioning is triggered only after low-information answers appear repeatedly in the same direction.

## Information Elements

| Element | Observable content |
| --- | --- |
| Ti | Definitions, classification, formal relations, consistency |
| Te | Facts, methods, effects, practicability |
| Fi | Personal values, moral legitimacy, closeness and relationship boundaries |
| Fe | Emotional states, atmosphere, and the effect on other people's emotions |
| Ni | Change, timing, trends, and developmental trajectories |
| Ne | Possibilities, alternatives, combinations, and potential |
| Si | Comfort, bodily experience, concrete details, and everyday stability |
| Se | Pressure, boundaries, resource control, and driving action |

## 1D–4D (not currently determined automatically by the runtime)

| Level | Evidential meaning |
| --- | --- |
| 1D | Can mainly answer only from personal experience or personal standards |
| 2D | Can cite common norms, general standards, or learned rules |
| 3D | Can adjust to context, exceptions, trade-offs, and multiple cases |
| 4D | Can describe regularities across time, within systems, and under changing conditions |

Dimensionality cannot be judged solely from what appears in an answer; one must also consider what the question asked the respondent to demonstrate. If the question only asks "how do you judge an expert", and the respondent does not volunteer a comparison of methods, exceptions, or long-term change, that does not show the respondent cannot handle such content.

A single question-and-answer exchange can record only this: under the demands of that question, which parameters the answer actually covered, and which parameters the question did not adequately elicit. The current runtime writes these into a shadow ledger and may use them to select unused questions; it does not automatically generate 1D–4D, function position, or type conclusions from them.

## Adaptive Dimension Switching

```text
Logical/abstract questions repeatedly yield low information
→ temporarily do not judge the logical dimension
→ switch to ethics, relationship, and value questions
→ information still low: keep switching to other dimensions
→ information clearly increases: record this element's expressive tendency
→ use only as a routing hint for later structural observation, not for direct typing
```

An increase in information is not measured by word count, but by whether judgment criteria, conditions, exceptions, concrete relationships, causal explanations, or cross-context comparisons appear naturally. If every direction yields low information, one may record only "overall low-information expression"; one cannot infer an ethics type or a logic type.

## Typical Interpretation

When the question asks how to judge an expert and the answer is "practice yields true knowledge; they can solve problems", it can be recorded as the respondent spontaneously adopting a Te-oriented judgment criterion in this context. It shows that this answer values verifiable practical results, but it cannot by itself imply Gamma, nor by itself determine the dimensionality of Te.

Next, one should observe in combination with the question and follow-ups: when asked to compare different methods, explain failure exceptions, adjust the criteria to the situation, or discuss how such judgment changes over time, can the respondent naturally add the corresponding information? A dimensionality conclusion comes from this set of question-and-answer feedback, not from what the first answer happened to lack.

## Runtime Boundaries

- The model submits element content and parameter indicators through the separate `record_information_observations`; they enter only the shadow ledger.
- Information observation, cross-question structural hypotheses, Model A comparison, and type evidence are distinct stages; a single indicator produces no score.
- Missing, low-information, and unelicited content does not constitute negative evidence for any element or type.
- Quadra can serve only as a later-stage review and cannot replace element and dimensionality analysis.
- The machine-executable version of the rules is [`information-theory-rules.v0.1.json`](../../../data/rules/information-theory-rules.v0.1.json).
