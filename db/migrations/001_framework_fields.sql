-- 001_framework_fields.sql
-- Adapt the Hermes jobs.db schema to the ai-job-search framework:
--   * new scraped_jobs table (replaces job_scraper/seen_jobs.json)
--   * extra application columns the framework tracks
--   * merged status vocabulary (Hermes + framework), accepted -> hired
-- Run once via `python3 tools/db.py migrate`. Idempotent at the runner level
-- (tracked in schema_migrations); this file itself assumes a clean pre-001 db.

PRAGMA foreign_keys = OFF;

BEGIN;

-- ---------------------------------------------------------------------------
-- scraped_jobs: discovery + triage store. One row per posting /scrape has seen.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS scraped_jobs (
  id               INTEGER PRIMARY KEY AUTOINCREMENT,
  dedup_key        TEXT NOT NULL UNIQUE,      -- posting URL, else "<company>|<title>" slug
  title            TEXT NOT NULL,
  company          TEXT NOT NULL,
  url              TEXT,
  portal           TEXT,                      -- source skill, e.g. linkedin-search
  source           TEXT,                      -- cli | websearch
  first_seen       TEXT NOT NULL DEFAULT (date('now')),
  deadline         TEXT,                      -- YYYY-MM-DD or NULL
  fit              TEXT,                      -- high | medium | low   (scrape quick-fit)
  status           TEXT NOT NULL DEFAULT 'new'
                     CHECK (status IN ('new','skipped','ranked','expired')),
  -- /rank additive fields (populated when status -> 'ranked')
  rank_score       INTEGER,                   -- 0-100
  rank_verdict     TEXT,                      -- Strong Fit | Good Fit | Moderate Fit | Weak Fit | Poor Fit
  rank_date        TEXT,
  location_verdict TEXT,
  language_gate    TEXT,                      -- PASS | FAIL | FLAG
  language_note    TEXT,
  strengths        TEXT,                      -- JSON array of 1-3 strings
  gaps             TEXT,                      -- JSON array of 1-3 strings
  application_id   INTEGER REFERENCES applications(id) ON DELETE SET NULL,
  created_at       TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_scraped_status     ON scraped_jobs(status);
CREATE INDEX IF NOT EXISTS idx_scraped_first_seen ON scraped_jobs(first_seen);
CREATE INDEX IF NOT EXISTS idx_scraped_company    ON scraped_jobs(company, title);

-- ---------------------------------------------------------------------------
-- applications: rebuild for the merged status CHECK + framework columns.
-- SQLite cannot ALTER a CHECK constraint, so redefine the table (FKs off,
-- child tables reference by name and re-resolve after the rename).
-- ---------------------------------------------------------------------------
DROP VIEW IF EXISTS v_pipeline;
DROP VIEW IF EXISTS v_due;
DROP VIEW IF EXISTS v_stats;

CREATE TABLE applications_new (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
  title TEXT NOT NULL,
  description TEXT, salary TEXT, location TEXT,
  remote TEXT,                     -- onsite | hybrid | remote
  url TEXT,
  source TEXT,                     -- LinkedIn | referral | recruiter | portal...
  channel TEXT,                    -- framework: portal | email | referral | recruiter
  lead_type TEXT DEFAULT 'outbound' CHECK (lead_type IN ('inbound','outbound')),
  status TEXT NOT NULL DEFAULT 'saved' CHECK (status IN (
    'saved','drafted','applied','responded','contacted','screening',
    'interview','offer','hired','rejected','no_response','offer_declined',
    'withdrawn','do_not_apply')),
  score INTEGER,                   -- 0-100 fit score  (framework: fit_rating)
  score_notes TEXT,
  sector TEXT,                     -- framework
  role_type TEXT,                  -- framework: IC | lead | manager | ...
  priority INTEGER DEFAULT 3,      -- 1 high .. 5 low
  notes TEXT,
  cv_file TEXT,                    -- framework: filename of the tailored CV
  cover_letter_file TEXT,          -- framework: filename of the tailored cover letter
  deadline TEXT,                   -- framework: application deadline from the posting
  applied_at TEXT,
  next_action TEXT,
  next_action_date TEXT,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

INSERT INTO applications_new (
  id, company_id, title, description, salary, location, remote, url, source,
  channel, lead_type, status, score, score_notes, sector, role_type, priority,
  notes, cv_file, cover_letter_file, deadline, applied_at, next_action,
  next_action_date, created_at, updated_at)
SELECT
  id, company_id, title, description, salary, location, remote, url, source,
  source AS channel, lead_type,
  CASE status WHEN 'accepted' THEN 'hired' ELSE status END AS status,
  score, score_notes, NULL, NULL, priority,
  notes, NULL, NULL, NULL, applied_at, next_action,
  next_action_date, created_at, updated_at
FROM applications;

DROP TABLE applications;
ALTER TABLE applications_new RENAME TO applications;

CREATE INDEX idx_app_status ON applications(status);
CREATE INDEX idx_app_next   ON applications(next_action_date);

CREATE TRIGGER trg_app_updated AFTER UPDATE ON applications
BEGIN UPDATE applications SET updated_at=datetime('now') WHERE id=NEW.id; END;

CREATE TRIGGER trg_app_status_hist
AFTER UPDATE OF status ON applications WHEN OLD.status <> NEW.status
BEGIN INSERT INTO status_history(application_id,from_status,to_status)
      VALUES (NEW.id, OLD.status, NEW.status); END;

-- Views: framework-final statuses are hired/rejected/no_response/offer_declined/withdrawn.
CREATE VIEW v_pipeline AS
SELECT a.id, c.name AS company, a.title, a.status, a.score, a.priority,
       a.location, a.salary, a.applied_at, a.next_action, a.next_action_date, a.url
FROM applications a JOIN companies c ON c.id=a.company_id
WHERE a.status NOT IN ('rejected','withdrawn','hired','no_response',
                       'offer_declined','do_not_apply')
ORDER BY a.priority, a.next_action_date;

CREATE VIEW v_due AS
SELECT a.id, c.name AS company, a.title, a.status, a.next_action, a.next_action_date
FROM applications a JOIN companies c ON c.id=a.company_id
WHERE a.next_action_date IS NOT NULL
  AND date(a.next_action_date) <= date('now')
  AND a.status NOT IN ('rejected','withdrawn','hired','no_response',
                       'offer_declined','do_not_apply')
ORDER BY a.next_action_date;

CREATE VIEW v_stats AS
SELECT status, COUNT(*) AS n, ROUND(AVG(score),1) AS avg_score
FROM applications GROUP BY status;

COMMIT;

PRAGMA foreign_keys = ON;
