"""
SQLite persistence for Provenance Guard.

Two tables:
  - submissions: the current state of each analyzed piece of content (incl. status).
  - audit_log:   an append-only structured record of every decision and appeal.

The audit log is never updated in place — appeals add a NEW row, so the original
classification and the appeal are both permanently visible (required by the spec).
"""

import sqlite3
from datetime import datetime, timezone

DB_PATH = "provenance.db"


def _now():
    return datetime.now(timezone.utc).isoformat()


def _connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with _connect() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS submissions (
                content_id   TEXT PRIMARY KEY,
                creator_id   TEXT,
                text         TEXT,
                attribution  TEXT,
                confidence   REAL,
                ai_likelihood REAL,
                llm_score    REAL,
                stylo_score  REAL,
                marker_score REAL,
                status       TEXT,
                created_at   TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS audit_log (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                content_id    TEXT,
                creator_id    TEXT,
                timestamp     TEXT,
                event_type    TEXT,
                attribution   TEXT,
                confidence    REAL,
                ai_likelihood REAL,
                llm_score     REAL,
                stylo_score   REAL,
                marker_score  REAL,
                status        TEXT,
                appeal_reasoning TEXT
            )
        """)


def save_submission(content_id, creator_id, text, result):
    s = result["signals"]
    with _connect() as conn:
        conn.execute(
            """INSERT INTO submissions VALUES
               (:content_id,:creator_id,:text,:attribution,:confidence,:ai_likelihood,
                :llm_score,:stylo_score,:marker_score,:status,:created_at)""",
            {
                "content_id": content_id,
                "creator_id": creator_id,
                "text": text,
                "attribution": result["attribution"],
                "confidence": result["confidence"],
                "ai_likelihood": result["ai_likelihood"],
                "llm_score": s.get("llm"),
                "stylo_score": s.get("stylometry"),
                "marker_score": s.get("markers"),
                "status": "classified",
                "created_at": _now(),
            },
        )


def log_event(content_id, creator_id, event_type, result=None,
              status=None, appeal_reasoning=None):
    s = (result or {}).get("signals", {})
    with _connect() as conn:
        conn.execute(
            """INSERT INTO audit_log
               (content_id,creator_id,timestamp,event_type,attribution,confidence,
                ai_likelihood,llm_score,stylo_score,marker_score,status,appeal_reasoning)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                content_id, creator_id, _now(), event_type,
                (result or {}).get("attribution"),
                (result or {}).get("confidence"),
                (result or {}).get("ai_likelihood"),
                s.get("llm"), s.get("stylometry"), s.get("markers"),
                status, appeal_reasoning,
            ),
        )


def get_submission(content_id):
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM submissions WHERE content_id = ?", (content_id,)
        ).fetchone()
    return dict(row) if row else None


def set_status(content_id, status):
    with _connect() as conn:
        conn.execute(
            "UPDATE submissions SET status = ? WHERE content_id = ?",
            (status, content_id),
        )


def read_log(limit=50):
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


def appeal_queue():
    """What a human reviewer sees: submissions currently under review + their appeals."""
    with _connect() as conn:
        subs = conn.execute(
            "SELECT * FROM submissions WHERE status = 'under_review' ORDER BY created_at DESC"
        ).fetchall()
        out = []
        for sub in subs:
            appeals = conn.execute(
                "SELECT timestamp, appeal_reasoning FROM audit_log "
                "WHERE content_id = ? AND event_type = 'appeal' ORDER BY id DESC",
                (sub["content_id"],),
            ).fetchall()
            item = dict(sub)
            item["appeals"] = [dict(a) for a in appeals]
            out.append(item)
    return out
