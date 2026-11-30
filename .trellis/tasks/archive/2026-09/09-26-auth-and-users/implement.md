# Implementation plan: auth and users

Ordering: after `09-26-web-foundation` is finished and committed.

1. Migration `0002_auth_users.sql` and a small `repo.py`-style set of query helpers per table (keep SQL in one place per table; no ORM).
2. `security.py` + tests (token entropy/length, hash determinism, `compare_digest` use, cookie attribute helper).
3. `senders.py` + tests (log sender captures; SMTP sender against a fake SMTP object).
4. `config.py` + `.env.example`: `SOCIONICS_WEB_SECRET`, `SOCIONICS_WEB_SECURE_COOKIES`, `SOCIONICS_SESSION_DAYS`, `SOCIONICS_CONSENT_VERSION`, `SOCIONICS_CODE_SENDER`, SMTP variables; `tests/test_config.py`.
5. `auth.py` router with rate limits; tests for AC1, AC2, AC4, AC7.
6. `users.py` router and dependencies; tests for AC3, AC5.
7. Register routers and the CSRF middleware in `create_app`; app-level test that `/api/health` is exempt.
8. Validation: `python3 -m pytest tests -q`; `python3 -m compileall -q socionics_agent scripts`.

Review gate: confirm no endpoint returns a code, a raw token, or another user's rows; confirm all limits are database-backed.

Rollback point: one commit.
