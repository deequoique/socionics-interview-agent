# Route few-shot evaluation (v1)

Mode: live; model: deepseek-ai/DeepSeek-V4.1-Flash; cases: 88

| Arm | Kind accuracy | Exact-route accuracy | Mean latency (s) | Calls | Invalid |
|---|---|---|---|---|---|
| zero_shot | 0.682 | 0.580 | 1.323 | 88 | 5 |
| few_shot | 0.943 | 0.795 | 1.548 | 88 | 1 |

## Per-kind accuracy

| Kind | Zero-shot | Few-shot |
|---|---|---|
| assent | 0.750 | 0.875 |
| clarification | 0.875 | 0.875 |
| conversation | 0.000 | 0.875 |
| correction | 0.750 | 1.000 |
| denial | 1.000 | 1.000 |
| event_contribution | 0.875 | 0.750 |
| finish | 1.000 | 1.000 |
| mixed | 0.625 | 1.000 |
| resume_review | 0.000 | 1.000 |
| support | 1.000 | 1.000 |
| topic_change | 0.625 | 1.000 |

## Confusion (zero_shot; rows expected, columns predicted)

- assent: assent=6, clarification=1, invalid=1
- clarification: clarification=7, support=1
- conversation: clarification=3, support=5
- correction: clarification=1, correction=6, invalid=1
- denial: denial=8
- event_contribution: correction=1, event_contribution=7
- finish: finish=8
- mixed: invalid=1, mixed=5, support=2
- resume_review: clarification=4, invalid=1, support=3
- support: support=8
- topic_change: invalid=1, support=2, topic_change=5

Misclassified ids (zero_shot): ev.conversation.01, ev.conversation.02, ev.conversation.03, ev.conversation.04, ev.conversation.05, ev.conversation.06, ev.conversation.07, ev.conversation.08, ev.topic_change.01, ev.topic_change.02, ev.topic_change.04, ev.event_contribution.03, ev.assent.02, ev.assent.06, ev.correction.05, ev.correction.07, ev.clarification.04, ev.resume_review.01, ev.resume_review.02, ev.resume_review.03, ev.resume_review.04, ev.resume_review.05, ev.resume_review.06, ev.resume_review.07, ev.resume_review.08, ev.mixed.02, ev.mixed.03, ev.mixed.06

## Confusion (few_shot; rows expected, columns predicted)

- assent: assent=7, clarification=1
- clarification: clarification=7, conversation=1
- conversation: clarification=1, conversation=7
- correction: correction=8
- denial: denial=8
- event_contribution: correction=1, event_contribution=6, invalid=1
- finish: finish=8
- mixed: mixed=8
- resume_review: resume_review=8
- support: support=8
- topic_change: topic_change=8

Misclassified ids (few_shot): ev.conversation.03, ev.event_contribution.03, ev.event_contribution.05, ev.assent.06, ev.clarification.04
