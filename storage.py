"""
SQLite persistence for Provenance Guard.

Tables:
  - submissions: current state of each analyzed piece of content (incl. status).
  - audit_log:   append-only structured record of every decision and appeal.
  - creators:    "verified human" certificates (provenance-certificate stretch).
  - challenges:  open verification challenges issued to creators.

The audit log is never updated in place — appeals add a NEW row, so the original
classification and the appeal are both permanently visible (required by the spec).
"""

import json
import uuid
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
                content_type TEXT,
                text         TEXT,
                attribution  TEXT,
                confidence   REAL,
                ai_likelihood REAL,
                llm_score    REAL,
                stylo_score  REAL,
                marker_score REAL,
                signals_json TEXT,
                status       TEXT,
                created_at   TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS audit_log (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                content_id    TEXT,
                creator_id    TEXT,
                content_type  TEXT,
                timestamp     TEXT,
                event_type    TEXT,
                attribution   TEXT,
                confidence    REAL,
                ai_likelihood REAL,
                llm_score     REAL,
                stylo_score   REAL,
                marker_score  REAL,
                signals_json  TEXT,
                status        TEXT,
                appeal_reasoning TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS creators (
                creator_id     TEXT PRIMARY KEY,
                verified       INTEGER DEFAULT 0,
                verified_at    TEXT,
                certificate_id TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS challenges (
                challenge_id TEXT PRIMARY KEY,
                creator_id   TEXT,
                prompt       TEXT,
                created_at   TEXT,
                used         INTEGER DEFAULT 0
            )
        """)


# --------------------------------------------------------------------------- #
# Submissions + audit log
# --------------------------------------------------------------------------- #
def save_submission(content_id, creator_id, text, result):
    s = result["signals"]
    with _connect() as conn:
        conn.execute(
            """INSERT INTO submissions VALUES
               (:content_id,:creator_id,:content_type,:text,:attribution,:confidence,
                :ai_likelihood,:llm_score,:stylo_score,:marker_score,:signals_json,
                :status,:created_at)""",
            {
                "content_id": content_id,
                "creator_id": creator_id,
                "content_type": result.get("content_type", "text"),
                "text": text,
                "attribution": result["attribution"],
                "confidence": result["confidence"],
                "ai_likelihood": result["ai_likelihood"],
                "llm_score": s.get("llm"),
                "stylo_score": s.get("stylometry"),
                "marker_score": s.get("markers"),
                "signals_json": json.dumps(s),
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
               (content_id,creator_id,content_type,timestamp,event_type,attribution,
                confidence,ai_likelihood,llm_score,stylo_score,marker_score,signals_json,
                status,appeal_reasoning)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                content_id, creator_id, (result or {}).get("content_type", "text"),
                _now(), event_type,
                (result or {}).get("attribution"),
                (result or {}).get("confidence"),
                (result or {}).get("ai_likelihood"),
                s.get("llm"), s.get("stylometry"), s.get("markers"),
                json.dumps(s) if s else None,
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
    """What a human reviewer sees: submissions under review + their appeals."""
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


# --------------------------------------------------------------------------- #
# Provenance certificate (verified-human) + challenges
# --------------------------------------------------------------------------- #
def create_challenge(creator_id, prompt):
    challenge_id = str(uuid.uuid4())
    with _connect() as conn:
        conn.execute(
            "INSERT INTO challenges VALUES (?,?,?,?,0)",
            (challenge_id, creator_id, prompt, _now()),
        )
    return challenge_id


def get_challenge(challenge_id):
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM challenges WHERE challenge_id = ?", (challenge_id,)
        ).fetchone()
    return dict(row) if row else None


def use_challenge(challenge_id):
    with _connect() as conn:
        conn.execute("UPDATE challenges SET used = 1 WHERE challenge_id = ?",
                     (challenge_id,))


def verify_creator(creator_id):
    """Issue a verified-human certificate. Returns the certificate id."""
    cert_id = "CERT-" + uuid.uuid4().hex[:12].upper()
    with _connect() as conn:
        conn.execute(
            "INSERT INTO creators (creator_id, verified, verified_at, certificate_id) "
            "VALUES (?,1,?,?) "
            "ON CONFLICT(creator_id) DO UPDATE SET "
            "verified=1, verified_at=excluded.verified_at, certificate_id=excluded.certificate_id",
            (creator_id, _now(), cert_id),
        )
    return cert_id


def get_creator(creator_id):
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM creators WHERE creator_id = ?", (creator_id,)
        ).fetchone()
    return dict(row) if row else None


# --------------------------------------------------------------------------- #
# Analytics dashboard
# --------------------------------------------------------------------------- #
def analytics():
    with _connect() as conn:
        total = conn.execute("SELECT COUNT(*) c FROM submissions").fetchone()["c"]
        by_attr = {
            r["attribution"]: r["c"] for r in conn.execute(
                "SELECT attribution, COUNT(*) c FROM submissions GROUP BY attribution"
            )
        }
        by_type = {
            r["content_type"]: r["c"] for r in conn.execute(
                "SELECT content_type, COUNT(*) c FROM submissions GROUP BY content_type"
            )
        }
        appeals = conn.execute(
            "SELECT COUNT(*) c FROM audit_log WHERE event_type = 'appeal'"
        ).fetchone()["c"]
        avg_conf = conn.execute(
            "SELECT AVG(confidence) a FROM submissions"
        ).fetchone()["a"]
        verified = conn.execute(
            "SELECT COUNT(*) c FROM creators WHERE verified = 1"
        ).fetchone()["c"]

    ai = by_attr.get("likely_ai", 0)
    human = by_attr.get("likely_human", 0)
    return {
        "total_submissions": total,
        # Metric 1 — detection pattern (verdict distribution + AI:human ratio)
        "verdict_counts": {
            "likely_ai": ai,
            "uncertain": by_attr.get("uncertain", 0),
            "likely_human": human,
        },
        "ai_to_human_ratio": round(ai / human, 3) if human else None,
        # Metric 2 — appeal rate (appeals per classified submission)
        "appeal_rate": round(appeals / total, 3) if total else 0.0,
        "appeals_filed": appeals,
        # Metric 3 — average confidence across all verdicts
        "avg_confidence": round(avg_conf, 3) if avg_conf is not None else None,
        # Extra — multi-modal + certificate coverage
        "submissions_by_content_type": by_type,
        "verified_creators": verified,
    }
