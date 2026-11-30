# Auth and users: verification-code login, sessions, consent, self-report

Child of `09-26-product-v0-1` (read its `prd.md` first). Depends on `09-26-web-foundation`.

## Goal

Give the web service accounts without passwords: a user requests a verification code for an email address, verifies it, accepts the consent terms on first login, and receives a session cookie. The same child stores the per-user information version 0.1 collects: consent records, optional demographics, and self-reported or third-party typing verdicts.

## Requirements

- R1 Tables (migration `0002_auth_users.sql`): `users(id, created_at, last_seen_at)`, `contacts(id, user_id, kind, value, verified_at, UNIQUE(kind, value))`, `auth_codes(id, contact_kind, contact_value, code_hash, created_at, expires_at, attempts, consumed_at, request_ip)`, `login_sessions(id, user_id, token_hash UNIQUE, created_at, expires_at, revoked_at, user_agent)`, `consents(id, user_id, version, scope, accepted_at)`, `profiles(user_id PK, age_band, gender, occupation, region, updated_at)`, `self_reports(id, user_id, claimed_type, source_kind, note, reported_at)`.
- R2 Contact kinds: `email` accepted in 0.1 (normalized: trimmed, lower-cased, basic syntax check); `phone` is a known kind that returns 400 `contact_kind_unsupported` until an SMS sender exists.
- R3 Codes: 6 decimal digits from `secrets`; stored as `sha256(server_secret + contact + code)` where `server_secret` comes from `SOCIONICS_WEB_SECRET` (required in `openai`-adapter deployments; when unset, a random per-process secret is generated and a one-line stderr notice says codes will not survive a restart); expiry 10 minutes; at most 5 verification attempts per code; rate limits stored in the database, not in memory: 1 request per 60 s and 10 per 24 h per contact, `SOCIONICS_AUTH_IP_DAY_LIMIT` (default 100) per 24 h per IP; `SOCIONICS_WEB_FORWARDED_ALLOW_IPS` (default empty) makes `serve` trust a reverse proxy's forwarded headers so the limit sees the real client address. Code verification and account/session writes run in one `BEGIN IMMEDIATE` transaction and a code is consumed atomically, so the same code can never log in twice. A code-delivery failure removes the just-created row and returns 503 `code_delivery_failed`.
- R4 Sender adapter: `CodeSender` protocol with `send(contact, code) -> None`; `LogCodeSender` (default, records to an in-memory list and prints a masked-contact line to stderr), `SmtpCodeSender` (stdlib `smtplib`, STARTTLS optional). Env: `SOCIONICS_CODE_SENDER=log|smtp` (default `log`), `SOCIONICS_SMTP_HOST`, `SOCIONICS_SMTP_PORT` (default 587), `SOCIONICS_SMTP_USER`, `SOCIONICS_SMTP_PASSWORD` (secret, masked in `config`), `SOCIONICS_SMTP_FROM`, `SOCIONICS_SMTP_STARTTLS` (default 1). Fixed Chinese subject/body template with the code only; the sender never logs the code in `smtp` mode.
- R5 Sessions: token = 32 random bytes urlsafe; only its sha256 is stored; cookie `soc_session`, `HttpOnly`, `SameSite=Lax`, `Secure` when `SOCIONICS_WEB_SECURE_COOKIES=1` (default 0 for local http), `Max-Age` = `SOCIONICS_SESSION_DAYS` (default 30) sliding: refreshed when less than half the lifetime remains. Logout revokes the session row.
- R6 CSRF: every state-changing request (`POST`/`PUT`/`DELETE`) must carry the header `X-Requested-With: soc-web`; otherwise 403 `csrf_header_missing`. No CORS headers are emitted (same origin only).
- R7 Error codes beyond the ones named elsewhere: `code_incorrect` (400, wrong code with attempts remaining). Endpoints under `/api`: `POST /auth/code {contact}` → 204; `POST /auth/verify {contact, code, consent_version?}` → 200 `{is_new, consent_required}` and sets the cookie; `POST /auth/logout` → 204; `GET /me` → `{user_id, contact_masked, consent_required, consent_version, profile, self_reports}`; `PUT /me/profile`; `POST /me/consent {version}`; `POST /me/self-report {claimed_type, source_kind, note}`.
- R8 Consent: `SOCIONICS_CONSENT_VERSION` (default `v1`). `consent_required` is true until a `consents` row for the current version exists. Provide a FastAPI dependency `require_consented_user` that later children use to refuse run creation with 403 `consent_required`; also `current_user` (401 `unauthenticated` when the cookie is missing, expired or revoked).
- R9 Validation: `claimed_type` ∈ the 16 codes or null; `source_kind` ∈ `self | typist | group`; `note` ≤ 500 chars; `age_band` ∈ `under_18 | 18_24 | 25_34 | 35_44 | 45_plus | prefer_not`; `gender` ∈ `female | male | other | prefer_not`; `occupation`, `region` ≤ 100 chars; all profile fields optional.
- R10 Privacy: responses never include a verification code, a raw token or another user's data; `GET /me` masks the contact (`ab***@domain`); self-reports are returned only by `GET /me` and are never read by any interview or report code path.

## Constraints

- Store nothing in memory that must survive a restart; rate limits and sessions live in SQLite.
- No passwords, no password-reset flow, no third-party login.
- Chinese user-facing strings are fixed constants in one module; the API is JSON only.

## Acceptance Criteria

- [ ] AC1 Full flow through the test client with `LogCodeSender`: request code → sender captured the code → verify with `consent_version` → cookie set → `GET /me` shows `consent_required=false`.
- [ ] AC2 Wrong code 5 times → 429 `code_attempts_exhausted`; expired code → 400 `code_expired`; second request within 60 s → 429 `code_rate_limited`; the 11th request in a day → 429.
- [ ] AC3 Verify without consent on a new user → `consent_required=true`; `require_consented_user` yields 403 until `POST /me/consent`.
- [ ] AC4 Missing `X-Requested-With` on a POST → 403; missing or revoked cookie → 401; logout revokes and a reused cookie is 401.
- [ ] AC5 Profile and self-report validation rejects each invalid enum/length with 422; valid values round-trip through `GET /me`.
- [ ] AC6 `SmtpCodeSender` is exercised against a fake `smtplib.SMTP` object (login, starttls, sendmail called with the fixed template); no network.
- [ ] AC7 Database dump contains no code in clear and no raw session token (test greps the file for the captured code and token).
- [ ] AC8 New env vars appear in `.env.example` with comments and in `config` output; the SMTP password is masked.
- [ ] AC9 Full suite green.
