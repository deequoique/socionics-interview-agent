-- Base migration: the migration ledger itself.
-- Every later migration records its own version here once applied; see
-- socionics_agent/web/db.py's migrate() for how this file is bootstrapped
-- (it is the one migration allowed to create this table).
CREATE TABLE schema_migrations (
    version TEXT PRIMARY KEY,
    applied_at TEXT NOT NULL
);
