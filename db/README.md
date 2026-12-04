# `db/` — local SQLite state (this fork is DB-backed)

Upstream `ai-job-search` orchestrates everything on flat files
(`job_search_tracker.csv`, `job_scraper/seen_jobs.json`, markdown profile). This
fork replaces that storage layer with two local SQLite databases, reusing the
schema from the Hermes `job-tracker` / `candidate-profile` stores. The
workflow — fit evaluation, drafter→reviewer, PDF/ATS verification, interview
prep — is unchanged.

## Files

| File | Tracked? | Contents |
|---|---|---|
| `migrations/*.sql` | yes | `jobs.db` schema changes, applied in order |
| `migrations/profile/*.sql` | yes | `profile.db` schema changes |
| `jobs.db` | **no** (gitignored) | `companies`, `applications`, `scraped_jobs`, `status_history`, `interviews`, `interview_questions`, `documents`, `contacts_log`, `search_history` + `v_pipeline` / `v_due` / `v_stats` views |
| `profile.db` | **no** (gitignored) | `candidate`, `skills`, `experience`, `education`, `projects`, `publications`, `profile_notes`, `sources` |

No personal data is ever committed — the `.db` files, `PROFILE.local.md`,
`01-candidate-profile.md`, `02-behavioral-profile.md`, and `cv/main_example.tex`
are all gitignored (`CLAUDE.md` stays tracked but is marked
`git update-index --skip-worktree`).

## Setup on a fresh clone

```bash
# 1. bring the databases in (from the Hermes snapshot, or a prior copy)
cp /path/to/jobs.db /path/to/profile.db db/

# 2. apply migrations (idempotent, tracked in each db's schema_migrations table)
python3 tools/db.py migrate

# 3. generate the profile files the framework reads
python3 tools/db.py profile render
git update-index --skip-worktree CLAUDE.md
```

## Access

`tools/db.py` is the only writer (stdlib `sqlite3`, parameterised queries, no
network). Every framework command that touched the CSV/JSON now calls it:

- `/scrape` → `db.py scraped upsert` / `scraped list`
- `/rank` → `db.py scraped mark-ranked` / `mark-expired`
- `/apply` Step 6b → `db.py app add` / `doc record` / `scraped promote`
- `/outcome` → `db.py app update` (the `status_history` trigger logs transitions)
- `/interview` → `db.py interview add` / `add-question`
- `/gmail-sync`, `/html-report`, `/upskill` → `db.py app list` / `report-data`
- `/setup`, `/expand` → `db.py profile add` then `profile render`

`AI_JOB_SEARCH_DB` / `AI_JOB_SEARCH_PROFILE_DB` env vars override the paths (used
by the test suite against throwaway copies).

## Upstream merges

Storage-coupled command files (`apply.md`, `rank.md`, `outcome.md`,
`html-report.md`, `gmail-sync.md`, `setup.md`, `expand.md`, `reset.md`,
`interview.md`, `notion-sync.md`, `job-scraper/SKILL.md`, `upskill/SKILL.md`) are
intentionally diverged; expect conflicts there on `git merge upstream` and
resolve by keeping the DB calls. Methodology files (`03`, `04`, `07`, `08`,
`09`), CV templates (`05`, `06`), and `apply.md` Steps 0–5 are untouched and
merge cleanly. Upstream's CSV/JSON contract tests
(`test_apply_records_application.py`, `test_rank_command.py`,
`test_scrape_provenance.py`, `test_html_report_command.py`,
`test_placeholder_integrity.py`) were removed; `test_db_tool.py` covers the
replacement.
