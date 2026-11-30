"""Public A1 runtime facade.

The implementation is split into ``loop``, ``tools`` and ``state_store`` so
each boundary stays testable.  This facade keeps imports convenient for pilot
callers and makes the intended non-legacy entry point explicit.
"""

from .loop import (
    AdaptiveToolLoop,
    DeterministicScoringToolCallingAdapter,
    DeterministicSingleTurnToolCallingAdapter,
    DeterministicToolCallingAdapter,
    ScriptedToolAdapter,
    ScriptedToolCallingAdapter,
    ToolAgentResponse,
    ToolCallingAdapter,
    ToolLoop,
    ToolLoopRequest,
    ToolLoopResult,
)
from .state_store import (
    AtomicCheckpointStore,
    CheckpointStore,
    FileCheckpointStore,
    InMemoryCheckpointStore,
    JsonCheckpointStore,
)
from .policy import (
    AssessmentPolicy,
    AssessmentPolicyError,
    BaseFullReplayPolicy,
    ScoredFullReplayPolicy,
    SingleTurnScoredFullReplayPolicy,
    SingleTurnThresholdStopPolicy,
    ThresholdStopPolicy,
)
from .scoring import EvidenceScoringConfig, EvidenceScoringError, EvidenceScoringRules
from .tools import (
    AnswerSource,
    AnswersPending,
    LiveAnswerSource,
    ReplayAnswerSource,
    single_turn_tool_definitions,
    ToolCall,
    ToolExecutionError,
    ToolExecutor,
    ToolResult,
    tool_definitions,
)

__all__ = [
    "AdaptiveToolLoop",
    "AssessmentPolicy",
    "AssessmentPolicyError",
    "AnswerSource",
    "AnswersPending",
    "AtomicCheckpointStore",
    "BaseFullReplayPolicy",
    "EvidenceScoringConfig",
    "EvidenceScoringError",
    "EvidenceScoringRules",
    "CheckpointStore",
    "DeterministicToolCallingAdapter",
    "DeterministicScoringToolCallingAdapter",
    "DeterministicSingleTurnToolCallingAdapter",
    "FileCheckpointStore",
    "InMemoryCheckpointStore",
    "JsonCheckpointStore",
    "LiveAnswerSource",
    "ReplayAnswerSource",
    "single_turn_tool_definitions",
    "ScriptedToolAdapter",
    "ScriptedToolCallingAdapter",
    "ToolAgentResponse",
    "ToolCall",
    "ToolCallingAdapter",
    "ToolExecutionError",
    "ToolExecutor",
    "ToolLoop",
    "ToolLoopRequest",
    "ToolLoopResult",
    "ToolResult",
    "ScoredFullReplayPolicy",
    "SingleTurnScoredFullReplayPolicy",
    "SingleTurnThresholdStopPolicy",
    "ThresholdStopPolicy",
    "tool_definitions",
]
