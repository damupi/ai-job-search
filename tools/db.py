#!/usr/bin/env python3
"""Local SQLite access layer for the ai-job-search framework.

This repo is DB-backed (see db/migrations/): pipeline state lives in
``db/jobs.db`` and the candidate profile in ``db/profile.db``, reusing the
Hermes ``jobs.db`` / ``profile.db`` schema. The framework commands
(``/scrape``, ``/rank``, ``/apply``, ``/outcome``, ``/interview``,
``/gmail-sync``, ``/html-report``, ``/upskill``, ``/setup``, ``/expand``) call
this one helper instead of scattering raw SQL, so upstream merges stay small.

stdlib only, parameterised queries only. Every read subcommand supports
``--json``.

Usage examples:
    python3 tools/db.py migrate
    python3 tools/db.py scraped upsert --json '[{...}, {...}]'
    python3 tools/db.py scraped list --status new --json
    python3 tools/db.py scraped mark-ranked --dedup-key URL --score 78 --verdict "Good Fit" ...
    python3 tools/db.py app add --company "Acme" --title "AI Engineer" --status drafted --json '{...}'
    python3 tools/db.py app update --id 4 --status interview --note "phone screen booked"
    python3 tools/db.py app list --open --json
    python3 tools/db.py app due --json
    python3 tools/db.py doc record --application-id 4 --kind cv --path cv/main_acme_ai_engineer.tex
    python3 tools/db.py report-data
    python3 tools/db.py profile render
"""

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
DB_DIR = REPO / "db"
JOBS_DB = Path(os.environ.get("AI_JOB_SEARCH_DB", DB_DIR / "jobs.db"))
PROFILE_DB = Path(os.environ.get("AI_JOB_SEARCH_PROFILE_DB", DB_DIR / "profile.db"))
MIGRATIONS = DB_DIR / "migrations"

# Framework-final application statuses (mirrors /outcome's vocabulary).
FINAL_STATUSES = ("hired", "rejected", "no_response", "offer_declined", "withdrawn", "do_not_apply")


# --------------------------------------------------------------------------- #
# connection helpers
# --------------------------------------------------------------------------- #
def connect(db_path: Path) -> sqlite3.Connection:
    if not db_path.exists():
        sys.exit(
            f"error: {db_path} not found. Copy the Hermes databases into db/ and run "
            f"`python3 tools/db.py migrate` (see db/migrations/)."
        )
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def emit(rows, as_json: bool, headers=None):
    if as_json:
        print(json.dumps(rows, indent=2, ensure_ascii=False, default=str))
        return
    if not rows:
        print("(no rows)")
        return
    if isinstance(rows, dict):
        rows = [rows]
    headers = headers or list(rows[0].keys())
    widths = {h: max(len(str(h)), *(len(str(r.get(h, ""))) for r in rows)) for h in headers}
    print("  ".join(str(h).ljust(widths[h]) for h in headers))
    print("  ".join("-" * widths[h] for h in headers))
    for r in rows:
        print("  ".join(str(r.get(h, "")).ljust(widths[h]) for h in headers))


def load_payload(raw: str | None):
    """Parse a --json argument, or read a JSON document from stdin when '-'."""
    if raw is None:
        return None
    if raw == "-":
        raw = sys.stdin.read()
    return json.loads(raw)


# --------------------------------------------------------------------------- #
# migrate
# --------------------------------------------------------------------------- #
def _apply_migrations(db_path: Path, mig_dir: Path, label: str) -> int:
    if not db_path.exists():
        sys.exit(f"error: {db_path} not found; copy it into db/ first.")
    if not mig_dir.exists():
        return 0
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations "
        "(version TEXT PRIMARY KEY, applied_at TEXT NOT NULL DEFAULT (datetime('now')))"
    )
    applied = {r[0] for r in conn.execute("SELECT version FROM schema_migrations")}
    pending = sorted(p for p in mig_dir.glob("*.sql") if p.stem.split("_")[0] not in applied)
    for path in pending:
        version = path.stem.split("_")[0]
        print(f"migrate [{label}]: applying {path.name}")
        conn.executescript(path.read_text())
        conn.execute("INSERT INTO schema_migrations(version) VALUES (?)", (version,))
        conn.commit()
    return len(pending)


def cmd_migrate(args):
    n = _apply_migrations(JOBS_DB, MIGRATIONS, "jobs")
    n += _apply_migrations(PROFILE_DB, MIGRATIONS / "profile", "profile")
    print(f"migrate: {'up to date' if n == 0 else f'applied {n} migration(s)'}")


# --------------------------------------------------------------------------- #
# scraped_jobs
# --------------------------------------------------------------------------- #
SCRAPED_COLS = (
    "dedup_key", "title", "company", "url", "portal", "source",
    "first_seen", "deadline", "fit", "status",
)


def cmd_scraped_upsert(args):
    payload = load_payload(args.json)
    if payload is None:
        sys.exit("error: scraped upsert needs --json '[{...}]' (or --json -)")
    if isinstance(payload, dict):
        payload = [payload]
    conn = connect(JOBS_DB)
    created = updated = 0
    for job in payload:
        key = job.get("dedup_key") or job.get("url") or f"{job.get('company','')}|{job.get('title','')}"
        existing = conn.execute("SELECT id FROM scraped_jobs WHERE dedup_key = ?", (key,)).fetchone()
        fields = {c: job.get(c) for c in SCRAPED_COLS if c in job or c in ("dedup_key",)}
        fields["dedup_key"] = key
        if existing:
            sets = ", ".join(f"{c} = :{c}" for c in fields if c != "dedup_key")
            if sets:
                conn.execute(f"UPDATE scraped_jobs SET {sets} WHERE dedup_key = :dedup_key", fields)
            updated += 1
        else:
            cols = [c for c in SCRAPED_COLS if fields.get(c) is not None or c == "dedup_key"]
            conn.execute(
                f"INSERT INTO scraped_jobs ({', '.join(cols)}) VALUES ({', '.join(':' + c for c in cols)})",
                {c: fields.get(c) for c in cols},
            )
            created += 1
    conn.commit()
    print(json.dumps({"created": created, "updated": updated}))


def cmd_scraped_list(args):
    conn = connect(JOBS_DB)
    sql = "SELECT * FROM scraped_jobs"
    params = []
    if args.status:
        sql += " WHERE status = ?"
        params.append(args.status)
    sql += " ORDER BY first_seen DESC, id DESC"
    rows = [dict(r) for r in conn.execute(sql, params)]
    emit(rows, args.json, headers=["id", "company", "title", "status", "rank_score", "fit", "deadline", "url"])


def cmd_scraped_mark_ranked(args):
    conn = connect(JOBS_DB)
    conn.execute(
        """UPDATE scraped_jobs SET status='ranked', rank_score=?, rank_verdict=?,
           rank_date=date('now'), location_verdict=?, language_gate=?, language_note=?,
           strengths=?, gaps=? WHERE dedup_key=?""",
        (
            args.score, args.verdict, args.location_verdict, args.language_gate,
            args.language_note,
            json.dumps(args.strength or []), json.dumps(args.gap or []),
            args.dedup_key,
        ),
    )
    conn.commit()
    print(json.dumps({"ranked": conn.total_changes}))


def cmd_scraped_mark_expired(args):
    conn = connect(JOBS_DB)
    keys = args.dedup_key or []
    for key in keys:
        conn.execute("UPDATE scraped_jobs SET status='expired' WHERE dedup_key=?", (key,))
    conn.commit()
    print(json.dumps({"expired": conn.total_changes}))


def cmd_scraped_promote(args):
    conn = connect(JOBS_DB)
    conn.execute(
        "UPDATE scraped_jobs SET application_id=? WHERE dedup_key=?",
        (args.application_id, args.dedup_key),
    )
    conn.commit()
    print(json.dumps({"promoted": conn.total_changes}))


# --------------------------------------------------------------------------- #
# companies + applications
# --------------------------------------------------------------------------- #
def _get_or_create_company(conn, name, website=None, location=None):
    row = conn.execute("SELECT id FROM companies WHERE name = ? COLLATE NOCASE", (name,)).fetchone()
    if row:
        return row["id"]
    cur = conn.execute(
        "INSERT INTO companies (name, website, location) VALUES (?, ?, ?)",
        (name, website, location),
    )
    return cur.lastrowid


def cmd_company_get_or_create(args):
    conn = connect(JOBS_DB)
    cid = _get_or_create_company(conn, args.name, args.website, args.location)
    conn.commit()
    print(json.dumps({"company_id": cid, "name": args.name}))


APP_FIELDS = (
    "title", "description", "salary", "location", "remote", "url", "source",
    "channel", "lead_type", "status", "score", "score_notes", "sector",
    "role_type", "priority", "notes", "cv_file", "cover_letter_file", "deadline",
    "applied_at", "next_action", "next_action_date",
)


def cmd_app_add(args):
    payload = load_payload(args.json) or {}
    conn = connect(JOBS_DB)
    cid = args.company_id or _get_or_create_company(conn, args.company or payload.get("company"))
    data = {k: payload.get(k) for k in APP_FIELDS}
    for k in APP_FIELDS:
        v = getattr(args, k.replace("-", "_"), None)
        if v is not None:
            data[k] = v
    if not data.get("title"):
        sys.exit("error: app add needs --title (or title in --json)")
    data.setdefault("status", "drafted")
    cols = ["company_id"] + [k for k in APP_FIELDS if data.get(k) is not None]
    vals = {"company_id": cid, **{k: data[k] for k in cols if k != "company_id"}}
    cur = conn.execute(
        f"INSERT INTO applications ({', '.join(cols)}) VALUES ({', '.join(':' + c for c in cols)})",
        vals,
    )
    conn.commit()
    print(json.dumps({"application_id": cur.lastrowid, "company_id": cid}))


def cmd_app_update(args):
    conn = connect(JOBS_DB)
    updates = {}
    for k in APP_FIELDS:
        v = getattr(args, k.replace("-", "_"), None)
        if v is not None:
            updates[k] = v
    if args.note:
        row = conn.execute("SELECT notes FROM applications WHERE id = ?", (args.id,)).fetchone()
        prior = (row["notes"] + "\n") if row and row["notes"] else ""
        from datetime import date
        updates["notes"] = f"{prior}{date.today().isoformat()}: {args.note}"
    if not updates:
        sys.exit("error: app update needs at least one field (--status, --note, ...)")
    sets = ", ".join(f"{c} = :{c}" for c in updates)
    updates["id"] = args.id
    conn.execute(f"UPDATE applications SET {sets} WHERE id = :id", updates)
    conn.commit()
    print(json.dumps({"updated": args.id, "fields": list(updates.keys())}))


def _app_query(conn, where="", params=()):
    return [
        dict(r)
        for r in conn.execute(
            f"""SELECT a.*, c.name AS company FROM applications a
                JOIN companies c ON c.id = a.company_id {where}
                ORDER BY a.updated_at DESC""",
            params,
        )
    ]


def cmd_app_get(args):
    conn = connect(JOBS_DB)
    rows = _app_query(conn, "WHERE a.id = ?", (args.id,))
    if not rows:
        sys.exit(f"error: no application with id {args.id}")
    row = rows[0]
    row["status_history"] = [
        dict(r)
        for r in conn.execute(
            "SELECT from_status, to_status, note, changed_at FROM status_history "
            "WHERE application_id = ? ORDER BY changed_at",
            (args.id,),
        )
    ]
    row["documents"] = [
        dict(r)
        for r in conn.execute(
            "SELECT kind, version, tone, created_at, content FROM documents "
            "WHERE application_id = ? ORDER BY created_at",
            (args.id,),
        )
    ]
    emit(row, args.json)


def cmd_app_list(args):
    conn = connect(JOBS_DB)
    where, params = "", []
    if args.status:
        where, params = "WHERE a.status = ?", [args.status]
    elif args.open:
        placeholders = ", ".join("?" * len(FINAL_STATUSES))
        where, params = f"WHERE a.status NOT IN ({placeholders})", list(FINAL_STATUSES)
    rows = _app_query(conn, where, params)
    emit(rows, args.json,
         headers=["id", "company", "title", "status", "score", "deadline", "next_action_date"])


def cmd_app_due(args):
    conn = connect(JOBS_DB)
    rows = [dict(r) for r in conn.execute("SELECT * FROM v_due")]
    emit(rows, args.json)


# --------------------------------------------------------------------------- #
# interviews
# --------------------------------------------------------------------------- #
def cmd_interview_add(args):
    conn = connect(JOBS_DB)
    cur = conn.execute(
        "INSERT INTO interviews (application_id, type, scheduled_at, contact_name, "
        "contact_email, prep_notes) VALUES (?, ?, ?, ?, ?, ?)",
        (args.application_id, args.type, args.scheduled_at, args.contact_name,
         args.contact_email, args.prep_notes),
    )
    conn.commit()
    print(json.dumps({"interview_id": cur.lastrowid}))


def cmd_interview_add_question(args):
    conn = connect(JOBS_DB)
    conn.execute(
        "INSERT INTO interview_questions (interview_id, question, answer, sort_order) "
        "VALUES (?, ?, ?, ?)",
        (args.interview_id, args.question, args.answer, args.sort_order or 0),
    )
    conn.commit()
    print(json.dumps({"ok": True}))


def cmd_interview_list(args):
    conn = connect(JOBS_DB)
    rows = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM interviews WHERE application_id = ? ORDER BY scheduled_at",
            (args.application_id,),
        )
    ]
    for r in rows:
        r["questions"] = [
            dict(q)
            for q in conn.execute(
                "SELECT question, answer, sort_order FROM interview_questions "
                "WHERE interview_id = ? ORDER BY sort_order",
                (r["id"],),
            )
        ]
    emit(rows, args.json)


# --------------------------------------------------------------------------- #
# documents
# --------------------------------------------------------------------------- #
def cmd_doc_record(args):
    conn = connect(JOBS_DB)
    row = conn.execute(
        "SELECT COALESCE(MAX(version), 0) + 1 AS v FROM documents "
        "WHERE application_id = ? AND kind = ?",
        (args.application_id, args.kind),
    ).fetchone()
    version = row["v"]
    content = args.content
    if content is None and args.path:
        content = f"file://{args.path}"
    conn.execute(
        "INSERT INTO documents (application_id, kind, content, tone, version) "
        "VALUES (?, ?, ?, ?, ?)",
        (args.application_id, args.kind, content or "", args.tone, version),
    )
    if args.kind in ("cv", "cover_letter") and args.path:
        col = "cv_file" if args.kind == "cv" else "cover_letter_file"
        conn.execute(
            f"UPDATE applications SET {col} = ? WHERE id = ?",
            (Path(args.path).name, args.application_id),
        )
    conn.commit()
    print(json.dumps({"application_id": args.application_id, "kind": args.kind, "version": version}))


# --------------------------------------------------------------------------- #
# report-data  (for /html-report)
# --------------------------------------------------------------------------- #
def cmd_report_data(args):
    conn = connect(JOBS_DB)
    data = {
        "applications": _app_query(conn),
        "stats": [dict(r) for r in conn.execute("SELECT * FROM v_stats")],
        "pipeline": [dict(r) for r in conn.execute("SELECT * FROM v_pipeline")],
        "status_history": [
            dict(r)
            for r in conn.execute(
                "SELECT sh.*, a.title, c.name AS company FROM status_history sh "
                "JOIN applications a ON a.id = sh.application_id "
                "JOIN companies c ON c.id = a.company_id ORDER BY sh.changed_at"
            )
        ],
        "scraped_counts": {
            r["status"]: r["n"]
            for r in conn.execute("SELECT status, COUNT(*) AS n FROM scraped_jobs GROUP BY status")
        },
    }
    print(json.dumps(data, indent=2, ensure_ascii=False, default=str))


# --------------------------------------------------------------------------- #
# profile render
# --------------------------------------------------------------------------- #
PROFILE_LOCAL = REPO / "PROFILE.local.md"
CANDIDATE_MD = REPO / ".claude/skills/job-application-assistant/01-candidate-profile.md"
BEHAVIORAL_MD = REPO / ".claude/skills/job-application-assistant/02-behavioral-profile.md"
CV_MASTER = REPO / "cv/main_example.tex"

GEN_HEADER = "<!-- GENERATED by `python3 tools/db.py profile render` from db/profile.db. Do not edit by hand; edit the DB (via /setup or /expand) and re-render. -->\n"


def _tex_escape(text: str) -> str:
    if text is None:
        return ""
    repl = {
        "\\": r"\textbackslash{}", "&": r"\&", "%": r"\%", "$": r"\$",
        "#": r"\#", "_": r"\_", "{": r"\{", "}": r"\}", "~": r"\textasciitilde{}",
        "^": r"\textasciicircum{}",
    }
    return "".join(repl.get(c, c) for c in text)


def _ensure_source(pconn, locator):
    if not locator:
        return None
    row = pconn.execute("SELECT id FROM sources WHERE locator = ?", (locator,)).fetchone()
    if row:
        return row["id"]
    cur = pconn.execute(
        "INSERT INTO sources (source_type, locator, verification_status) VALUES (?, ?, ?)",
        ("stated", locator, "unverified"),
    )
    return cur.lastrowid


def cmd_profile_add(args):
    """Append one fact to profile.db and re-render. Used by the /apply and
    /interview 'write new facts back to the profile' standing rule."""
    pconn = connect(PROFILE_DB)
    sid = _ensure_source(pconn, args.source or "stated in conversation")
    kind = args.kind
    if kind == "skill":
        pconn.execute(
            "INSERT INTO skills (name, category, level, notes, source_id) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(name) DO UPDATE SET category=COALESCE(excluded.category, category), "
            "level=COALESCE(excluded.level, level), notes=COALESCE(excluded.notes, notes)",
            (args.name, args.category, args.level, args.text, sid),
        )
    elif kind == "note":
        pconn.execute(
            "INSERT INTO profile_notes (topic, content, source_id) VALUES (?, ?, ?)",
            (args.topic or "note", args.text, sid),
        )
    elif kind == "experience":
        pconn.execute(
            "INSERT INTO experience (employer, title, start_date, end_date, description, source_id) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (args.employer, args.name, args.start, args.end, args.text, sid),
        )
    elif kind == "project":
        pconn.execute(
            "INSERT INTO projects (name, description, technologies, url, source_id) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT(name) DO UPDATE SET "
            "description=COALESCE(excluded.description, description)",
            (args.name, args.text, args.technologies, args.url, sid),
        )
    elif kind == "publication":
        pconn.execute(
            "INSERT OR IGNORE INTO publications (title, url, published_date, source_id) "
            "VALUES (?, ?, ?, ?)",
            (args.name, args.url, args.start, sid),
        )
    elif kind == "education":
        pconn.execute(
            "INSERT INTO education (institution, degree, field, start_date, end_date, source_id) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (args.employer, args.name, args.field, args.start, args.end, sid),
        )
    elif kind == "language":
        pconn.execute(
            "INSERT INTO languages (name, level, source_id) VALUES (?, ?, ?) "
            "ON CONFLICT(name) DO UPDATE SET level=excluded.level, source_id=excluded.source_id",
            (args.name, args.level or args.text, sid),
        )
    else:
        sys.exit(f"error: unknown --kind {kind}")
    pconn.commit()
    print(json.dumps({"added": kind}))
    cmd_profile_render(args)


def cmd_profile_render(args):
    for target in (PROFILE_LOCAL, CANDIDATE_MD, BEHAVIORAL_MD, CV_MASTER):
        target.parent.mkdir(parents=True, exist_ok=True)
    pconn = connect(PROFILE_DB)
    cand = pconn.execute("SELECT * FROM candidate LIMIT 1").fetchone()
    if cand is None:
        sys.exit("error: profile.db has no candidate row; run /setup first.")
    cand = dict(cand)
    skills = [dict(r) for r in pconn.execute("SELECT * FROM skills ORDER BY category, name")]
    experience = [dict(r) for r in pconn.execute(
        "SELECT * FROM experience ORDER BY COALESCE(end_date,'9999') DESC, start_date DESC")]
    projects = [dict(r) for r in pconn.execute("SELECT * FROM projects ORDER BY name")]
    has_edu = pconn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='education'").fetchone()
    education = [dict(r) for r in pconn.execute(
        "SELECT * FROM education ORDER BY COALESCE(end_date,'') DESC")] if has_edu else []
    has_lang = pconn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='languages'").fetchone()
    languages = [dict(r) for r in pconn.execute(
        "SELECT * FROM languages ORDER BY id")] if has_lang else []
    pubs = [dict(r) for r in pconn.execute(
        "SELECT * FROM publications ORDER BY COALESCE(published_date,'') DESC")]
    notes = [dict(r) for r in pconn.execute("SELECT * FROM profile_notes ORDER BY topic")]
    sources = {r["id"]: dict(r) for r in pconn.execute("SELECT * FROM sources")}

    def src_tag(source_id):
        s = sources.get(source_id)
        if not s:
            return ""
        return f"  _[source: {s['locator']} — {s['verification_status']}]_"

    # ---- PROFILE.local.md -------------------------------------------------- #
    L = [GEN_HEADER, f"# Candidate Profile — {cand['full_name']}\n"]
    L.append("## Identity\n")
    L.append(f"- **Name:** {cand['full_name']}")
    if cand.get("preferred_name"):
        L.append(f"- **Preferred name:** {cand['preferred_name']}")
    L.append(f"- **Email:** {cand.get('email') or '(not set)'}")
    L.append(f"- **Location:** {cand.get('location') or '(not set)'}")
    if cand.get("target_regions"):
        L.append(f"- **Target regions:** {cand['target_regions']}")
    if cand.get("target_work_mode"):
        L.append(f"- **Work mode:** {cand['target_work_mode']}")
    if cand.get("salary_reference_eur"):
        L.append(f"- **Salary reference:** EUR {cand['salary_reference_eur']:,}/year")
    L.append("")
    if cand.get("summary"):
        L.append("## Summary\n")
        L.append(cand["summary"] + "\n")

    # Languages table — the framework's Language Gate (04-job-evaluation.md)
    # matches postings against exactly this table.
    L.append("## Languages\n")
    if languages:
        L.append("| Language | Level |")
        L.append("|----------|-------|")
        for lg in languages:
            L.append(f"| {lg['name']} | {lg['level']} |")
    else:
        L.append("_No languages recorded. Add rows to `profile.db` `languages`._")
    L.append("")

    L.append("## Skills\n")
    by_cat: dict[str, list] = {}
    for s in skills:
        by_cat.setdefault(s.get("category") or "Other", []).append(s)
    for cat, items in by_cat.items():
        L.append(f"### {cat}\n")
        for s in items:
            line = f"- **{s['name']}**"
            if s.get("level"):
                line += f" ({s['level']})"
            if s.get("notes"):
                line += f" — {s['notes']}"
            L.append(line + src_tag(s.get("source_id")))
        L.append("")

    L.append("## Experience\n")
    if experience:
        for e in experience:
            span = f"{e.get('start_date') or '?'} – {e.get('end_date') or 'Present'}"
            L.append(f"### {e['title']} — {e['employer']} ({span})\n")
            if e.get("description"):
                L.append(e["description"])
            L.append(src_tag(e.get("source_id")).strip() or "")
            L.append("")
    else:
        L.append("_No structured experience rows yet. Run `/setup` to populate "
                 "`profile.db.experience` from your CV._\n")

    if projects:
        L.append("## Projects\n")
        for p in projects:
            line = f"- **{p['name']}**"
            if p.get("description"):
                line += f" — {p['description']}"
            if p.get("technologies"):
                line += f" _(tech: {p['technologies']})_"
            L.append(line + src_tag(p.get("source_id")))
        L.append("")

    if education:
        L.append("## Education\n")
        for ed in education:
            span = f"{ed.get('start_date') or ''}–{ed.get('end_date') or ''}".strip("–")
            line = f"- **{ed.get('degree') or ''}"
            if ed.get("field"):
                line += f" in {ed['field']}"
            line += f"** — {ed['institution']}"
            if span:
                line += f" ({span})"
            if ed.get("notes"):
                line += f". {ed['notes']}"
            L.append(line + src_tag(ed.get("source_id")))
        L.append("")

    if pubs:
        L.append("## Publications\n")
        for p in pubs:
            line = f"- {p['title']}"
            if p.get("published_date"):
                line += f" ({p['published_date']})"
            if p.get("url"):
                line += f" — {p['url']}"
            L.append(line + src_tag(p.get("source_id")))
        L.append("")

    L.append("## Policy notes\n")
    for n in notes:
        L.append(f"- **{n['topic']}:** {n['content']}")
    L.append("")

    PROFILE_LOCAL.write_text("\n".join(L))

    # ---- 01-candidate-profile.md  (structured mirror the audit reads) ----- #
    CANDIDATE_MD.write_text("\n".join(L))

    # ---- 02-behavioral-profile.md --------------------------------------- #
    B = [GEN_HEADER, "# Behavioral Profile\n"]
    beh_topics = ("behavioral", "voice", "career_target", "profile_policy", "work_style")
    grouped: dict[str, list] = {}
    for n in notes:
        if n["topic"] in beh_topics or n["topic"].startswith("behav"):
            grouped.setdefault(n["topic"], []).append(n)
    if grouped:
        for topic, items in grouped.items():
            heading = {"behavioral": "Traits & working style", "voice": "Voice & tone",
                       "career_target": "Career target", "profile_policy": "Profile policy",
                       }.get(topic, topic.replace("_", " ").title())
            B.append(f"## {heading}\n")
            for n in items:
                B.append(f"- {n['content']}" + src_tag(n.get("source_id")))
            B.append("")
    else:
        B.append("_No behavioral notes in profile.db yet. Add rows to "
                 "`profile_notes` with topic 'behavioral' via /setup or /expand._\n")
    BEHAVIORAL_MD.write_text("\n".join(B))

    # ---- cv/main_example.tex  (master CV) ------------------------------- #
    _render_master_cv(cand, skills, experience, projects, education, languages, pubs)

    # ---- CLAUDE.md § Candidate Profile (in-place section replace) ------- #
    claude_patched = _patch_claude_md("\n".join(L))

    print(json.dumps({
        "wrote": [str(p.relative_to(REPO)) for p in (PROFILE_LOCAL, CANDIDATE_MD, BEHAVIORAL_MD, CV_MASTER)]
                 + (["CLAUDE.md § Candidate Profile"] if claude_patched else []),
        "skills": len(skills), "experience": len(experience),
        "projects": len(projects), "publications": len(pubs),
    }))


CLAUDE_MD = REPO / "CLAUDE.md"


def _patch_claude_md(profile_body: str) -> bool:
    """Replace the body of CLAUDE.md's '## Candidate Profile' section in place.

    CLAUDE.md stays tracked (it carries framework rules); run
    `git update-index --skip-worktree CLAUDE.md` after the first render so this
    local edit never gets committed.
    """
    if not CLAUDE_MD.exists():
        return False
    text = CLAUDE_MD.read_text()
    lines = text.splitlines()
    start = end = None
    for i, ln in enumerate(lines):
        if ln.strip() == "## Candidate Profile":
            start = i
        elif start is not None and ln.startswith("## Repo Structure"):
            end = i
            break
    if start is None or end is None:
        return False
    # Demote the rendered body's headings so nothing collides with CLAUDE.md's
    # own '## ' structure, and drop the generator comment + leading H1.
    body_lines = []
    for ln in profile_body.splitlines():
        if ln.startswith("<!--") or ln.startswith("# Candidate Profile"):
            continue
        if ln.startswith("### "):
            ln = "##### " + ln[4:]
        elif ln.startswith("## "):
            ln = "#### " + ln[3:]
        body_lines.append(ln)
    marker = "<!-- rendered from db/profile.db by `tools/db.py profile render` - local only, do not commit -->"
    new = lines[: start + 1] + ["", marker, ""] + [l for l in "\n".join(body_lines).strip().splitlines()] + ["", ""] + lines[end:]
    CLAUDE_MD.write_text("\n".join(new) + ("\n" if text.endswith("\n") else ""))
    return True


def _render_master_cv(cand, skills, experience, projects, education, languages, pubs):
    name = cand["full_name"].split()
    first, last = name[0], " ".join(name[1:]) or name[0]
    by_cat: dict[str, list] = {}
    for s in skills:
        by_cat.setdefault(s.get("category") or "Skills", []).append(s["name"])

    out = [
        "%% Master CV — GENERATED from db/profile.db by tools/db.py profile render.",
        "%% Do not hand-edit; edit the DB (via /setup or /expand) and re-render.",
        "%% Compile with: lualatex main_example.tex",
        "",
        r"\documentclass[11pt,a4paper,sans]{moderncv}",
        r"\moderncvstyle{banking}",
        r"\moderncvcolor{blue}",
        r"\renewcommand*{\namefont}{\fontsize{34}{36}\bfseries\upshape}",
        r"\colorlet{firstnamecolor}{color1}",
        r"\colorlet{lastnamecolor}{color1}",
        r"\colorlet{namecolor}{color1}",
        r"\renewcommand*{\sectionstyle}[1]{{\sectionfont\color{color1}#1}}",
        r"\usepackage[utf8]{inputenc}",
        r"\AtEndPreamble{\hypersetup{colorlinks=true,linkcolor=blue,urlcolor=blue,"
        f"pdftitle={{{_tex_escape(cand['full_name'])} - CV}},pdfpagemode=UseNone}}}}",
        r"\usepackage[scale=0.80]{geometry}",
        r"\usepackage{import}",
        "",
        f"\\name{{{_tex_escape(first)}}}{{{_tex_escape(last)}}}",
    ]
    if cand.get("email"):
        out.append(f"\\email{{{_tex_escape(cand['email'])}}}")
    out += [
        "",
        r"\begin{document}",
        r"\makecvtitle",
        "",
    ]
    if cand.get("summary"):
        out += [r"\vspace{6pt}", r"\small{" + _tex_escape(cand["summary"]) + "}", ""]

    out += [r"\section{Core Competencies}", r"\begin{itemize}"]
    for cat, names in by_cat.items():
        out.append(f"\\item \\textbf{{{_tex_escape(cat)}}}: " + _tex_escape(", ".join(names)))
    out += [r"\end{itemize}", ""]

    if experience:
        out += [r"\section{Professional Experience}", r"\begin{itemize}"]
        for e in experience:
            span = f"{e.get('start_date') or ''}--{e.get('end_date') or 'Present'}"
            body = ""
            if e.get("description"):
                bullets = [b.strip("-• ").strip() for b in e["description"].splitlines() if b.strip()]
                if bullets:
                    body = (r"\vspace{1pt}\begin{itemize}"
                            + "".join(f"\\item {{{_tex_escape(b)}}}" for b in bullets)
                            + r"\end{itemize}")
            out.append(
                f"\\item{{\\cventry{{{_tex_escape(span)}}}{{{_tex_escape(e['title'])}}}"
                f"{{{_tex_escape(e['employer'])}}}{{}}{{}}{{{body}}}}}"
            )
            out.append(r"\vspace{3pt}")
        out += [r"\end{itemize}", ""]

    if languages:
        langs = ", ".join(f"{lg['name']} ({lg['level']})" for lg in languages)
        out += [r"\section{Languages}", r"\begin{itemize}",
                "\\item {" + _tex_escape(langs) + "}",
                r"\end{itemize}", ""]

    if education:
        out += [r"\section{Education}", r"\begin{itemize}"]
        for ed in education:
            span = f"{ed.get('start_date') or ''}--{ed.get('end_date') or ''}".strip("-")
            deg = _tex_escape((ed.get("degree") or "") + (f" in {ed['field']}" if ed.get("field") else ""))
            out.append(
                f"\\item{{\\cventry{{{_tex_escape(span)}}}{{{deg}}}"
                f"{{{_tex_escape(ed['institution'])}}}{{}}{{}}{{{_tex_escape(ed.get('notes') or '')}}}}}"
            )
        out += [r"\end{itemize}", ""]

    if projects:
        out += [r"\section{Selected Projects}", r"\begin{itemize}"]
        for p in projects:
            desc = _tex_escape(p.get("description") or "")
            out.append(f"\\item \\textbf{{{_tex_escape(p['name'])}}}: {desc}")
        out += [r"\end{itemize}", ""]

    if pubs:
        out += [r"\section{Publications}", r"\begin{itemize}"]
        for p in pubs:
            line = _tex_escape(p["title"])
            if p.get("published_date"):
                line += f" ({_tex_escape(str(p['published_date']))})"
            out.append(f"\\item {{{line}}}")
        out += [r"\end{itemize}", ""]

    out += [r"\section{References}", r"\begin{itemize}", r"\item{Available upon request.}",
            r"\end{itemize}", "", r"\end{document}", ""]
    CV_MASTER.write_text("\n".join(out))


# --------------------------------------------------------------------------- #
# argparse
# --------------------------------------------------------------------------- #
def build_parser():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("migrate", help="apply pending db/migrations/*.sql").set_defaults(func=cmd_migrate)

    # scraped ----------------------------------------------------------------
    sc = sub.add_parser("scraped", help="scraped_jobs table (/scrape, /rank)")
    scs = sc.add_subparsers(dest="sub", required=True)
    u = scs.add_parser("upsert"); u.add_argument("--json", required=True); u.set_defaults(func=cmd_scraped_upsert)
    l = scs.add_parser("list"); l.add_argument("--status"); l.add_argument("--json", action="store_true"); l.set_defaults(func=cmd_scraped_list)
    r = scs.add_parser("mark-ranked")
    r.add_argument("--dedup-key", required=True)
    r.add_argument("--score", type=int); r.add_argument("--verdict")
    r.add_argument("--location-verdict"); r.add_argument("--language-gate")
    r.add_argument("--language-note")
    r.add_argument("--strength", action="append"); r.add_argument("--gap", action="append")
    r.set_defaults(func=cmd_scraped_mark_ranked)
    e = scs.add_parser("mark-expired"); e.add_argument("--dedup-key", action="append", required=True); e.set_defaults(func=cmd_scraped_mark_expired)
    pr = scs.add_parser("promote"); pr.add_argument("--dedup-key", required=True); pr.add_argument("--application-id", type=int, required=True); pr.set_defaults(func=cmd_scraped_promote)

    # company --------------------------------------------------------------
    co = sub.add_parser("company"); cos = co.add_subparsers(dest="sub", required=True)
    g = cos.add_parser("get-or-create"); g.add_argument("--name", required=True)
    g.add_argument("--website"); g.add_argument("--location"); g.set_defaults(func=cmd_company_get_or_create)

    # app -----------------------------------------------------------------
    ap = sub.add_parser("app"); aps = ap.add_subparsers(dest="sub", required=True)
    a = aps.add_parser("add")
    a.add_argument("--company"); a.add_argument("--company-id", type=int)
    a.add_argument("--json")
    for f in APP_FIELDS:
        a.add_argument(f"--{f.replace('_', '-')}")
    a.set_defaults(func=cmd_app_add)
    up = aps.add_parser("update"); up.add_argument("--id", type=int, required=True); up.add_argument("--note")
    for f in APP_FIELDS:
        up.add_argument(f"--{f.replace('_', '-')}")
    up.set_defaults(func=cmd_app_update)
    ge = aps.add_parser("get"); ge.add_argument("--id", type=int, required=True); ge.add_argument("--json", action="store_true"); ge.set_defaults(func=cmd_app_get)
    li = aps.add_parser("list"); li.add_argument("--status"); li.add_argument("--open", action="store_true"); li.add_argument("--json", action="store_true"); li.set_defaults(func=cmd_app_list)
    du = aps.add_parser("due"); du.add_argument("--json", action="store_true"); du.set_defaults(func=cmd_app_due)

    # interview ---------------------------------------------------------
    iv = sub.add_parser("interview"); ivs = iv.add_subparsers(dest="sub", required=True)
    ia = ivs.add_parser("add"); ia.add_argument("--application-id", type=int, required=True)
    ia.add_argument("--type"); ia.add_argument("--scheduled-at"); ia.add_argument("--contact-name")
    ia.add_argument("--contact-email"); ia.add_argument("--prep-notes"); ia.set_defaults(func=cmd_interview_add)
    iq = ivs.add_parser("add-question"); iq.add_argument("--interview-id", type=int, required=True)
    iq.add_argument("--question", required=True); iq.add_argument("--answer"); iq.add_argument("--sort-order", type=int)
    iq.set_defaults(func=cmd_interview_add_question)
    il = ivs.add_parser("list"); il.add_argument("--application-id", type=int, required=True); il.add_argument("--json", action="store_true"); il.set_defaults(func=cmd_interview_list)

    # doc --------------------------------------------------------------
    dc = sub.add_parser("doc"); dcs = dc.add_subparsers(dest="sub", required=True)
    dr = dcs.add_parser("record"); dr.add_argument("--application-id", type=int, required=True)
    dr.add_argument("--kind", required=True, choices=["cv", "cover_letter", "outreach", "note", "posting"])
    dr.add_argument("--path"); dr.add_argument("--content"); dr.add_argument("--tone")
    dr.set_defaults(func=cmd_doc_record)

    # report-data ----------------------------------------------------
    sub.add_parser("report-data", help="JSON blob for /html-report").set_defaults(func=cmd_report_data)

    # profile ------------------------------------------------------
    pf = sub.add_parser("profile"); pfs = pf.add_subparsers(dest="sub", required=True)
    pfs.add_parser("render", help="regenerate profile files from profile.db").set_defaults(func=cmd_profile_render)
    pa = pfs.add_parser("add", help="append one fact to profile.db and re-render")
    pa.add_argument("--kind", required=True,
                    choices=["skill", "note", "experience", "project", "publication",
                             "education", "language"])
    pa.add_argument("--name", help="skill/project/publication name, experience or education title/degree")
    pa.add_argument("--text", help="notes / description / content")
    pa.add_argument("--topic"); pa.add_argument("--category"); pa.add_argument("--level")
    pa.add_argument("--employer", help="experience employer / education institution")
    pa.add_argument("--field"); pa.add_argument("--start"); pa.add_argument("--end")
    pa.add_argument("--technologies"); pa.add_argument("--url")
    pa.add_argument("--source", help="where the fact came from (becomes a sources row)")
    pa.set_defaults(func=cmd_profile_add)

    return p


def main():
    args = build_parser().parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
