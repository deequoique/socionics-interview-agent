"""Deterministic merge: 24Q + Augusta + contrast fragments -> the probe bank.

Reads the three fragment files produced by ``import_24q_probes.py``,
``translate_augusta_probes.py`` (or its hand-authored fallback), and
``draft_contrast_probes.py`` (or its hand-authored fallback), merges them in
a fixed order, and writes ``data/question-banks/probes.v0.1.json``. Calls
``probe_bank.load_probe_bank`` on its own output before exiting 0, so a
failing merge never leaves a broken file committed.

No network, no LLM call: this script only merges already-produced JSON.
"""

from __future__ import annotations

import os
# Evaluation data is Chinese; keep prompts/placeholders comparable with earlier runs.
# Run with SOCIONICS_LANGUAGE=en to evaluate the English path instead.
os.environ.setdefault("SOCIONICS_LANGUAGE", "zh")

import argparse
import json
from pathlib import Path

from socionics_agent.probe_bank import CONTRAST_KEYS, ProbeBank

_SOURCES_DIR = Path(__file__).resolve().parents[1] / "data" / "question-banks" / "sources"
_GENERATED_DIR = _SOURCES_DIR / "generated"

DEFAULT_24Q_FRAGMENT = _SOURCES_DIR / "24q.fragment.json"
DEFAULT_AUGUSTA_FRAGMENT = _GENERATED_DIR / "augusta_scs_2016.translated.json"
DEFAULT_CONTRAST_FRAGMENT = _GENERATED_DIR / "contrast_drafted.json"
DEFAULT_OUTPUT_PATH = Path(__file__).resolve().parents[1] / "data" / "question-banks" / "probes.v0.1.json"


def _load_fragments(path: Path) -> list[dict]:
    fragments = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(fragments, list):
        raise ValueError(f"{path} must contain a JSON array of probe items")
    return fragments


def build_bank(
    *,
    core_24q_path: Path = DEFAULT_24Q_FRAGMENT,
    augusta_path: Path = DEFAULT_AUGUSTA_FRAGMENT,
    contrast_path: Path = DEFAULT_CONTRAST_FRAGMENT,
) -> dict:
    items = (
        _load_fragments(core_24q_path)
        + _load_fragments(augusta_path)
        + _load_fragments(contrast_path)
    )
    return {
        "registry_id": "probe_bank",
        "version": "probes.v0.1",
        "status": "mixed_review",
        "language": "zh-CN",
        "contrast_keys": list(CONTRAST_KEYS),
        "items": items,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--core-24q", type=Path, default=DEFAULT_24Q_FRAGMENT)
    parser.add_argument("--augusta", type=Path, default=DEFAULT_AUGUSTA_FRAGMENT)
    parser.add_argument("--contrast", type=Path, default=DEFAULT_CONTRAST_FRAGMENT)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT_PATH)
    args = parser.parse_args()

    payload = build_bank(core_24q_path=args.core_24q, augusta_path=args.augusta, contrast_path=args.contrast)
    ProbeBank.from_dict(payload)  # validate before writing anything

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )

    # Re-load from disk to prove the written file is itself valid, matching
    # the "never leaves a broken file committed" contract.
    from socionics_agent.probe_bank import load_probe_bank

    reloaded = load_probe_bank(args.output, expected_digest=None)
    print(f"wrote {len(reloaded.items)} items -> {args.output}")
    print(f"digest: {reloaded.digest}")


if __name__ == "__main__":
    main()
