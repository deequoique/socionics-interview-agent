"""Fetch and cache the Augusta SCS questionnaire page (deterministic, one-time).

Writes ``data/question-banks/sources/augusta_scs_2016.html``. A second run is
a no-op unless ``--refresh`` is passed, so this script is safe to call from
setup instructions without re-hitting the network every time.

This script never runs from tests or CI; it is a manual, human-invoked step
(see ``09-19-probe-bank/implement.md`` step 6).
"""

from __future__ import annotations

import argparse
from pathlib import Path
import urllib.request

SOURCE_URL = "https://augustaproject.wordpress.com/questionnaire/"
DEFAULT_OUTPUT = (
    Path(__file__).resolve().parents[1]
    / "data"
    / "question-banks"
    / "sources"
    / "augusta_scs_2016.html"
)
_USER_AGENT = "Mozilla/5.0 (compatible; socionics-agent-probe-bank/1.0)"


def fetch(url: str = SOURCE_URL, *, output: Path = DEFAULT_OUTPUT, refresh: bool = False) -> Path:
    if output.exists() and not refresh:
        return output
    request = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310 - fixed https URL
        raw = response.read()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(raw)
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--refresh", action="store_true", help="re-fetch even if the cache exists")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--url", default=SOURCE_URL)
    args = parser.parse_args()
    path = fetch(args.url, output=args.output, refresh=args.refresh)
    print(f"cached: {path} ({path.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
