"""Contract tests for tools/db.py, this fork's SQLite access layer.

Replaces the upstream CSV/JSON contract tests (test_apply_records_application,
test_rank_command, test_scrape_provenance, test_html_report_command). Each test
runs db.py against throwaway copies of the real databases via the
AI_JOB_SEARCH_DB / AI_JOB_SEARCH_PROFILE_DB env overrides.
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
DB_PY = REPO / "tools" / "db.py"
JOBS_DB = REPO / "db" / "jobs.db"
PROFILE_DB = REPO / "db" / "profile.db"


@unittest.skipUnless(JOBS_DB.exists() and PROFILE_DB.exists(),
                     "db/jobs.db and db/profile.db must be present (see db/README.md)")
class DbToolContract(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.jobs = self.tmp / "jobs.db"
        self.profile = self.tmp / "profile.db"
        shutil.copy(JOBS_DB, self.jobs)
        shutil.copy(PROFILE_DB, self.profile)
        self.env = {
            **os.environ,
            "AI_JOB_SEARCH_DB": str(self.jobs),
            "AI_JOB_SEARCH_PROFILE_DB": str(self.profile),
        }

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_db(self, *args, expect_json=True):
        out = subprocess.run(
            [sys.executable, str(DB_PY), *args],
            capture_output=True, text=True, env=self.env, check=True,
        ).stdout.strip()
        return json.loads(out) if expect_json and out.startswith(("{", "[")) else out

    def q(self, sql, params=()):
        con = sqlite3.connect(self.jobs)
        con.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in con.execute(sql, params)]
        finally:
            con.close()

    # --- migrations ----------------------------------------------------- #
    def test_migrations_are_idempotent(self):
        first = self.run_db("migrate", expect_json=False)
        second = self.run_db("migrate", expect_json=False)
        self.assertIn("up to date", second)
        self.assertIn("scraped_jobs", self.q(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='scraped_jobs'")[0]["name"])

    def test_status_vocabulary_is_the_merged_set(self):
        row = self.q("SELECT sql FROM sqlite_master WHERE name='applications'")[0]["sql"]
        for status in ("drafted", "hired", "no_response", "offer_declined", "saved", "do_not_apply"):
            self.assertIn(f"'{status}'", row)

    # --- scraped_jobs -------------------------------------------------- #
    def test_scrape_upsert_dedups_and_preserves_rank_fields(self):
        self.run_db("scraped", "upsert", "--json", json.dumps([
            {"dedup_key": "u1", "title": "Eng", "company": "Co", "status": "new", "source": "cli"}
        ]))
        self.run_db("scraped", "mark-ranked", "--dedup-key", "u1", "--score", "70",
                    "--verdict", "Good Fit", "--language-gate", "PASS",
                    "--strength", "a", "--gap", "b")
        # re-upsert without status must not knock it back to 'new'
        self.run_db("scraped", "upsert", "--json", json.dumps([
            {"dedup_key": "u1", "title": "Eng (v2)", "company": "Co"}
        ]))
        row = self.q("SELECT * FROM scraped_jobs WHERE dedup_key='u1'")[0]
        self.assertEqual(row["status"], "ranked")
        self.assertEqual(row["rank_score"], 70)
        self.assertEqual(json.loads(row["strengths"]), ["a"])
        self.assertEqual(row["title"], "Eng (v2)")

    # --- applications ----------------------------------------------- #
    def test_app_add_then_status_change_is_logged_by_trigger(self):
        res = self.run_db("app", "add", "--company", "TestCo", "--title", "Role X",
                          "--status", "drafted", "--score", "80")
        aid = res["application_id"]
        self.run_db("doc", "record", "--application-id", str(aid), "--kind", "cv",
                    "--path", "cv/main_testco_role_x.tex")
        self.run_db("app", "update", "--id", str(aid), "--status", "applied", "--note", "sent")
        app = self.q("SELECT * FROM applications WHERE id=?", (aid,))[0]
        self.assertEqual(app["status"], "applied")
        self.assertEqual(app["cv_file"], "main_testco_role_x.tex")
        self.assertIn("sent", app["notes"])
        hist = self.q("SELECT * FROM status_history WHERE application_id=?", (aid,))
        self.assertEqual([(h["from_status"], h["to_status"]) for h in hist], [("drafted", "applied")])

    def test_app_list_open_excludes_final_statuses(self):
        rows = self.run_db("app", "list", "--open", "--json")
        finals = {"hired", "rejected", "no_response", "offer_declined", "withdrawn", "do_not_apply"}
        self.assertFalse(finals & {r["status"] for r in rows})

    def test_report_data_has_the_keys_html_report_needs(self):
        self.run_db("migrate", expect_json=False)
        data = self.run_db("report-data")
        for key in ("applications", "stats", "pipeline", "status_history", "scraped_counts"):
            self.assertIn(key, data)

    # --- profile render ------------------------------------------- #
    def test_profile_render_is_idempotent_and_drops_placeholders(self):
        # render writes into the repo tree, so guard it: only run when the
        # rendered files already exist (fork is set up), and restore after.
        target = REPO / ".claude/skills/job-application-assistant/01-candidate-profile.md"
        if not target.exists():
            self.skipTest("profile not rendered in this checkout")
        before = target.read_text()
        self.run_db("profile", "render")
        first = target.read_text()
        self.run_db("profile", "render")
        self.assertEqual(first, target.read_text(), "render must be idempotent")
        self.assertNotIn("[YOUR_", first)
        target.write_text(before)


if __name__ == "__main__":
    unittest.main()
