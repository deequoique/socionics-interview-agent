"""Versioned sidecar metadata for the frozen 24-question bank.

The registry describes elicitation context only.  It deliberately has no
candidate, score, type, or function-position semantics.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
from typing import Any, Mapping

from .constants import QUESTION_IDS, QUESTIONNAIRE_VERSION
from .errors import SchemaError, ValidationError
from .schemas import QuestionBank


DEFAULT_METADATA_PATH = Path(__file__).resolve().parents[1] / "data/question-banks/core_24q.theory-metadata.v1.json"


@dataclass(frozen=True, slots=True)
class QuestionTheoryMetadata:
    question_id: str
    primary_elements: tuple[str, ...]
    element_content: tuple[str, ...]
    explicit_demands: tuple[str, ...]
    natural_observation_opportunities: tuple[str, ...]
    not_explicitly_demanded: tuple[str, ...]
    confounds: tuple[str, ...]
    observation_note: str

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "QuestionTheoryMetadata":
        if not isinstance(value, Mapping):
            raise SchemaError("question metadata must be an object")
        question_id = value.get("question_id")
        if question_id not in QUESTION_IDS:
            raise ValidationError("question metadata has an invalid question_id")

        def strings(name: str) -> tuple[str, ...]:
            raw = value.get(name, ())
            if isinstance(raw, (str, bytes)) or not isinstance(raw, list):
                raise SchemaError(f"question metadata {name} must be a list")
            if any(not isinstance(item, str) or not item.strip() for item in raw):
                raise SchemaError(f"question metadata {name} must contain strings")
            return tuple(raw)

        note = value.get("observation_note", "")
        if not isinstance(note, str) or not note.strip():
            raise SchemaError("question metadata observation_note must not be empty")
        return cls(
            question_id=question_id,
            primary_elements=strings("primary_elements"),
            element_content=strings("element_content"),
            explicit_demands=strings("explicit_demands"),
            natural_observation_opportunities=strings("natural_observation_opportunities"),
            not_explicitly_demanded=strings("not_explicitly_demanded"),
            confounds=strings("confounds"),
            observation_note=note.strip(),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "question_id": self.question_id,
            "primary_elements": list(self.primary_elements),
            "element_content": list(self.element_content),
            "explicit_demands": list(self.explicit_demands),
            "natural_observation_opportunities": list(self.natural_observation_opportunities),
            "not_explicitly_demanded": list(self.not_explicitly_demanded),
            "confounds": list(self.confounds),
            "observation_note": self.observation_note,
        }


@dataclass(frozen=True, slots=True)
class TheoryMetadataRegistry:
    registry_id: str
    version: str
    status: str
    question_bank_version: str
    question_bank_sha256: str
    parameter_definitions: Mapping[str, str]
    questions: Mapping[str, QuestionTheoryMetadata]
    digest: str

    @classmethod
    def from_dict(cls, value: Mapping[str, Any], *, question_bank: QuestionBank | None = None) -> "TheoryMetadataRegistry":
        if not isinstance(value, Mapping):
            raise SchemaError("theory metadata registry must be an object")
        raw_questions = value.get("questions")
        if not isinstance(raw_questions, list):
            raise SchemaError("theory metadata questions must be a list")
        parsed = [QuestionTheoryMetadata.from_dict(item) for item in raw_questions]
        ids = [item.question_id for item in parsed]
        if tuple(ids) != QUESTION_IDS:
            raise ValidationError("theory metadata must contain q01-q24 exactly once in order")
        bank_version = value.get("question_bank_version")
        bank_digest = value.get("question_bank_sha256")
        if not isinstance(bank_version, str) or not isinstance(bank_digest, str):
            raise SchemaError("theory metadata question-bank identity is missing")
        if question_bank is not None:
            if question_bank.version != bank_version:
                raise ValidationError("theory metadata question-bank version mismatch")
            bank_path = Path(__file__).resolve().parents[1] / "data/question-banks/core_24q.v1.json"
            if bank_path.exists() and bank_version == QUESTIONNAIRE_VERSION:
                actual = hashlib.sha256(bank_path.read_bytes()).hexdigest()
            else:
                actual = hashlib.sha256(
                    json.dumps(question_bank.to_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
                ).hexdigest()
            if actual != bank_digest:
                raise ValidationError("theory metadata question-bank digest mismatch")
        canonical = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return cls(
            registry_id=value.get("registry_id"),
            version=value.get("version"),
            status=value.get("status", ""),
            question_bank_version=bank_version,
            question_bank_sha256=bank_digest,
            parameter_definitions=dict(value.get("parameter_definitions", {})),
            questions={item.question_id: item for item in parsed},
            digest=hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        )

    def question(self, question_id: str) -> QuestionTheoryMetadata:
        try:
            return self.questions[question_id]
        except KeyError as exc:
            raise ValidationError("question metadata is unavailable") from exc

    def to_dict(self) -> dict[str, Any]:
        return {
            "registry_id": self.registry_id,
            "version": self.version,
            "status": self.status,
            "question_bank_version": self.question_bank_version,
            "question_bank_sha256": self.question_bank_sha256,
            "parameter_definitions": dict(self.parameter_definitions),
            "questions": [self.questions[qid].to_dict() for qid in QUESTION_IDS],
        }


def load_theory_metadata(path: str | Path = DEFAULT_METADATA_PATH, *, question_bank: QuestionBank | None = None) -> TheoryMetadataRegistry:
    source = Path(path)
    try:
        value = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValidationError("theory metadata registry could not be loaded") from exc
    return TheoryMetadataRegistry.from_dict(value, question_bank=question_bank)


__all__ = ["DEFAULT_METADATA_PATH", "QuestionTheoryMetadata", "TheoryMetadataRegistry", "load_theory_metadata"]
