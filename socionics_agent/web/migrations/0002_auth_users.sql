-- Auth and users: verification-code login, sessions, consent, profile,
-- self-report. See .trellis/tasks/09-26-auth-and-users/prd.md R1.
-- No table here ever stores a code or a raw session token in clear -- only
-- their sha256 hashes (see socionics_agent/web/security.py).
CREATE TABLE users (
    id INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL
);

CREATE TABLE contacts (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    kind TEXT NOT NULL,
    value TEXT NOT NULL,
    verified_at TEXT,
    UNIQUE(kind, value)
);

CREATE INDEX idx_contacts_user_id ON contacts(user_id);

CREATE TABLE auth_codes (
    id INTEGER PRIMARY KEY,
    contact_kind TEXT NOT NULL,
    contact_value TEXT NOT NULL,
    code_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    consumed_at TEXT,
    request_ip TEXT
);

CREATE INDEX idx_auth_codes_contact ON auth_codes(contact_kind, contact_value, created_at);
CREATE INDEX idx_auth_codes_request_ip ON auth_codes(request_ip, created_at);

CREATE TABLE login_sessions (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    token_hash TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    revoked_at TEXT,
    user_agent TEXT
);

CREATE INDEX idx_login_sessions_user_id ON login_sessions(user_id);

CREATE TABLE consents (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    version TEXT NOT NULL,
    scope TEXT NOT NULL,
    accepted_at TEXT NOT NULL
);

CREATE INDEX idx_consents_user_id ON consents(user_id, version);

CREATE TABLE profiles (
    user_id INTEGER PRIMARY KEY REFERENCES users(id),
    age_band TEXT,
    gender TEXT,
    occupation TEXT,
    region TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE self_reports (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    claimed_type TEXT,
    source_kind TEXT NOT NULL,
    note TEXT,
    reported_at TEXT NOT NULL
);

CREATE INDEX idx_self_reports_user_id ON self_reports(user_id);
