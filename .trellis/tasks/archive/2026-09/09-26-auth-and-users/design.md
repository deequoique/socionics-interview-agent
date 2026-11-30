# Design: auth and users

## 1. Modules

```text
socionics_agent/web/
├── security.py     # hashing helpers, token generation, csrf check, cookie helpers
├── senders.py      # CodeSender protocol, LogCodeSender, SmtpCodeSender, sender_from_env()
├── auth.py         # router: /auth/code, /auth/verify, /auth/logout; rate limits; code lifecycle
├── users.py        # router: /me, /me/profile, /me/consent, /me/self-report; dependencies current_user / require_consented_user
├── texts.py        # fixed Chinese strings (email template, message_zh values)
└── migrations/0002_auth_users.sql
```

`create_app` registers the two routers; the sender instance is created once per app from env and attached to `app.state.code_sender` so tests can inject `LogCodeSender()`.

## 2. Flows

Request code: normalize contact → check per-contact and per-IP counts in `auth_codes` over the windows → insert row with hash and expiry → `sender.send`. The response is 204 whether or not the contact exists (no account enumeration).

Verify: find the newest unconsumed, unexpired code row for the contact → compare hash → on mismatch increment `attempts` (429 once ≥ 5) → on match mark consumed, upsert `contacts` (verified_at), create `users` row if new, create `login_sessions` row, set cookie, record consent if `consent_version` equals the configured version.

Current user dependency: read cookie → hash → lookup active session → update `last_seen_at` at most once per 5 minutes → return `User`. Sliding refresh sets a new `Max-Age` when less than half the lifetime remains.

## 3. Data notes

- `contacts.value` stores the normalized email; masking happens only in responses.
- `auth_codes` rows are kept for the rate-limit window and pruned opportunistically (rows older than 48 h deleted on each code request).
- `self_reports` is append-only; the newest row per `source_kind` is what `GET /me` shows, older rows stay for research.

## 4. Security notes

- Server secret from `SOCIONICS_WEB_SECRET`; when absent, generate per process and warn. Hashes use `hashlib.sha256` over `secret || kind || value || code`; constant-time compare with `hmac.compare_digest`.
- Cookies are set by a single helper so attributes stay consistent; `Secure` is controlled by env because local development runs on plain http.
- The CSRF header check is a middleware over `/api` for unsafe methods; `/api/health` is exempt.

## 5. Tradeoffs

- Hashed 6-digit codes are brute-forceable offline in principle; attempts, expiry and the server secret make that irrelevant at pilot scale, and no password ever exists to leak.
- Email first because it needs no vendor; SMS is a later `CodeSender` implementation with the same interface.

## 6. Rollback

Additive routers, one migration, new env vars. Reverting removes them; the base migration from web-foundation is untouched.
