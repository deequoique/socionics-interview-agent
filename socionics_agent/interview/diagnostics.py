"""Content-free operational measurements, separate from private dialogue."""

from contextlib import contextmanager
import logging
from time import perf_counter


logger = logging.getLogger("socionics_agent.interview.diagnostics")


def observe(stage: str, reason: str, *, attempts: int = 0, elapsed_ms: float = 0) -> None:
    # Only application-owned codes and numeric measurements belong here.
    try:
        # ``extra`` attaches the same values as named attributes on the record
        # (record.stage / record.reason / record.attempts / record.elapsed_ms) so
        # a formatter can read them by name instead of unpacking ``record.args``
        # positionally. The message format string itself is left unchanged so
        # anything asserting on the rendered "interview_stage stage=... " text
        # (e.g. tests using ``assertLogs``) keeps working.
        logger.info("interview_stage stage=%s reason=%s attempts=%d elapsed_ms=%.3f",
                    stage, reason, attempts, elapsed_ms,
                    extra={"stage": stage, "reason": reason, "attempts": attempts, "elapsed_ms": elapsed_ms})
    except Exception:
        # Observability must never change conversational or ledger behavior.
        pass


@contextmanager
def measured(stage: str):
    started = perf_counter()
    outcome = "ok"
    try:
        yield
    except Exception:
        outcome = "failed"
        raise
    finally:
        observe(stage, outcome, attempts=1, elapsed_ms=(perf_counter() - started) * 1000)
