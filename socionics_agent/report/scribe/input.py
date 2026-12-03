"""The scribe's input: verdict, minority, key reasons and the position-change log.

No raw document text: quotes are the already verified ones from the verdict's
reasons. Panelists appear by label only, never by vendor.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from ..reasons import Reason
from ..sampling import Verdict
from ..type_display import get_display

__all__ = ["MAX_CLAIMS_PER_PANELIST", "build_scribe_input", "panel_refs"]

MAX_CLAIMS_PER_PANELIST = 3


def _because(change: Mapping[str, Any]) -> str | None:
    because = change.get("because") or {}
    return because.get("reason_ref") or because.get("quote")


def build_scribe_input(
    verdict: Verdict,
    reasons: Sequence[Reason],
    *,
    agreement: str | None = None,
    minority: Mapping[str, Any] | None = None,
    changes: Sequence[Mapping[str, Any]] = (),
    final: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """``agreement``/``minority``/``changes``/``final`` come from the panel
    outcome; on the single-model path they are left empty."""

    claims = [
        {"ref": reason["id"], "claim_zh": reason["claim_zh"]}
        for label in sorted(final or {})
        for reason in (final or {})[label]["reasons"][:MAX_CLAIMS_PER_PANELIST]
        if "id" in reason
    ]
    return {
        "verdict": {
            "kind": verdict.kind,
            "type": verdict.type_code,
            "name_zh": get_display(verdict.type_code).name_zh if verdict.type_code else None,
            "probability": verdict.share,
            "agreement": agreement,
        },
        "minority": (
            {
                "type": minority["type"],
                "reasons": [dict(item) for item in minority.get("reasons", ())],
            }
            if minority
            else None
        ),
        "reasons": [
            {"claim_zh": reason.claim_zh, "quotes": [quote.text for quote in reason.quotes]} for reason in reasons
        ],
        "changes": [
            {
                "label": change["label"],
                "round": change["round"],
                "from": change["from"],
                "to": change["to"],
                "because": _because(change),
            }
            for change in changes
        ],
        "panel_theory_claims": claims,
    }


def panel_refs(scribe_input: Mapping[str, Any]) -> set[str]:
    """The reason refs the panel's theory claims use, i.e. what the scribe may legitimately cite."""
    return {claim["ref"] for claim in scribe_input.get("panel_theory_claims", ())}
