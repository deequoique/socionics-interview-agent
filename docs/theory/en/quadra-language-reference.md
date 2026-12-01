# Quadra Language Style Reference (v0.2)

> English translation of ../quadra-language-reference.md. Section order mirrors the Chinese source one to one.

## Document Scope

This document is theory reference material compiled from the user-provided `soc-ai-instructions.docx` (original filename in Chinese, translated here), for use by the runtime's Quadra review mechanism.

It is neither an execution procedure nor a set of instructions for the model to follow item by item. It provides only:

- observable language signals;
- the relationship between signals and theoretical dimensions;
- the combined mapping for Alpha / Beta / Gamma / Delta;
- principles for handling insufficient evidence, conflicts, and backtracking;
- discrimination directions usable when selecting diagnostic questions from the frozen 24Q.

The stage order, mandatory prohibitions, example output formats, and "must be executed item by item" content of the original are not treated as process constraints for the runtime.

## Source and Status

- Source file: the user-provided `soc-ai-instructions.docx` (original filename in Chinese; the original file is not included in the repository);
- Current status: `quadra-language-rules` v0.2 has been confirmed by the user and frozen for runtime design; a source audit is still required before the formal Pilot;
- Usage boundary: may be used for mechanism design and offline experiments; without confirmation it must not serve as the sole theoretical basis for the formal Pilot;
- Evidence principle: language style can only form signals and confidence; it cannot by a single word, topic, or isolated self-description directly determine a type.
- Rule registry: [`quadra-language-rules.v0.1.json`](../../../data/rules/quadra-language-rules.v0.1.json); the currently frozen scope is the four-quadra language axes, the observable-feature mapping, the 16-type membership mapping, profiles, and the runtime gate, with status `frozen_for_runtime_design`.

## Core Objects

### 1. Functions and Model A Positions

The document describes Model A with 8 information functions. Position relationships and function content can serve as structural constraints, but the model should not fill them in directly from memory:

| Position | Name in the document | Reference function | Main description |
|---|---|---|---|
| 1 | Leading | 1st | Most natural, continuously on, the cognitive core |
| 2 | Creative | 2nd | Outward output, flexible across situations, complements the leading function |
| 3 | Role | 3rd | Social norms and adaptive expression |
| 4 | Vulnerable | 4th | Personal experience, easily anxious or triggered by criticism |
| 5 | Suggestive | 5th | Dual's input and need to recharge |
| 6 | Mobilizing | 6th | Intermittent mobilization and action |
| 7 | Ignoring | 7th | Can point out problems but does not take them seriously |
| 8 | Demonstrative | 8th | Skilled demonstration or playful expression |

### 2. Dimensionality Signals

The document describes function strength and dimensionality as observable tendencies:

| Dimensionality | Observable manifestation | Interpretation boundary |
|---|---|---|
| 4D | Long-term tracking, global sense of time, wide scope, handled with ease | Cannot be determined from "having foresight" alone |
| 3D | Situationally flexible, rich in layers, able to go beyond a single norm | Requires cross-context evidence |
| 2D | Familiar with norms, correct but rather rigid, like a social mask | May be acquired through training, not necessarily a natural preference |
| 1D | Relies mainly on personal experience, lacks comparison standards, anxious or stubborn | Requires observing the reaction when challenged |

## Quadra Mapping

### 1. Three Observable Axes

The document gives three dichotomous axes that can be observed through language and interaction style:

| Observation axis | One end | Other end | Typical observation sentence |
|---|---|---|---|
| Democratic — Aristocratic | Attends to the attributes of an individual as an independent object | Attends to the object's position in a network of relationships | "What is this person like in themselves" or "who is he related to and how" |
| Merry — Serious | Actively creates emotional resonance and a relaxed atmosphere | Objective distance, emotional restraint, problem orientation | "Liven up the mood" or "get the facts straight first" |
| Judicious — Decisive | Weighs repeatedly, keeps possibilities open | Cuts off quickly, settles promptly | "Let's wait and see" or "decide right now" |

These axes are observation tools, not single-question classifiers. The model does not submit axis names or polarities directly; the model submits only the observable features registered below, and the runtime then maps them to internal axis signals. The internally merged result still allows `positive / negative / mixed / unknown`.

### 1.1 Observable Features the Model May Submit

| Feature ID | Observation meaning | Runtime mapping |
|---|---|---|
| `focus_individual_attributes` | Attends to personal attributes, choices, or differences | Democratic |
| `focus_roles_relationships` | Attends to identity, group position, roles, or relationship networks | Aristocratic |
| `creates_shared_mood` | Creates resonance, shared emotion, or relaxed interaction | Merry |
| `emphasizes_facts_risk_limits` | Emphasizes facts, risks, responsibility, feasibility, or limits | Serious |
| `compares_options_preserves_possibilities` | Compares options, preserves possibilities, or waits for information | Judicious |
| `sets_boundaries_pushes_action` | Sets boundaries, cuts off alternatives, or pushes action | Decisive |

The feature ID and its intensity are the only Quadra-related fields the model inputs. Axis names, polarities, signal IDs, and question/answer provenance are generated by the runtime registry and executor.

### 2. Quadra Combinations

According to the combination formula in the document, the following Quadra-level reference profiles can be derived. These profiles are combinatorial derivations; they do not mean a conclusion can be drawn from the three labels alone:

| Quadra | Democratic/Aristocratic | Merry/Serious | Judicious/Decisive | Language style reference |
|---|---|---|---|---|
| Alpha | Democratic | Merry | Judicious | Tends to talk about individual experience and new possibilities, values relaxed exchange, tends to keep room for exploration |
| Beta | Aristocratic | Merry | Decisive | Tends to talk about group position, shared atmosphere, and mobilization; expression is more rallying; at key points tends to set the tone quickly |
| Gamma | Democratic | Serious | Decisive | Attends to individual responsibility, practical exchange, and results; restrained tone; when problems arise tends to cut off directly |
| Delta | Aristocratic | Serious | Judicious | Attends to actual position within relationships, stability, and long-term risk; restrained expression; tends to evaluate step by step |

### 3. Standard Mapping Between the 16 Types and Quadras

This project adopts the commonly used Socionics Quadra membership as the first-version mapping:

| Quadra | Member types |
|---|---|
| Alpha | ILE, LII, ESE, SEI |
| Beta | EIE, LSI, SLE, IEI |
| Gamma | LIE, ILI, SEE, ESI |
| Delta | LSE, SLI, EII, IEE |

This mapping is used to check whether the "16-type candidates" and the "language-style quadra" agree. It is not an extra scoring item, and the model is not allowed to rewrite 16-type scores directly on the basis of a quadra.

### 4. Symmetric Usage Boundaries of the Four Quadras

All four Quadras are only Quadra-level hypotheses; they are not directly equivalent to any specific type and are not directly written into numerical scores. Each quadra needs evidence across multiple answers, allows mixed and unknown outcomes, and cannot be determined directly from one personality word, one occupation, or one topic.

#### Alpha

- Possible supporting signals: attends to individual differences and personal experience; actively explores new possibilities; tends to create a relaxed, equal exchange atmosphere; keeps options open and compares possibilities when deciding;
- Possible opposing signals: for a long time uses camps and identity relationships as the main framework; clearly suppresses emotional interaction; quickly divides positions and pushes action;
- Easily confused: being talkative, humorous, or creative does not in itself equal Alpha; one must simultaneously observe the object framework, emotional atmosphere, and decision tempo;
- Diagnostic direction: have the respondent compare several options and describe how they keep possibilities open in an equal discussion.

#### Beta

- Possible supporting signals: often describes problems in terms of groups, camps, role positions, and shared atmosphere; can actively mobilize emotion or bring others into a shared state; when facing key disagreements tends to set the tone quickly, divide positions, or push action; gives continuous narratives about long-term direction, power relations, or changes in the situation;
- Possible opposing signals: starts mainly from individual attributes and personal experience and rarely talks about relationship networks; keeps a distance from emotional and group issues for a long time; when facing disagreement keeps several possibilities open and rarely expresses in camp-oriented or action-oriented ways;
- Easily confused: being forceful, enthusiastic, holding a leadership position, or dramatic expression alone does not equal Beta;
- Diagnostic direction: have the respondent describe group conflict, how positions form, and how they push others toward a common direction.

#### Gamma

- Possible supporting signals: attends to individual responsibility, practical exchange, boundaries, and final results; restrained expression, talking first about risks, costs, and practicability; when facing disagreement tends to cut off directly, make trade-offs, and push the decision forward;
- Possible opposing signals: continuously pursues relaxed resonance while avoiding responsibility and costs; keeps all possibilities open for a long time; describes problems mainly through group atmosphere or identity position rather than individual responsibility;
- Easily confused: serious, efficiency-oriented, or critical expression does not in itself equal Gamma; one must observe whether individual responsibility and decisive trade-offs are emphasized together;
- Diagnostic direction: have the respondent explain trade-offs, boundaries, and results in a situation with limited resources and clear responsibility.

#### Delta

- Possible supporting signals: attends to actual position within relationships, stability, everyday experience, and long-term risk; restrained expression but not necessarily confrontational; tends to evaluate step by step, attending to concrete conditions and sustainability;
- Possible opposing signals: frequently forms camps and mobilizes emotion; stresses only quick cutting off without discussing long-term impact; ignores individuals' actual feelings and practical limits;
- Easily confused: being cautious, gentle, or attentive to everyday details does not in itself equal Delta; one must simultaneously observe the relationship framework, emotional style, and decision tempo;
- Diagnostic direction: have the respondent describe how they decide step by step within long-term cooperation, daily arrangements, and practical limits.

The determination of a quadra should come from the combination of the three axes, not from picking whichever of the four paragraphs above seems closest:

```text
Object framework (democratic/aristocratic)
        + emotional atmosphere (merry/serious)
        + decision tempo (judicious/decisive)
        -> Quadra ranking + confidence + conflict explanation
```

## Signal Cards Usable by the Runtime

### Signal Card: Democratic / Aristocratic (runtime internal signal)

- `signal_id`: `quadra.object_vs_relation`
- Observation target: when speaking, whether attention is on "the object's own attributes" or "the object's position in a network of relationships";
- Supports democratic: often discusses personal traits, personal choices, and individual differences separately;
- Supports aristocratic: often discusses identity, groups, contextual relationships, who stands with whom;
- Easily confused: occupation, family, or social topics are not in themselves evidence;
- Main function: distinguishes Alpha/Gamma from Beta/Delta.

### Signal Card: Merry / Serious (runtime internal signal)

- `signal_id`: `quadra.affect_atmosphere`
- Observation target: whether the speaker actively creates emotional resonance and a relaxed atmosphere;
- Supports merry: actively regulates the atmosphere, invites others to share emotion, uses dramatic or rallying expression to drive the group;
- Supports serious: keeps an objective distance, focuses on facts, risks, responsibility, and limits;
- Easily confused: being extroverted, talkative, or polite does not equal merry; being quiet does not automatically equal serious;
- Main function: distinguishes Alpha/Beta from Gamma/Delta.

### Signal Card: Judicious / Decisive (runtime internal signal)

- `signal_id`: `quadra.decision_tempo`
- Observation target: when facing a decision, whether the speaker keeps weighing or quickly cuts off and settles;
- Supports judicious: compares repeatedly, keeps options open, waits for more information, stresses timing;
- Supports decisive: quickly fixes a direction, draws boundaries, stresses immediate action;
- Easily confused: job duties or the size of the risk affect decision speed, so observe across contexts;
- Main function: distinguishes Alpha/Delta from Beta/Gamma.

### Signal Card: Process / Result

- `signal_id`: `reasoning.process_vs_result`
- Observation target: whether the narrative emphasis is the chain of reasoning and the formation process, or relationships/results and the final destination;
- Supports process: first states the logical framework, steps, derivation, and how the judgment was formed;
- Supports result: first states the perception of relationships, the outcome, the impact, and the final state to be reached;
- Easily confused: the topic of the answer changes the narrative order, so it cannot alone determine the Quadra.

### Signal Card: Positivist / Negativist

- `signal_id`: `reasoning.opportunity_vs_risk`
- Observation target: when seeing a new proposal, whether one first sees opportunity and connection, or loopholes and separation;
- Supports positivist: first expands possibilities, opportunities, combinations, and room for development;
- Supports negativist: first checks for defects, risks, breakpoints, and what is infeasible;
- Easily confused: industry training and current pressure significantly affect the expression of risk.

### Signal Card: Asking / Declaring

- `signal_id`: `interaction.question_vs_declaration`
- Observation target: whether tone and interaction are help-seeking and tentative, or declarative and rallying;
- Supports asking: frequently requests confirmation, uses hedged tone, leaves the judgment open to the other party;
- Supports declaring: uses a firm tone to set direction, state a position, and push others toward the same direction;
- Easily confused: language habits, cultural politeness, and the text medium cause bias.

### Signal Card: Constructivist / Emotivist

- `signal_id`: `interaction.distance_vs_influence`
- Observation target: in conflict, whether the speaker first sets distance and structure, or engages emotion and influences others;
- Supports constructivist: detaches, defines boundaries, builds frameworks, reduces emotional involvement;
- Supports emotivist: regulates emotion, changes the atmosphere, directly influences others' feelings and actions;
- Easily confused: mature conflict handling may contain both.

## Theoretical Constraints and Conflict Records

### Allowed States

Theoretical dimension and Quadra judgments use the following states rather than a simple "yes/no":

- `retained`: current evidence supports keeping it;
- `excluded`: temporarily excluded after reaching the threshold;
- `uncertain`: insufficient evidence or mixed direction;
- `restored`: new evidence brings a previously excluded direction back into the candidate set.

Exclusion is not permanent deletion. Every exclusion, restoration, and conflict must record the source answer, signal version, rule version, and revision id.

### Cross-Layer Conflicts

The following situations should enter conflict or pending confirmation rather than being silently overwritten:

- the main members of the 16-type candidates are concentrated in one Quadra, but the language signals support another Quadra more;
- the three Quadra axes point in mutually inconsistent directions and cannot form a stable profile;
- the same signal shows clearly opposite directions in different answers;
- language signals come only from a single topic, a single emotion, or a single short sentence;
- the model attempts to submit directly a `score`, `score_delta`, a final type, an axis name/polarity, or an unregistered theoretical dimension.

A conflict is a diagnostic state, not an automatic block. As long as the three axes and at least three different answers form a profile of non-low confidence, and the language quadra agrees with the quadra of the current Top-1 type, `gate_eligible` can be true; mixed/opposing signals lower the confidence and retain the conflict reason. Only insufficient evidence, low confidence, or cross-layer quadra inconsistency continue to block.

## Diagnostic Question Reference

At the current stage, generating new questions on the spot outside the 24 questions is not allowed. When Quadra-layer confidence is low or there is a cross-layer conflict, one may only choose, from the frozen 24Q not yet answered, the questions with more discriminating value. A question should describe "what is to be distinguished", not hint at the answer.

Question metadata should include:

- `target_quadras`: the two or more Quadras to be distinguished;
- `target_signal_ids`: the language signals to be elicited or observed;
- `current_conflict`: why things are currently uncertain;
- `discrimination_intent`: which kind of uncertainty the answer is expected to reduce;
- `question_origin`: fixed to `frozen_bank_only` in the first version of this project;
- `budget_remaining`: the number of remaining diagnostic questions.

A qualified diagnostic question should have the respondent describe a concrete experience, the basis of a judgment, a position in a relationship, a decision process, or how they handle conflict, rather than asking directly "which quadra do you belong to". If all 24 questions are used up and the contradiction remains, output uncertainty and a conflict explanation.

## Runtime Integration Suggestions

Compile the content of this document into a versioned registry rather than stuffing the full text into every prompt:

```text
answer evidence
  -> signal cards
  -> merged Quadra evidence
  -> provisional Quadra ranking + confidence
  -> cross-layer consistency check
  -> final gate or unused frozen-24Q diagnostic question
```

The full rule text, source citations, and explanations are for offline audit; at runtime only the current registry version, the relevant signal cards, and the necessary diagnostic question templates are loaded. If RAG is needed in the future, this document can serve as a retrievable raw knowledge base, but the first version still treats the frozen registry as authoritative.

## v0.2 Frozen Boundaries

- The three main axes are "democratic/aristocratic, merry/serious, judicious/decisive";
- The model submits only observable features; axes and polarities are mapped by the runtime;
- The four Quadras serve only as a review layer and do not directly rewrite 16-type scores;
- Confidence first uses qualitative conditions: across questions, across axes, and without unresolved counter-evidence;
- 24Q is the only diagnostic question budget at present; no questions outside the bank are generated;
- Rise/fall, numerical thresholds, independent test sets, and RAG are left to later, separate versions.
