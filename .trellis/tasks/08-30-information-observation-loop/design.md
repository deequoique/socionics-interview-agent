# Design

`submit_turn_decision` remains the only analyzing-phase action in the default
single-turn policy. Its observation items may include registered
`information_features`, while a top-level `information_judgment` records the
model's coarse information quality, reason, and suggested question route.

The executor validates these fields, creates answer-scoped information
signals, and stores the judgment in `RunState.information_judgment_history`.
The information assessment remains outside candidate evidence and scoring.
The judgment is also exposed in the bounded state summary so the next model
turn can use the previous rationale when proposing `next_question`.

The legacy `shadow_observation_mode=True` remains available for compatibility
tests, but the frozen pilot uses the default single-tool mode.
