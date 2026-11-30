"""Report generation through the review panel (11-27-review-panel chunk 4)."""

from __future__ import annotations

import json
import re
import unittest

from socionics_agent.report import builder
from socionics_agent.report.document_typer import DeterministicDocumentTyper
from socionics_agent.report.panel.fake import ABSTAIN, FakePanelist
from socionics_agent.report.panel.protocol import FALLBACK_TOO_FEW_VALID
from tests.test_questionnaire_parse import answer_for, questionnaire_text
from tests.test_web_reports import (
    _CSRF, _ReportsTestCase, _finish_and_wait_completed, _run_directory, _valid_response, _wait_until, _db_blob,
)

QUOTE = "这是第1题的回答"
CLAIM = "面板独有的判断依据句子"


def _top3(top1, p=0.6):
    others = [t for t in ("EII", "SEE", "LSI") if t != top1][:2]
    return [{"type": top1, "probability": p}, {"type": others[0], "probability": 0.2}, {"type": others[1], "probability": 0.1}]


def _r0(top1):
    return {"top3": _top3(top1), "reasons": [{"type": top1, "claim_zh": CLAIM, "quotes": [answer_for("q01")]}], "notes_zh": ""}


def _keep(top1):
    return {"decision": "keep", "top3": _top3(top1), "changed_because": {"reason_ref": None, "quote": None},
            "rebuttals": [], "reasons": [{"type": top1, "claim_zh": CLAIM, "quotes": [answer_for("q01")]}]}


def _change_to(top1):
    def build(prompt):
        ref = re.search(r"\[([ABC]-r0-1)\]", prompt.split("评审", 2)[2]).group(1)
        return {**_keep(top1), "decision": "change", "changed_because": {"reason_ref": ref, "quote": None}}
    return build


def _two_one_panel():
    return [
        FakePanelist("gpt", "gpt-6.1-sol", [_r0("ILE"), _keep("ILE")]),
        FakePanelist("claude", "claude-sonnet-4-6", [_r0("ILE"), _keep("ILE")]),
        FakePanelist("gemini", "gemini-3.8-flash", [_r0("LII"), _change_to("ILE")]),
    ]


class PanelReportTests(_ReportsTestCase):
    def _complete(self, contact, **kwargs):
        app, client, sender, settings = self._app_and_client(contact=contact, **kwargs)
        run_id = client.post("/api/runs", data={"import_text": questionnaire_text()}, headers=_CSRF).json()["run_id"]
        _finish_and_wait_completed(client, run_id)
        self.assertTrue(_wait_until(lambda: client.get(f"/api/runs/{run_id}/report").status_code == 200, timeout=10.0))
        return client, run_id, settings

    def test_two_one_panel_with_change_and_files(self):
        client, run_id, settings = self._complete("panel1@example.com", document_typer=None, panelists=_two_one_panel())
        report = client.get(f"/api/runs/{run_id}/report").json()
        panel = report["panel"]
        self.assertEqual(report["verdict"]["type_code"], "ILE")
        self.assertEqual(report["verdict"]["kind"], "judged")
        self.assertEqual((panel["path"], panel["agreement"], panel["fallback_reason"]), ("panel", "3-0", None))
        self.assertEqual(len(panel["changes"]), 1)
        self.assertEqual(panel["changes"][0]["from"], "LII")
        self.assertEqual(len(panel["rounds"]), 2)
        self.assertEqual({v["vendor"] for v in panel["labels"].values()}, {"gpt", "claude", "gemini"})
        self.assertEqual(report["reasons"][0]["claim_zh"], CLAIM)

        directory = _run_directory(run_id)
        self.assertEqual(oct((directory / "panel.json").stat().st_mode & 0o777), "0o600")
        data = json.loads((directory / "panel.json").read_text(encoding="utf-8"))
        self.assertEqual(data["path"], "panel")
        blob = _db_blob(settings)
        self.assertNotIn(CLAIM.encode("utf-8"), blob)
        self.assertNotIn(answer_for("q01").encode("utf-8"), blob)
        row = settings and client.get("/api/runs").json()["runs"][0]["report"]
        self.assertEqual((row["status"], row["type_code"]), ("ready", "ILE"))

    def test_persistent_two_one_records_minority(self):
        panel = [
            FakePanelist("gpt", "m1", [_r0("ILE"), _keep("ILE"), _keep("ILE")]),
            FakePanelist("claude", "m2", [_r0("ILE"), _keep("ILE"), _keep("ILE")]),
            FakePanelist("gemini", "m3", [_r0("LII"), _keep("LII"), _keep("LII")]),
        ]
        client, run_id, _ = self._complete("panel2@example.com", document_typer=None, panelists=panel)
        card = client.get(f"/api/runs/{run_id}/report").json()["panel"]
        self.assertEqual(card["agreement"], "2-1")
        self.assertEqual(card["minority"]["type"], "LII")

    def test_single_panelist_falls_back_to_single_model_vote(self):
        typer = DeterministicDocumentTyper(function=lambda request: _valid_response(top_type="LII"))
        client, run_id, _ = self._complete(
            "panel3@example.com", document_typer=typer, panelists=[FakePanelist("gpt", "m1", [_r0("ILE")])],
        )
        report = client.get(f"/api/runs/{run_id}/report").json()
        self.assertEqual(report["panel"]["path"], "single_model_vote")
        self.assertEqual(report["panel"]["fallback_reason"], "fewer_than_two_panelists_configured")
        self.assertEqual(report["verdict"]["type_code"], "LII")

    def test_two_abstaining_panelists_fall_back_and_record_reason(self):
        typer = DeterministicDocumentTyper(function=lambda request: _valid_response(top_type="LII"))
        panel = [FakePanelist("gpt", "m1", [_r0("ILE")]), FakePanelist("claude", "m2", [ABSTAIN]),
                 FakePanelist("gemini", "m3", [ABSTAIN])]
        client, run_id, _ = self._complete("panel4@example.com", document_typer=typer, panelists=panel)
        report = client.get(f"/api/runs/{run_id}/report").json()
        self.assertEqual(report["panel"]["fallback_reason"], FALLBACK_TOO_FEW_VALID)
        self.assertEqual(report["panel"]["path"], "single_model_vote")
        self.assertTrue((_run_directory(run_id) / "panel.json").exists())

    def test_injected_typer_alone_disables_panel(self):
        typer = DeterministicDocumentTyper(function=lambda request: _valid_response())
        client, run_id, _ = self._complete("panel5@example.com", document_typer=typer)
        self.assertIsNone(client.get(f"/api/runs/{run_id}/report").json()["panel"])
        self.assertFalse((_run_directory(run_id) / "panel.json").exists())


class CardCompatibilityTests(unittest.TestCase):
    def test_v1_card_still_loads(self):
        v1 = {
            "schema_version": "report-card.v1", "run_id": "r", "generated_at": "t",
            "verdict": {"kind": "undecided", "type_code": None, "share": None},
            "provenance": {"document_digest": "d", "context_digest": "c", "model": "m", "contract": "x"},
        }
        card = builder.ReportCard.from_dict(v1)
        self.assertIsNone(card.panel)
        self.assertEqual(card.to_dict()["schema_version"], "report-card.v2")
        with self.assertRaises(ValueError):
            builder.ReportCard.from_dict({**v1, "schema_version": "report-card.v0"})


if __name__ == "__main__":
    unittest.main()
