# Adaptive probing and evaluation strategy

## Problem

Separating information-element occurrence from type evidence prevents invalid scoring, but by itself only improves audit quality. To add diagnostic value, element observations should drive what the system asks next.

The existing frozen benchmark cannot answer novel questions. Each replay case contains answers only for `core_24q.v1`; therefore fully free-form follow-ups cannot be compared offline on the same 20-case cohort.

## Recommended Product Shape

Use bounded adaptive probing rather than unrestricted question generation.

1. Ask a frozen 24Q seed question that exposes an information domain.
2. Record the element content without changing candidate scores.
3. Identify the missing structural parameter, such as experience, norms, situation, time, or a competing interpretation.
4. Select one reviewed probe from a versioned probe bank.
5. Record the response as an unconfirmed parameter indicator.
6. Confirm or reject a structural hypothesis only after multiple probes with explicit demand and conflicting explanations.
7. Compare confirmed structure with type models only at the final theory layer.

A probe should have structured metadata:

```yaml
probe_id: te-situation-exception-v1
target_element: Te
target_parameter: situation
prompt: 请比较两种都有效但适用于不同条件的方法。你在什么情况下会改用另一种？
elicitation_demand: compare_methods_and_context_switch
valid_observations:
  - identifies_relevant_conditions
  - changes_method_by_context
confounds:
  - professional_training
  - rehearsed_domain_knowledge
followup_of:
  - uses_practical_effectiveness
```

The model may choose the probe and explain the missing information, but it may not invent the scoring meaning of the answer.

## Why Not Fully Free-Form First

- Different runs may ask semantically different questions, making paired evaluation noisy.
- A leading question can manufacture the indicator it is supposed to observe.
- The model may encode an assumed type in the wording and then treat agreement as confirmation.
- Existing recorded respondents have no answers for novel questions.
- Failures become hard to locate: question quality, respondent behavior, indicator extraction, and type comparison all change at once.

Free-form generation can later be tested as a separate arm after the bounded version establishes a baseline.

## Evaluation Ladder

### Level 1: deterministic runtime tests

Test without respondents:

- element occurrence never changes candidate score;
- missing parameter routes to an eligible probe;
- a probe cannot claim to test a parameter absent from its registry metadata;
- one response or one indicator cannot confirm a structural hypothesis;
- unanswered/non-elicited parameters are not counterevidence;
- checkpoint, audit and privacy semantics remain deterministic.

Synthetic answers are valid here only for testing state transitions, never for estimating typing accuracy.

### Level 2: offline 24Q shadow evaluation

Run the new observer over existing development cases while retaining all 24 recorded answers. Measure:

- element and parameter coverage by question;
- whether the router chooses a remaining 24Q question that can plausibly gather the missing domain;
- stability of observations across repeated runs;
- human review acceptance of quoted indicator evidence;
- false-positive rate on context/lexical hard negatives.

This validates observation and routing behavior. It cannot validate a novel follow-up's effect because no historical answer exists.

The frozen 20-case cohort should remain untouched until rules and probe bank are frozen. The 56 development records are the appropriate source for iteration.

### Level 3: prospective live probe study

Collect new answers using a frozen probe-bank version. Suggested paired design:

- control: fixed 24Q;
- treatment: a smaller fixed seed set plus bounded adaptive probes;
- same model identity and theory registry;
- respondent label hidden from the agent;
- log every selected probe, target parameter and resulting indicator;
- cap total questions/time for both arms.

Primary outcomes:

- Top-1 / Top-3 against the existing evaluator label;
- number of questions and elapsed time;
- correct type survival in candidate set;
- human acceptance of structural evidence;
- rate of unsupported structural conclusions;
- test-retest consistency on repeated respondents.

### Level 4: free-form question ablation

Only after Level 3, compare bounded probes with free-form follow-ups. Free-form is better only if it improves diagnostic outcomes without increasing leading questions, unsupported indicators, instability, or interview burden.

## Practical First Application

The first useful feature is an interactive interview assistant that says internally:

> This answer contains Te-related content, but no type evidence. Situation handling is still untested, so ask a context-switch probe.

It should not say:

> Te appeared, therefore Te-valuing types gain points.

This turns the information layer into an active measurement planner while preserving the evidence boundary.

## How to Build the Probe Bank

Creating probes and collecting respondent answers are separate phases. A large community survey is not required to draft the first bank.

### Phase A: theory-derived draft

Build a coverage matrix from the adopted theory:

```text
8 information elements
× Experience / Norms / Situation / Time
× clarification / counterexample / context-switch probe forms
```

Do not mechanically create 96 questions. Start with reusable probe intents and instantiate them only where the element domain requires different wording.

Each draft probe must declare:

- what prior answer makes it relevant;
- exactly which parameter it tries to elicit;
- what a satisfactory answer would demonstrate;
- what absence cannot establish;
- leading-language risks and common confounds;
- which alternative probe can test the same parameter differently.

The first draft can be made from the theoretical indicator document plus the current 24Q wording. It should not be learned from frozen evaluation labels.

### Phase B: expert content review

Ask a small number of theory-competent reviewers to evaluate the probe specifications, not to answer a mass questionnaire. Review questions include:

- Does this prompt actually demand the declared parameter?
- Does it accidentally reveal the expected answer or type?
- Could training, occupation or topic familiarity satisfy it without the claimed structure?
- Are two probes duplicates?
- What follow-up would distinguish the main alternative explanation?

Record reviewer disagreements. A probe is not canonical merely because one typist approves it.

### Phase C: cognitive pilot with real respondents

Use approximately 5–10 diverse respondents for qualitative debugging. Ask the probe interactively and then ask what they thought the question meant. This catches confusing wording and leading prompts; it is not an accuracy study.

Avoid relying only on Socionics enthusiasts. Theory-aware respondents may recognize which function or dimension is being tested and produce theory-shaped answers. Include theory-naive participants and record theory familiarity.

### Phase D: small prospective validation

After revision, collect a paired sample rather than publishing an uncontrolled open survey first. A practical initial design is 20–30 respondents:

- fixed seed questions for everyone;
- bounded adaptive probes selected by the agent;
- complete logs of selection reason and target parameter;
- blinded human review of whether the response actually demonstrated the target parameter;
- a type reference obtained independently from the agent's probe answers.

The primary early metric is probe validity, not type accuracy:

- Did the question elicit the intended parameter?
- Did independent reviewers agree?
- Did a second probe confirm or contradict it?
- Was the answer driven by wording, occupation or theory familiarity?

Only after probe validity is acceptable should the study compare final typing accuracy.

### Phase E: community recruitment

Socionics communities can help recruit reviewers and respondents, but an open self-serve questionnaire has limitations:

- self-reported type may not be a reliable reference label;
- respondents may know what each question is testing;
- adaptive follow-ups require an interactive form or bot, not a static survey;
- volunteer samples overrepresent theory-interested users;
- public questions can become rehearsed, reducing future diagnostic value.

If community recruitment is used, separate roles where possible: theory reviewers, respondents, and independent reference typists.

## Minimum Viable Bank

The existing 24Q is already a small question bank and should be the starting point. The MVP should not create a parallel bank from scratch.

First annotate each existing question with:

- primary information domain(s);
- explicit elicitation demands already present in the wording;
- parameters the question does not demand;
- common confounds and leading risks;
- whether a missing parameter is `not_elicited` because the wording did not explicitly demand it; this label makes the absence uninterpretable and does not mean the material could not appear spontaneously;
- which existing 24Q item can provide a complementary probe.

Several current questions already contain useful parameter demands. For example:

- q10 asks for a moral standard and its source, which may elicit personal experience versus norms;
- q16 and q18 explicitly ask about change and development over time;
- q19 asks for definition, purpose and an example;
- q23 asks for a success standard and when that standard should not be used, which may elicit norms and situational exceptions.

After annotating the existing 24Q with an observation-opportunity matrix, reuse those questions wherever they provide adequate material. Do not add a follow-up probe merely because a parameter is not explicitly present in the matrix; add one only after real runs demonstrate a reproducible structural-observation blockage that the existing bank cannot address.

The likely first deliverable is therefore an **annotated 24Q registry plus a small gap-only follow-up set**, not a second independent questionnaire.
