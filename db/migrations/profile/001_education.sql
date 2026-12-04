-- profile.db 001: add an education table (Hermes profile.db shipped without one;
-- the framework's 01-candidate-profile.md and cv/main_example.tex both have an
-- Education section). Same shape as the other profile tables: a logical
-- source_id pointing at sources(id), updated_at default.

CREATE TABLE IF NOT EXISTS education (
  id INTEGER PRIMARY KEY,
  institution TEXT NOT NULL,
  degree TEXT,
  field TEXT,
  start_date TEXT,
  end_date TEXT,
  notes TEXT,
  source_id INTEGER,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
