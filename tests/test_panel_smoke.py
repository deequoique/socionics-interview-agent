import contextlib
import importlib.util
import io
import unittest
from pathlib import Path

_PATH = Path(__file__).resolve().parents[1] / "scripts" / "panel_smoke.py"
_spec = importlib.util.spec_from_file_location("panel_smoke", _PATH)
panel_smoke = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(panel_smoke)


def _run(argv, **kwargs):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = panel_smoke.main(argv, **kwargs)
    return code, out.getvalue()


class PanelSmokeTests(unittest.TestCase):
    def test_fake_mode_reports_each_slot_and_succeeds_with_two_valid(self):
        code, out = _run(["--fake"])
        self.assertEqual(code, 0)
        self.assertIn("gpt", out)
        self.assertIn("abstained (scripted_abstain)", out)
        self.assertIn("2/3 slots validated", out)

    def test_fewer_than_two_valid_exits_nonzero(self):
        good = panel_smoke._fake_panelists()
        only_one = [good[0], good[2]]
        code, out = _run([], panelists=only_one)
        self.assertEqual(code, 1)
        self.assertIn("1/2 slots validated", out)


if __name__ == "__main__":
    unittest.main()
