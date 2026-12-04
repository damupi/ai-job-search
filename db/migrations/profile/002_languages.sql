-- profile.db 002: languages table. The framework's Language Gate
-- (04-job-evaluation.md) matches postings against a Languages table that must
-- appear in CLAUDE.md's Candidate Profile; `tools/db.py profile render` builds
-- that table from these rows.

CREATE TABLE IF NOT EXISTS languages (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  level TEXT NOT NULL,            -- free text: "Native", "Professional working proficiency", "Conversational (B1)", ...
  source_id INTEGER,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

INSERT OR IGNORE INTO languages (name, level, source_id) VALUES
 ('Spanish', 'Native', (SELECT id FROM sources WHERE locator = 'hermes:jobs.db/settings[resume] (updated 2026-08-08)')),
 ('English', 'Professional working proficiency', (SELECT id FROM sources WHERE locator = 'hermes:jobs.db/settings[resume] (updated 2026-08-08)')),
 ('Portuguese', 'Conversational (B1)', NULL);
