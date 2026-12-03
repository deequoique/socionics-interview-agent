#!/usr/bin/env python3
"""Build ``<group>_CA6123_code.zip`` from tracked files only.

Staging comes from ``git ls-files`` (never a directory walk), so untracked
local data cannot slip in. The generated lock file and the executed notebook
are added when they are not tracked yet. Excluded paths are dropped, and the
build refuses to write anything if the staged list still contains an excluded
path or a staged file contains a secret-looking string (``sk-...`` keys, or the
value of a secret set in the local ``.env``; values are never printed).

Usage: python scripts/build_submission.py --group 07 [--out DIR]
"""

from __future__ import annotations

import os

os.environ.setdefault("SOCIONICS_LANGUAGE", "zh")

import argparse
import re
import subprocess
import sys
import zipfile
from pathlib import Path, PurePosixPath

REPO_ROOT = Path(__file__).resolve().parents[1]

# Generated deliverables that are added when ``git ls-files`` does not list them yet.
DEFAULT_EXTRAS = ("requirements.lock.txt", "notebooks/CA6123_demo.ipynb")

EXCLUDED_PREFIXES = (
    "data/normalized/", "data/calibration/", "data/web/", "data/runs/", "data/sessions/", "data/local/",
    ".venv/", ".claude/", ".cursor/", ".codex/", ".agents/",
    # Internal planning in Chinese (task PRDs, research notes, course plan, video script) is
    # not code and the course asks for English; only the English design specs ship.
    ".trellis/", "docs/course-plan.zh.md", "docs/project-overview.zh.md", "docs/video-script.zh.md",
    # Not for graders: AI-assistant instructions, an internal review of a teammate's draft, video assets,
    # and old architecture docs of the fact-gated runtime that do not describe the graded system.
    # docs/legacy/ ships: it documents the historical code that is still in the zip, and README links to it.
    "AGENTS.md", "docs/video-deck-review.zh.md", "docs/video-assets/",
    "docs/architecture/", "docs/diagrams/", "docs/fact-interview-evaluation.md",
)
# Kept despite the ".trellis/" prefix: the English code specs that SUBMISSION.md links to.
KEPT_PREFIXES = (".trellis/spec/",)
EXCLUDED_DIR_PARTS = ("__pycache__", ".pytest_cache", ".ipynb_checkpoints", ".git")
_CHECKPOINT_RE = re.compile(r"^data/checkpoints[^/]*/")
_RAW_SOURCE_RE = re.compile(r"^data/question-banks/sources/[^/]+\.html$")

# Real keys are long; short ``sk-...`` strings in the tests are obvious placeholders.
_KEY_RE = re.compile(r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_-]{32,}")
_SECRET_NAME_RE = re.compile(r"(KEY|SECRET|TOKEN|PASSWORD)", re.IGNORECASE)
_MIN_SECRET_LENGTH = 8


class BuildRefused(Exception):
    """The staged tree must not be published; the message names paths, never secret values."""


def is_excluded(path: str) -> bool:
    name = PurePosixPath(path).name
    if name == ".env.example":
        return False
    if name == ".env" or name.startswith(".env."):
        return True
    if any(part in EXCLUDED_DIR_PARTS for part in PurePosixPath(path).parts[:-1]):
        return True
    if name.endswith((".pyc", ".pyo")):
        return True
    if path.startswith(KEPT_PREFIXES):
        return False
    return path.startswith(EXCLUDED_PREFIXES) or bool(_CHECKPOINT_RE.match(path)) or bool(_RAW_SOURCE_RE.match(path))


def tracked_files(root: Path) -> list[str]:
    out = subprocess.run(["git", "ls-files", "-z"], cwd=root, check=True, capture_output=True).stdout
    return [item.decode("utf-8") for item in out.split(b"\0") if item]


def stage(root: Path, extras: tuple[str, ...] = DEFAULT_EXTRAS) -> list[str]:
    """Tracked files plus any missing extras, minus exclusions, in a stable order."""

    names = set(tracked_files(root))
    for extra in extras:
        if not (root / extra).is_file():
            raise BuildRefused(f"required file is missing: {extra}")
        names.add(extra)
    # A file deleted in the working tree but still listed by git cannot be zipped.
    return sorted(name for name in names if not is_excluded(name) and (root / name).is_file())


def check_paths(staged: list[str]) -> None:
    bad = [name for name in staged if is_excluded(name)]
    if bad:
        raise BuildRefused("excluded paths are staged: " + ", ".join(bad[:10]))


def local_secret_values(root: Path) -> list[str]:
    """Values of secret-looking keys set in the local ``.env`` (read, never printed)."""

    env_path = root / ".env"
    if not env_path.is_file():
        return []
    values = []
    for line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        name, _, value = stripped.partition("=")
        value = value.strip().strip("'\"")
        if _SECRET_NAME_RE.search(name) and len(value) >= _MIN_SECRET_LENGTH:
            values.append(value)
    return values


def scan_contents(root: Path, staged: list[str], secret_values: list[str]) -> None:
    hits = []
    for name in staged:
        try:
            text = (root / name).read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            continue  # binary file
        if _KEY_RE.search(text) or any(value in text for value in secret_values):
            hits.append(name)
    if hits:
        raise BuildRefused("secret-looking content in: " + ", ".join(hits[:10]))


def build(root: Path, group: str, out_dir: Path, extras: tuple[str, ...] = DEFAULT_EXTRAS) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", group):
        raise BuildRefused("group must be letters, digits, '-' or '_'")
    staged = stage(root, extras)
    check_paths(staged)
    scan_contents(root, staged, local_secret_values(root))
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"{group}_CA6123_code.zip"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in staged:
            archive.write(root / name, f"{group}_CA6123_code/{name}")
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--group", required=True, help="group number, used in the zip name")
    parser.add_argument("--out", type=Path, default=Path("."), help="output directory (default: current)")
    parser.add_argument("--extra", action="append", default=[],
                        help="also add this untracked file (for rehearsal before committing); same checks apply")
    args = parser.parse_args(argv)
    try:
        target = build(REPO_ROOT, args.group, args.out, DEFAULT_EXTRAS + tuple(args.extra))
    except BuildRefused as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    print(f"wrote {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
