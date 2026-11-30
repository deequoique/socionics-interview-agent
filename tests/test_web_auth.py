"""Verification-code login: request/verify/logout, rate limits, CSRF,
cookies, and the no-plaintext-in-storage privacy guarantee.

See ``.trellis/tasks/09-26-auth-and-users/prd.md`` AC1, AC2, AC4, AC6, AC7.
"""

from __future__ import annotations

import email
import email.policy
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from socionics_agent.web import db as web_db
from socionics_agent.web import texts
from socionics_agent.web.app import create_app
from socionics_agent.web.security import shifted_str
from socionics_agent.web.senders import LogCodeSender, SmtpCodeSender
from socionics_agent.web.settings import WebSettings

_CSRF = {"X-Requested-With": "soc-web"}


def _settings(root: Path) -> WebSettings:
    web_dir = root / "web"
    return WebSettings(host="127.0.0.1", port=8000, web_dir=web_dir, db_path=web_dir / "app.sqlite3")


def _client(root: Path, *, client_ip: tuple[str, int] = ("testclient", 50000)):
    sender = LogCodeSender()
    settings = _settings(root)
    app = create_app(settings, code_sender=sender)
    test_client = TestClient(app, raise_server_exceptions=True, client=client_ip)
    return test_client, sender, settings


def _seed_auth_code(settings: WebSettings, *, contact: str, created_at: str, request_ip: str = "seed") -> None:
    conn = web_db.connect(settings.db_path)
    try:
        conn.execute(
            """
            INSERT INTO auth_codes
                (contact_kind, contact_value, code_hash, created_at, expires_at, attempts, request_ip)
            VALUES ('email', ?, 'unused-hash', ?, ?, 0, ?)
            """,
            (contact, created_at, shifted_str(600), request_ip),
        )
    finally:
        conn.close()


class RequestVerifyFlowTests(unittest.TestCase):
    """AC1."""

    def test_full_flow_request_verify_cookie_me(self):
        with TemporaryDirectory() as root:
            client, sender, _settings_obj = _client(Path(root))

            request_response = client.post(
                "/api/auth/code", json={"contact": "flow@example.com"}, headers=_CSRF
            )
            self.assertEqual(request_response.status_code, 204)
            self.assertEqual(len(sender.sent), 1)
            contact, code = sender.sent[0]
            self.assertEqual(contact, "flow@example.com")

            verify_response = client.post(
                "/api/auth/verify",
                json={"contact": contact, "code": code, "consent_version": "v4"},
                headers=_CSRF,
            )
            self.assertEqual(verify_response.status_code, 200)
            body = verify_response.json()
            self.assertTrue(body["is_new"])
            self.assertFalse(body["consent_required"])
            self.assertIn("soc_session", client.cookies)

            me_response = client.get("/api/me")
            self.assertEqual(me_response.status_code, 200)
            me_body = me_response.json()
            self.assertFalse(me_body["consent_required"])
            self.assertEqual(me_body["contact_masked"], "fl***@example.com")

    def test_second_login_for_the_same_contact_is_not_a_new_user(self):
        with TemporaryDirectory() as root:
            client, sender, settings = _client(Path(root))
            client.post("/api/auth/code", json={"contact": "twice@example.com"}, headers=_CSRF)
            contact, code = sender.sent[-1]
            client.post("/api/auth/verify", json={"contact": contact, "code": code}, headers=_CSRF)
            client.post("/api/auth/logout", headers=_CSRF)

            # Push the first request's row outside the 60s window (a real
            # second login minutes later) without waiting in the test.
            conn = web_db.connect(settings.db_path)
            conn.execute(
                "UPDATE auth_codes SET created_at = ? WHERE contact_value = ?",
                (shifted_str(-120), contact),
            )
            conn.close()

            client.post("/api/auth/code", json={"contact": "twice@example.com"}, headers=_CSRF)
            contact, code = sender.sent[-1]
            second = client.post("/api/auth/verify", json={"contact": contact, "code": code}, headers=_CSRF)
            self.assertEqual(second.status_code, 200)
            self.assertFalse(second.json()["is_new"])


class ContactValidationTests(unittest.TestCase):
    def test_phone_like_contact_is_unsupported(self):
        with TemporaryDirectory() as root:
            client, _sender, _settings_obj = _client(Path(root))
            response = client.post("/api/auth/code", json={"contact": "+1 555-123-4567"}, headers=_CSRF)
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json()["error_code"], "contact_kind_unsupported")

    def test_garbage_contact_is_invalid_request(self):
        with TemporaryDirectory() as root:
            client, _sender, _settings_obj = _client(Path(root))
            response = client.post(
                "/api/auth/code", json={"contact": "not-an-email-or-phone"}, headers=_CSRF
            )
            self.assertEqual(response.status_code, 422)
            self.assertEqual(response.json()["error_code"], "invalid_request")


class RateLimitAndAttemptTests(unittest.TestCase):
    """AC2."""

    def test_wrong_code_five_times_then_attempts_exhausted(self):
        with TemporaryDirectory() as root:
            client, sender, _settings_obj = _client(Path(root))
            client.post("/api/auth/code", json={"contact": "attempts@example.com"}, headers=_CSRF)
            contact, real_code = sender.sent[-1]
            wrong_code = "000000" if real_code != "000000" else "111111"

            for _ in range(4):
                response = client.post(
                    "/api/auth/verify", json={"contact": contact, "code": wrong_code}, headers=_CSRF
                )
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json()["error_code"], "code_incorrect")

            fifth = client.post(
                "/api/auth/verify", json={"contact": contact, "code": wrong_code}, headers=_CSRF
            )
            self.assertEqual(fifth.status_code, 429)
            self.assertEqual(fifth.json()["error_code"], "code_attempts_exhausted")

            # The code is spent even for the actually-correct value.
            sixth = client.post(
                "/api/auth/verify", json={"contact": contact, "code": real_code}, headers=_CSRF
            )
            self.assertEqual(sixth.status_code, 429)

    def test_expired_code_is_rejected(self):
        with TemporaryDirectory() as root:
            client, sender, settings = _client(Path(root))
            client.post("/api/auth/code", json={"contact": "expired@example.com"}, headers=_CSRF)
            contact, code = sender.sent[-1]

            conn = web_db.connect(settings.db_path)
            conn.execute(
                "UPDATE auth_codes SET expires_at = ? WHERE contact_value = ?",
                (shifted_str(-1), contact),
            )
            conn.close()

            response = client.post("/api/auth/verify", json={"contact": contact, "code": code}, headers=_CSRF)
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json()["error_code"], "code_expired")

    def test_unknown_contact_at_verify_is_also_code_expired(self):
        with TemporaryDirectory() as root:
            client, _sender, _settings_obj = _client(Path(root))
            response = client.post(
                "/api/auth/verify", json={"contact": "never-requested@example.com", "code": "123456"},
                headers=_CSRF,
            )
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json()["error_code"], "code_expired")

    def test_second_request_within_60_seconds_is_rate_limited(self):
        with TemporaryDirectory() as root:
            client, _sender, _settings_obj = _client(Path(root))
            first = client.post("/api/auth/code", json={"contact": "minute@example.com"}, headers=_CSRF)
            second = client.post("/api/auth/code", json={"contact": "minute@example.com"}, headers=_CSRF)
            self.assertEqual(first.status_code, 204)
            self.assertEqual(second.status_code, 429)
            self.assertEqual(second.json()["error_code"], "code_rate_limited")

    def test_eleventh_request_for_the_same_contact_in_a_day_is_rate_limited(self):
        with TemporaryDirectory() as root:
            client, _sender, settings = _client(Path(root))
            contact = "dayonly@example.com"
            backdated = shifted_str(-7200)  # 2h ago: past the 60s window, inside the 24h one.
            for _ in range(10):
                _seed_auth_code(settings, contact=contact, created_at=backdated)

            response = client.post("/api/auth/code", json={"contact": contact}, headers=_CSRF)
            self.assertEqual(response.status_code, 429)
            self.assertEqual(response.json()["error_code"], "code_rate_limited")

    def test_ip_day_limit_is_enforced_and_configurable(self):
        with TemporaryDirectory() as root, patch.dict(os.environ, {"SOCIONICS_AUTH_IP_DAY_LIMIT": "3"}):
            client, _sender, settings = _client(Path(root))
            backdated = shifted_str(-7200)
            for index in range(3):
                _seed_auth_code(
                    settings,
                    contact=f"ipseed{index}@example.com",
                    created_at=backdated,
                    request_ip="testclient",
                )

            response = client.post("/api/auth/code", json={"contact": "onemore@example.com"}, headers=_CSRF)
            self.assertEqual(response.status_code, 429)
            self.assertEqual(response.json()["error_code"], "code_rate_limited")

    def test_pruning_does_not_resurrect_a_row_older_than_48_hours(self):
        with TemporaryDirectory() as root:
            client, _sender, settings = _client(Path(root))
            contact = "stale@example.com"
            for _ in range(10):
                _seed_auth_code(settings, contact=contact, created_at=shifted_str(-49 * 3600))

            # All ten seeded rows are older than the 48h prune window, so a
            # fresh request must not be blocked by the (now-empty) 24h count.
            response = client.post("/api/auth/code", json={"contact": contact}, headers=_CSRF)
            self.assertEqual(response.status_code, 204)


class CsrfAndSessionTests(unittest.TestCase):
    """AC4."""

    def test_missing_csrf_header_on_post_is_403(self):
        with TemporaryDirectory() as root:
            client, _sender, _settings_obj = _client(Path(root))
            response = client.post("/api/auth/code", json={"contact": "csrf@example.com"})
            self.assertEqual(response.status_code, 403)
            self.assertEqual(response.json()["error_code"], "csrf_header_missing")

    def test_health_endpoint_is_exempt_from_csrf(self):
        with TemporaryDirectory() as root:
            client, _sender, _settings_obj = _client(Path(root))
            self.assertEqual(client.get("/api/health").status_code, 200)

    def test_missing_cookie_on_a_protected_route_is_401(self):
        with TemporaryDirectory() as root:
            client, _sender, _settings_obj = _client(Path(root))
            response = client.get("/api/me")
            self.assertEqual(response.status_code, 401)
            self.assertEqual(response.json()["error_code"], "unauthenticated")

    def test_logout_revokes_and_a_reused_cookie_is_401(self):
        with TemporaryDirectory() as root:
            client, sender, _settings_obj = _client(Path(root))
            client.post("/api/auth/code", json={"contact": "logout@example.com"}, headers=_CSRF)
            contact, code = sender.sent[-1]
            client.post("/api/auth/verify", json={"contact": contact, "code": code}, headers=_CSRF)
            self.assertEqual(client.get("/api/me").status_code, 200)

            stale_cookie = client.cookies.get("soc_session")
            logout_response = client.post("/api/auth/logout", headers=_CSRF)
            self.assertEqual(logout_response.status_code, 204)

            # Simulate a second tab/device that still holds the now-revoked
            # cookie: the server, not the client, must reject it.
            client.cookies.set("soc_session", stale_cookie)
            response = client.get("/api/me")
            self.assertEqual(response.status_code, 401)

    def test_no_cors_headers_are_ever_emitted(self):
        with TemporaryDirectory() as root:
            client, _sender, _settings_obj = _client(Path(root))
            response = client.get("/api/health", headers={"Origin": "https://evil.example"})
            header_names = {name.lower() for name in response.headers}
            self.assertFalse(any(name.startswith("access-control-") for name in header_names))


class SmtpSenderTests(unittest.TestCase):
    """AC6: exercised against a fake ``smtplib.SMTP`` -- no network."""

    def _fake_smtp(self):
        fake_client = MagicMock()
        fake_client.__enter__.return_value = fake_client
        fake_client.__exit__.return_value = False
        return fake_client

    def test_starttls_login_and_the_fixed_template_are_used(self):
        fake_client = self._fake_smtp()
        with patch("socionics_agent.web.senders.smtplib.SMTP", return_value=fake_client) as smtp_cls:
            sender = SmtpCodeSender(
                host="smtp.example.com",
                port=587,
                username="user",
                password="pw",
                sender="noreply@example.com",
                use_starttls=True,
            )
            sender.send("target@example.com", "654321")

        smtp_cls.assert_called_once_with("smtp.example.com", 587, timeout=10)
        fake_client.starttls.assert_called_once_with()
        fake_client.login.assert_called_once_with("user", "pw")
        self.assertEqual(fake_client.sendmail.call_count, 1)
        from_addr, to_addrs, raw_message = fake_client.sendmail.call_args[0]
        self.assertEqual(from_addr, "noreply@example.com")
        self.assertEqual(to_addrs, ["target@example.com"])

        parsed = email.message_from_string(raw_message, policy=email.policy.default)
        self.assertEqual(parsed["Subject"], texts.EMAIL_SUBJECT)
        self.assertIn("654321", parsed.get_content())

    def test_starttls_and_login_are_skipped_when_not_configured(self):
        fake_client = self._fake_smtp()
        with patch("socionics_agent.web.senders.smtplib.SMTP", return_value=fake_client):
            sender = SmtpCodeSender(
                host="smtp.example.com",
                port=25,
                username=None,
                password=None,
                sender="noreply@example.com",
                use_starttls=False,
            )
            sender.send("target@example.com", "111111")

        fake_client.starttls.assert_not_called()
        fake_client.login.assert_not_called()
        fake_client.sendmail.assert_called_once()


class PrivacyTests(unittest.TestCase):
    """AC7."""

    def test_database_never_contains_a_code_or_a_raw_token_in_clear(self):
        with TemporaryDirectory() as root:
            client, sender, settings = _client(Path(root))
            client.post("/api/auth/code", json={"contact": "secret@example.com"}, headers=_CSRF)
            contact, code = sender.sent[-1]
            client.post("/api/auth/verify", json={"contact": contact, "code": code}, headers=_CSRF)
            token = client.cookies.get("soc_session")
            self.assertIsNotNone(token)

            blob = b""
            for suffix in ("", "-wal", "-shm"):
                companion = settings.db_path.with_name(settings.db_path.name + suffix)
                if companion.exists():
                    blob += companion.read_bytes()

            self.assertNotIn(code.encode("ascii"), blob)
            self.assertNotIn(token.encode("ascii"), blob)


if __name__ == "__main__":
    unittest.main()


class _FailingSender:
    """A sender whose delivery provider is down."""

    def send(self, contact: str, code: str) -> None:
        raise RuntimeError("smtp down")


def _login(client, sender, contact: str, *, consent_version: str | None = "v4"):
    """Request a code for ``contact`` and verify it; returns the verify response."""

    request_response = client.post("/api/auth/code", json={"contact": contact}, headers=_CSRF)
    assert request_response.status_code == 204, request_response.text
    _sent_contact, code = sender.sent[-1]
    body = {"contact": contact, "code": code}
    if consent_version is not None:
        body["consent_version"] = consent_version
    return client.post("/api/auth/verify", json=body, headers=_CSRF), code


def _count(settings: WebSettings, sql: str, params=()) -> int:
    conn = web_db.connect(settings.db_path)
    try:
        return conn.execute(sql, params).fetchone()[0]
    finally:
        conn.close()


class TransactionAndDeliveryTests(unittest.TestCase):
    """Main-session review fixes: atomic code consumption, delivery
    failure handling, consent de-duplication, and CSRF rejections reaching
    the request log."""

    def test_the_same_code_cannot_log_in_twice(self):
        with TemporaryDirectory() as root:
            client, sender, settings = _client(Path(root))
            first, code = _login(client, sender, "twice@example.com")
            self.assertEqual(first.status_code, 200)

            second = client.post(
                "/api/auth/verify",
                json={"contact": "twice@example.com", "code": code},
                headers=_CSRF,
            )
            self.assertEqual(second.status_code, 400)
            self.assertEqual(second.json()["error_code"], "code_expired")
            self.assertEqual(_count(settings, "SELECT COUNT(*) FROM login_sessions"), 1)

    def test_delivery_failure_returns_503_and_does_not_burn_the_rate_limit(self):
        with TemporaryDirectory() as root:
            settings = _settings(Path(root))
            app = create_app(settings, code_sender=_FailingSender())
            client = TestClient(app, raise_server_exceptions=True)

            with self.assertLogs("socionics_agent.interview.diagnostics", level="INFO") as captured:
                failed = client.post("/api/auth/code", json={"contact": "down@example.com"}, headers=_CSRF)
            self.assertEqual(failed.status_code, 503)
            self.assertEqual(failed.json()["error_code"], "code_delivery_failed")
            self.assertTrue(any("code_send_failed:RuntimeError" in record.getMessage() for record in captured.records))
            self.assertEqual(
                _count(settings, "SELECT COUNT(*) FROM auth_codes WHERE contact_value = ?", ("down@example.com",)), 0
            )

            # The provider recovers: an immediate retry must not be rate limited.
            app.state.code_sender = LogCodeSender()
            retried = client.post("/api/auth/code", json={"contact": "down@example.com"}, headers=_CSRF)
            self.assertEqual(retried.status_code, 204)

    def test_consent_is_recorded_once_across_logins_and_repeated_posts(self):
        with TemporaryDirectory() as root:
            client, sender, settings = _client(Path(root))
            first, _code = _login(client, sender, "consent@example.com")
            self.assertEqual(first.status_code, 200)

            # A repeated consent post for the same version is a no-op.
            repeated = client.post("/api/me/consent", json={"version": "v4"}, headers=_CSRF)
            self.assertEqual(repeated.status_code, 200)
            self.assertFalse(repeated.json()["consent_required"])

            # Move the first code request out of the 60 s window, then log in again with consent.
            conn = web_db.connect(settings.db_path)
            try:
                conn.execute("UPDATE auth_codes SET created_at = ?", (shifted_str(-7200),))
            finally:
                conn.close()
            second, _code = _login(client, sender, "consent@example.com")
            self.assertEqual(second.status_code, 200)
            self.assertFalse(second.json()["is_new"])

            self.assertEqual(_count(settings, "SELECT COUNT(*) FROM consents"), 1)

    def test_csrf_rejection_reaches_the_request_log(self):
        with TemporaryDirectory() as root:
            client, _sender, _settings_obj = _client(Path(root))
            with self.assertLogs("socionics_agent.interview.diagnostics", level="INFO") as captured:
                response = client.post("/api/auth/code", json={"contact": "nocsrf@example.com"})
            self.assertEqual(response.status_code, 403)
            messages = [record.getMessage() for record in captured.records]
            self.assertTrue(any("web_request" in m and " 403" in m for m in messages), messages)
