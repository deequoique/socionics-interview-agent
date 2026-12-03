"""The submission zip builder: stages from git, drops excluded paths, refuses leaks."""

from __future__ import annotations

import importlib.util
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

_SPEC = importlib.util.spec_from_file_location(
    "build_submission", Path(__file__).resolve().parents[1] / "scripts" / "build_submission.py")
build_submission = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(build_submission)

FAKE_KEY = "sk-" + "a1B2c3D4" * 5
LOCAL_SECRET = "local-secret-value-98765"


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


class _RepoCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "repo"
        self.root.mkdir()
        _git(self.root, "init", "-q")
        self.addCleanup(self._tmp.cleanup)

    def write(self, name: str, text: str = "x\n", *, track: bool = True) -> None:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        if track:
            _git(self.root, "add", "-f", name)

    def basic(self) -> None:
        self.write("README.md")
        self.write("socionics_agent/a.py")
        self.write("requirements.lock.txt", track=False)
        self.write("notebooks/CA6123_demo.ipynb", "{}", track=False)


class ExclusionTests(unittest.TestCase):
    def test_excluded_and_kept_paths(self):
        excluded = [
            "data/normalized/a.json", "data/calibration/x/y.json", "data/web/app.sqlite3", "data/runs/r.json",
            "data/sessions/s.json", "data/local/l.json", "data/checkpoints/a", "data/checkpoints-iee-run2/a",
            ".env", ".env.local", ".venv/bin/python", ".claude/settings.json", ".cursor/x", ".codex/x", ".agents/x",
            ".trellis/workspace/me/journal.md", "pkg/__pycache__/m.pyc", "data/question-banks/sources/page.html",
            ".trellis/tasks/x/prd.md", ".trellis/scripts/task.py", "docs/course-plan.zh.md",
            "docs/video-script.zh.md", "docs/project-overview.zh.md",
        ]
        for path in excluded:
            self.assertTrue(build_submission.is_excluded(path), path)
        for path in [".env.example", "data/question-banks/probes.v0.1.json", "data/demo/persona-1-hiker.json",
                     ".trellis/spec/backend/locale.md", "docs/a.md", "docs/theory/quadra-language-reference.md"]:
            self.assertFalse(build_submission.is_excluded(path), path)

    def test_internal_and_historical_docs_are_excluded_but_graded_docs_stay(self):
        for path in ["AGENTS.md", "docs/video-deck-review.zh.md", "docs/video-assets/deck.pptx",
                     "docs/architecture/flow.md", "docs/diagrams/flow.svg",
                     "docs/fact-interview-evaluation.md"]:
            self.assertTrue(build_submission.is_excluded(path), path)
        for path in ["README.md", "SUBMISSION.md", "docs/README.md", "docs/results/summary.md",
                     "docs/legacy/pilot-runtime-readme.md"]:
            self.assertFalse(build_submission.is_excluded(path), path)


class BuildTests(_RepoCase):
    def test_clean_build_has_no_excluded_prefix_and_ignores_untracked_data(self):
        self.basic()
        self.write(".env.example", "OPENAI_API_KEY=\n")
        self.write("data/normalized/private.json")
        self.write("data/question-banks/sources/page.html")
        self.write("data/question-banks/items.json")
        self.write("data/local/untracked.txt", track=False)  # never staged: not in git
        self.write("stray.txt", "not tracked\n", track=False)
        out = Path(self._tmp.name) / "out"
        target = build_submission.build(self.root, "07", out)
        self.assertEqual(target.name, "07_CA6123_code.zip")
        names = [n.split("/", 1)[1] for n in zipfile.ZipFile(target).namelist()]
        self.assertIn("requirements.lock.txt", names)
        self.assertIn("notebooks/CA6123_demo.ipynb", names)
        self.assertIn(".env.example", names)
        self.assertIn("data/question-banks/items.json", names)
        self.assertNotIn("stray.txt", names)
        self.assertTrue(all(not build_submission.is_excluded(n) for n in names), names)

    def test_refuses_a_staged_excluded_path(self):
        with self.assertRaises(build_submission.BuildRefused):
            build_submission.check_paths(["README.md", "data/normalized/x.json"])

    def test_refuses_secret_looking_key(self):
        self.basic()
        self.write("notes.md", f"key = {FAKE_KEY}\n")
        out = Path(self._tmp.name) / "out"
        with self.assertRaises(build_submission.BuildRefused) as caught:
            build_submission.build(self.root, "07", out)
        self.assertNotIn(FAKE_KEY, str(caught.exception))
        self.assertFalse(list(out.glob("*.zip")))

    def test_refuses_value_from_local_env_without_printing_it(self):
        self.basic()
        self.write("notes.md", f"token {LOCAL_SECRET}\n")
        self.write(".env", f"SOCIONICS_WEB_SECRET={LOCAL_SECRET}\n", track=False)
        out = Path(self._tmp.name) / "out"
        with self.assertRaises(build_submission.BuildRefused) as caught:
            build_submission.build(self.root, "07", out)
        self.assertNotIn(LOCAL_SECRET, str(caught.exception))

    def test_short_placeholder_keys_are_not_flagged(self):
        self.basic()
        self.write("tests/t.py", 'KEY = "sk-super-secret-value"\n')
        target = build_submission.build(self.root, "07", Path(self._tmp.name) / "out")
        self.assertTrue(target.exists())

    def test_missing_extra_is_refused(self):
        self.write("README.md")
        with self.assertRaises(build_submission.BuildRefused):
            build_submission.build(self.root, "07", Path(self._tmp.name) / "out")


if __name__ == "__main__":
    unittest.main()
