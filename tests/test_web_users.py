"""``/me`` profile/consent/self-report validation and the
``current_user``/``require_consented_user`` dependencies.

See ``.trellis/tasks/09-26-auth-and-users/prd.md`` AC3, AC5.
"""

from __future__ import annotations

import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from fastapi import Depends
from fastapi.testclient import TestClient

from socionics_agent import config
from socionics_agent.web import db as web_db
from socionics_agent.web.app import create_app
from socionics_agent.web.security import mask_contact, shifted_str
from socionics_agent.web.senders import LogCodeSender
from socionics_agent.web.settings import WebSettings
from socionics_agent.web.users import User, require_consented_user

_MISSING = object()
_CSRF = {"X-Requested-With": "soc-web"}


class _Env:
    """Temporarily set (or, with ``None``, unset) environment variables."""

    def __init__(self, **changes):
        self._changes = changes
        self._saved: dict[str, object] = {}

    def __enter__(self):
        self._saved = {key: os.environ.get(key, _MISSING) for key in self._changes}
        for key, value in self._changes.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        return self

    def __exit__(self, *exc_info):
        for key, value in self._saved.items():
            if value is _MISSING:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _settings(root: Path) -> WebSettings:
    web_dir = root / "web"
    return WebSettings(host="127.0.0.1", port=8000, web_dir=web_dir, db_path=web_dir / "app.sqlite3")


def _logged_in_client(root: Path, *, contact: str = "user@example.com"):
    sender = LogCodeSender()
    settings = _settings(root)
    app = create_app(settings, code_sender=sender)
    client = TestClient(app, raise_server_exceptions=True)
    client.post("/api/auth/code", json={"contact": contact}, headers=_CSRF)
    sent_contact, code = sender.sent[-1]
    client.post("/api/auth/verify", json={"contact": sent_contact, "code": code}, headers=_CSRF)
    return client, app, settings


class RequireConsentedUserTests(unittest.TestCase):
    """AC3."""

    def test_verify_without_consent_leaves_consent_required_true(self):
        with TemporaryDirectory() as root:
            sender = LogCodeSender()
            settings = _settings(Path(root))
            app = create_app(settings, code_sender=sender)
            client = TestClient(app, raise_server_exceptions=True)
            client.post("/api/auth/code", json={"contact": "noconsent@example.com"}, headers=_CSRF)
            contact, code = sender.sent[-1]

            verify_response = client.post(
                "/api/auth/verify", json={"contact": contact, "code": code}, headers=_CSRF
            )
            self.assertTrue(verify_response.json()["consent_required"])
            self.assertTrue(client.get("/api/me").json()["consent_required"])

    def test_require_consented_user_yields_403_until_consent_is_posted(self):
        with TemporaryDirectory() as root:
            client, app, _settings_obj = _logged_in_client(Path(root), contact="gated@example.com")

            @app.get("/__test/gated")
            async def _gated(user: User = Depends(require_consented_user)):
                return {"user_id": user.id}

            before = client.get("/__test/gated")
            self.assertEqual(before.status_code, 403)
            self.assertEqual(before.json()["error_code"], "consent_required")

            consent_response = client.post("/api/me/consent", json={"version": "v4"}, headers=_CSRF)
            self.assertEqual(consent_response.status_code, 200)
            self.assertFalse(consent_response.json()["consent_required"])

            after = client.get("/__test/gated")
            self.assertEqual(after.status_code, 200)

    def test_consent_with_the_wrong_version_does_not_satisfy_the_current_one(self):
        with TemporaryDirectory() as root:
            client, _app, _settings_obj = _logged_in_client(Path(root), contact="wrongversion@example.com")
            response = client.post("/api/me/consent", json={"version": "v0-old"}, headers=_CSRF)
            self.assertTrue(response.json()["consent_required"])
            self.assertTrue(client.get("/api/me").json()["consent_required"])


class ConsentV1ReconsentTests(unittest.TestCase):
    def test_user_who_consented_to_v1_must_reconsent_to_current_version(self):
        with TemporaryDirectory() as root:
            client, app, settings_obj = _logged_in_client(Path(root), contact="v1user@example.com")
            self.assertEqual(config.consent_version(), "v4")
            conn = web_db.connect(settings_obj.db_path)
            try:
                user_id = conn.execute("SELECT id FROM users").fetchone()["id"]
                conn.execute(
                    "INSERT INTO consents (user_id, version, scope, accepted_at) VALUES (?, 'v2', 'general', '2026-01-01T00:00:00Z')",
                    (user_id,),
                )
            finally:
                conn.close()
            self.assertTrue(client.get("/api/me").json()["consent_required"])
            self.assertFalse(client.post("/api/me/consent", json={"version": "v4"}, headers=_CSRF).json()["consent_required"])


class ProfileValidationTests(unittest.TestCase):
    """AC5."""

    def test_invalid_age_band_is_422(self):
        with TemporaryDirectory() as root:
            client, _app, _settings_obj = _logged_in_client(Path(root))
            response = client.put("/api/me/profile", json={"age_band": "ancient"}, headers=_CSRF)
            self.assertEqual(response.status_code, 422)

    def test_invalid_gender_is_422(self):
        with TemporaryDirectory() as root:
            client, _app, _settings_obj = _logged_in_client(Path(root))
            response = client.put("/api/me/profile", json={"gender": "unknown"}, headers=_CSRF)
            self.assertEqual(response.status_code, 422)

    def test_occupation_over_100_chars_is_422(self):
        with TemporaryDirectory() as root:
            client, _app, _settings_obj = _logged_in_client(Path(root))
            response = client.put("/api/me/profile", json={"occupation": "x" * 101}, headers=_CSRF)
            self.assertEqual(response.status_code, 422)

    def test_region_over_100_chars_is_422(self):
        with TemporaryDirectory() as root:
            client, _app, _settings_obj = _logged_in_client(Path(root))
            response = client.put("/api/me/profile", json={"region": "x" * 101}, headers=_CSRF)
            self.assertEqual(response.status_code, 422)

    def test_valid_profile_round_trips_through_get_me(self):
        with TemporaryDirectory() as root:
            client, _app, _settings_obj = _logged_in_client(Path(root))
            payload = {
                "age_band": "25_34",
                "gender": "prefer_not",
                "occupation": "工程师",
                "region": "上海",
            }
            put_response = client.put("/api/me/profile", json=payload, headers=_CSRF)
            self.assertEqual(put_response.status_code, 200)

            me_profile = client.get("/api/me").json()["profile"]
            self.assertEqual(me_profile, payload)

    def test_all_profile_fields_are_optional(self):
        with TemporaryDirectory() as root:
            client, _app, _settings_obj = _logged_in_client(Path(root))
            response = client.put("/api/me/profile", json={}, headers=_CSRF)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(
                response.json(), {"age_band": None, "gender": None, "occupation": None, "region": None}
            )


class SelfReportValidationTests(unittest.TestCase):
    """AC5."""

    def test_invalid_claimed_type_is_422(self):
        with TemporaryDirectory() as root:
            client, _app, _settings_obj = _logged_in_client(Path(root))
            response = client.post(
                "/api/me/self-report",
                json={"claimed_type": "ZZZ", "source_kind": "self"},
                headers=_CSRF,
            )
            self.assertEqual(response.status_code, 422)

    def test_invalid_source_kind_is_422(self):
        with TemporaryDirectory() as root:
            client, _app, _settings_obj = _logged_in_client(Path(root))
            response = client.post(
                "/api/me/self-report",
                json={"source_kind": "stranger"},
                headers=_CSRF,
            )
            self.assertEqual(response.status_code, 422)

    def test_note_over_500_chars_is_422(self):
        with TemporaryDirectory() as root:
            client, _app, _settings_obj = _logged_in_client(Path(root))
            response = client.post(
                "/api/me/self-report",
                json={"source_kind": "self", "note": "x" * 501},
                headers=_CSRF,
            )
            self.assertEqual(response.status_code, 422)

    def test_valid_self_report_round_trips_through_get_me(self):
        with TemporaryDirectory() as root:
            client, _app, _settings_obj = _logged_in_client(Path(root))
            response = client.post(
                "/api/me/self-report",
                json={"claimed_type": "ILE", "source_kind": "self", "note": "自评"},
                headers=_CSRF,
            )
            self.assertEqual(response.status_code, 200)

            reports = client.get("/api/me").json()["self_reports"]
            self.assertEqual(len(reports), 1)
            self.assertEqual(reports[0]["claimed_type"], "ILE")
            self.assertEqual(reports[0]["source_kind"], "self")
            self.assertEqual(reports[0]["note"], "自评")

    def test_only_the_newest_report_per_source_kind_is_shown(self):
        with TemporaryDirectory() as root:
            client, _app, _settings_obj = _logged_in_client(Path(root))
            client.post(
                "/api/me/self-report",
                json={"claimed_type": "ILE", "source_kind": "self"},
                headers=_CSRF,
            )
            client.post(
                "/api/me/self-report",
                json={"claimed_type": "LII", "source_kind": "self"},
                headers=_CSRF,
            )
            client.post(
                "/api/me/self-report",
                json={"claimed_type": "SEI", "source_kind": "typist"},
                headers=_CSRF,
            )

            reports = {r["source_kind"]: r["claimed_type"] for r in client.get("/api/me").json()["self_reports"]}
            self.assertEqual(reports, {"self": "LII", "typist": "SEI"})

    def test_claimed_type_is_optional(self):
        with TemporaryDirectory() as root:
            client, _app, _settings_obj = _logged_in_client(Path(root))
            response = client.post(
                "/api/me/self-report", json={"source_kind": "group"}, headers=_CSRF
            )
            self.assertEqual(response.status_code, 200)
            reports = client.get("/api/me").json()["self_reports"]
            self.assertIsNone(reports[0]["claimed_type"])


class CurrentUserEdgeCaseTests(unittest.TestCase):
    def test_unknown_cookie_value_is_401(self):
        with TemporaryDirectory() as root:
            client, _app, _settings_obj = _logged_in_client(Path(root))
            # Clear first: newer HTTP clients keep the login cookie (domain-scoped) beside a bare one.
            client.cookies.clear()
            client.cookies.set("soc_session", "not-a-real-token")
            response = client.get("/api/me")
            self.assertEqual(response.status_code, 401)

    def test_session_past_its_expiry_is_401(self):
        with TemporaryDirectory() as root:
            client, _app, settings = _logged_in_client(Path(root))
            conn = web_db.connect(settings.db_path)
            conn.execute("UPDATE login_sessions SET expires_at = ?", (shifted_str(-1),))
            conn.close()

            response = client.get("/api/me")
            self.assertEqual(response.status_code, 401)


class SlidingSessionRefreshTests(unittest.TestCase):
    def test_a_session_past_its_half_life_is_refreshed(self):
        with _Env(SOCIONICS_SESSION_DAYS="10"):
            with TemporaryDirectory() as root:
                client, _app, settings = _logged_in_client(Path(root), contact="sliding@example.com")

                # Half of 10 days is 5 days; leaving only 1 day of the
                # window remaining must trigger a refresh back to the full
                # 10-day lifetime (R5).
                near_expiry = shifted_str(86400)
                conn = web_db.connect(settings.db_path)
                conn.execute("UPDATE login_sessions SET expires_at = ?", (near_expiry,))
                conn.close()

                response = client.get("/api/me")
                self.assertEqual(response.status_code, 200)
                self.assertIn("soc_session", response.cookies)

                conn = web_db.connect(settings.db_path)
                refreshed_row = conn.execute("SELECT expires_at FROM login_sessions").fetchone()
                conn.close()
                # Comfortably further out than the pre-refresh value: still
                # within a few seconds of "now + 10 days" once test overhead
                # is accounted for, and definitely past "now + 5 days".
                self.assertGreater(refreshed_row["expires_at"], shifted_str(5 * 86400))

    def test_a_fresh_session_is_not_refreshed(self):
        with _Env(SOCIONICS_SESSION_DAYS="10"):
            with TemporaryDirectory() as root:
                client, _app, settings = _logged_in_client(Path(root), contact="fresh@example.com")

                conn = web_db.connect(settings.db_path)
                original_row = conn.execute("SELECT expires_at FROM login_sessions").fetchone()
                conn.close()

                response = client.get("/api/me")
                self.assertEqual(response.status_code, 200)
                self.assertNotIn("soc_session", response.cookies)

                conn = web_db.connect(settings.db_path)
                unchanged_row = conn.execute("SELECT expires_at FROM login_sessions").fetchone()
                conn.close()
                self.assertEqual(original_row["expires_at"], unchanged_row["expires_at"])


class MaskContactTests(unittest.TestCase):
    def test_masks_the_local_part_keeping_the_domain(self):
        self.assertEqual(mask_contact("example@domain.com"), "ex***@domain.com")

    def test_short_local_part_still_masks(self):
        self.assertEqual(mask_contact("a@domain.com"), "a***@domain.com")

    def test_non_email_value_degrades_to_a_fixed_placeholder(self):
        self.assertEqual(mask_contact("not-an-email"), "***")


if __name__ == "__main__":
    unittest.main()
