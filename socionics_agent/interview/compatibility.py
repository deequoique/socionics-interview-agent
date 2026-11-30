"""Recover older incomplete confirmation queues without approving any facts."""

from dataclasses import replace

from .models import InterviewState
from .progress import EventDraft


def recover_incomplete_candidates(state: InterviewState) -> InterviewState:
    progress = state.progress
    active_ids = set(state.pending_candidate_ids)
    suspended_ids = set(progress.suspended_candidate_ids)
    incomplete = tuple(candidate for candidate in state.candidates
                       if candidate.candidate_id in active_ids | suspended_ids
                       and candidate.candidate_kind == "event_fact" and candidate.missing_fields)
    if not incomplete:
        return state
    draft = progress.draft
    suspended = progress.suspended_drafts
    for candidate in incomplete:
        recovered = EventDraft.from_candidate(candidate)
        if draft is None and candidate.candidate_id in active_ids:
            draft = recovered
        else:
            suspended += (recovered,)
    removed = {candidate.candidate_id for candidate in incomplete}
    pending = tuple(cid for cid in state.pending_candidate_ids if cid not in removed)
    progress = replace(progress, draft=draft, suspended_drafts=suspended, confirmation=None,
                       requested_field=draft.missing_fields[0] if draft is not None else None,
                       suspended_candidate_ids=tuple(cid for cid in progress.suspended_candidate_ids if cid not in removed))
    status = "awaiting_narrative" if state.status == "awaiting_confirmation" and not pending else state.status
    return replace(state, pending_candidate_ids=pending, progress=progress, status=status)
