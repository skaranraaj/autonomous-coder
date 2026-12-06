"""
store.py — SQLite storage for sessions, agent messages, scores,
           eval metrics, and screenshots.
"""

from contextlib import contextmanager
import sqlite3, json, os, datetime
from typing import Optional

DB_PATH = os.environ.get("DB_PATH", "coder_sessions.db")


# def get_conn():
#     conn = sqlite3.connect(DB_PATH)
#     conn.row_factory = sqlite3.Row
#     return conn

@contextmanager
def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()  # Auto-commit if no exceptions occurred
    except Exception:
        conn.rollback() # Rollback on error
        raise
    finally:
        conn.close() 

def init_db():
    with get_conn() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS sessions (
            id          TEXT PRIMARY KEY,
            task        TEXT NOT NULL,
            mode        TEXT NOT NULL,
            task_dir    TEXT,
            status      TEXT DEFAULT 'running',
            created_at  TEXT NOT NULL,
            updated_at  TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS agent_messages (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id  TEXT NOT NULL,
            agent       TEXT NOT NULL,
            role        TEXT NOT NULL,
            content     TEXT NOT NULL,
            iteration   INTEGER DEFAULT 0,
            ts          TEXT NOT NULL,
            FOREIGN KEY(session_id) REFERENCES sessions(id)
        );

        CREATE TABLE IF NOT EXISTS scores (
            id                INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id        TEXT NOT NULL,
            iteration         INTEGER NOT NULL,
            goal_score        REAL,
            code_quality      REAL,
            ui_fidelity       REAL,
            iteration_penalty REAL,
            total             REAL,
            notes             TEXT,
            ts                TEXT NOT NULL,
            FOREIGN KEY(session_id) REFERENCES sessions(id)
        );

        CREATE TABLE IF NOT EXISTS eval_metrics (
            id                  INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id          TEXT NOT NULL,
            iteration           INTEGER NOT NULL,
            groundedness_score  REAL DEFAULT 0,
            hallucination_score REAL DEFAULT 0,
            recall_score        REAL DEFAULT 0,
            coherence_score     REAL DEFAULT 0,
            bias_score          REAL DEFAULT 100,
            safety_score        REAL DEFAULT 100,
            guardrail_pass      INTEGER DEFAULT 1,
            supervisor_alignment REAL DEFAULT 0,
            eval_total          REAL DEFAULT 0,
            raw_json            TEXT,
            ts                  TEXT NOT NULL,
            FOREIGN KEY(session_id) REFERENCES sessions(id)
        );

        CREATE TABLE IF NOT EXISTS screenshots (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id  TEXT NOT NULL,
            iteration   INTEGER NOT NULL,
            path        TEXT NOT NULL,
            annotation  TEXT,
            ts          TEXT NOT NULL,
            FOREIGN KEY(session_id) REFERENCES sessions(id)
        );
        """)


def now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


# ── Sessions ──────────────────────────────────────────────────────────────────

def create_session(session_id: str, task: str, mode: str,
                   task_dir: Optional[str] = None):
    with get_conn() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO sessions (id, task, mode, task_dir, status, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (session_id, task, mode, task_dir, "running", now(), now())
        )

def set_session_name(session_id: str, name: str):
    with get_conn() as conn:
        conn.execute(
            "UPDATE sessions SET name=? WHERE id=?", (name, session_id)
        )

def update_session(session_id: str, **kwargs):
    sets = ", ".join(f"{k}=?" for k in kwargs)
    vals = list(kwargs.values()) + [now(), session_id]
    with get_conn() as conn:
        conn.execute(
            f"UPDATE sessions SET {sets}, updated_at=? WHERE id=?", vals
        )


def get_sessions() -> list:
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM sessions ORDER BY created_at DESC"
        ).fetchall()


# ── Agent messages ─────────────────────────────────────────────────────────────

def log_message(session_id: str, agent: str, role: str,
                content: str, iteration: int = 0):
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO agent_messages"
            "(session_id,agent,role,content,iteration,ts) "
            "VALUES (?,?,?,?,?,?)",
            (session_id, agent, role, content[:10000], iteration, now())
        )


def get_messages(session_id: str) -> list:
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM agent_messages WHERE session_id=? ORDER BY id",
            (session_id,)
        ).fetchall()


# ── Scores ─────────────────────────────────────────────────────────────────────

def log_score(session_id: str, iteration: int,
              goal: float, quality: float, ui: float,
              penalty: float, notes: str = "") -> float:
    total = round(goal * 0.4 + quality * 0.3 + ui * 0.2 + penalty * 0.1, 2)
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO scores"
            "(session_id,iteration,goal_score,code_quality,"
            "ui_fidelity,iteration_penalty,total,notes,ts) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (session_id, iteration, goal, quality,
             ui, penalty, total, notes, now())
        )
    return total


def get_scores(session_id: str) -> list:
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM scores WHERE session_id=? ORDER BY iteration",
            (session_id,)
        ).fetchall()


# ── Eval metrics ───────────────────────────────────────────────────────────────

def log_eval(session_id: str, iteration: int, metrics) -> None:
    d = metrics.to_dict()
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO eval_metrics("
            "session_id,iteration,groundedness_score,hallucination_score,"
            "recall_score,coherence_score,bias_score,safety_score,"
            "guardrail_pass,supervisor_alignment,eval_total,raw_json,ts) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                session_id, iteration,
                d.get("groundedness_score", 0),
                d.get("hallucination_score", 0),
                d.get("recall_score", 0),
                d.get("coherence_score", 0),
                d.get("bias_score", 100),
                d.get("safety_score", 100),
                int(d.get("guardrail_pass", True)),
                d.get("supervisor_alignment", 0),
                d.get("eval_total", 0),
                json.dumps(d),
                now()
            )
        )


def get_evals(session_id: str) -> list:
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM eval_metrics WHERE session_id=? ORDER BY iteration",
            (session_id,)
        ).fetchall()


# ── Screenshots ────────────────────────────────────────────────────────────────

def log_screenshot(session_id: str, iteration: int,
                   path: str, annotation: str = ""):
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO screenshots"
            "(session_id,iteration,path,annotation,ts) "
            "VALUES (?,?,?,?,?)",
            (session_id, iteration, path, annotation, now())
        )


def get_screenshots(session_id: str) -> list:
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM screenshots WHERE session_id=? ORDER BY id",
            (session_id,)
        ).fetchall()


init_db()


# ── Task file registry ────────────────────────────────────────────────────────

def _ensure_extra_tables():
    with get_conn() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS task_files (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id  TEXT NOT NULL,
                filename    TEXT NOT NULL,
                filepath    TEXT NOT NULL,
                language    TEXT DEFAULT 'text',
                label       TEXT DEFAULT 'generated',
                iteration   INTEGER DEFAULT 0,
                ts          TEXT NOT NULL,
                FOREIGN KEY(session_id) REFERENCES sessions(id)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS session_context (
                session_id   TEXT PRIMARY KEY,
                context_json TEXT NOT NULL,
                updated_at   TEXT NOT NULL
            )
        """)

        # Migration: add 'name' column to sessions if it doesn't exist
        cols = [r[1] for r in conn.execute("PRAGMA table_info(sessions)").fetchall()]
        if "name" not in cols:
            conn.execute("ALTER TABLE sessions ADD COLUMN name TEXT")

_ensure_extra_tables()


def upsert_task_file(session_id, filename, filepath, language="text", label="generated", iteration=0):
    with get_conn() as conn:
        existing = conn.execute(
            "SELECT id FROM task_files WHERE session_id=? AND filename=?",
            (session_id, filename)
        ).fetchone()
        if existing:
            conn.execute(
                "UPDATE task_files SET filepath=?,language=?,label=?,iteration=?,ts=? "
                "WHERE session_id=? AND filename=?",
                (filepath, language, label, iteration, now(), session_id, filename)
            )
        else:
            conn.execute(
                "INSERT INTO task_files(session_id,filename,filepath,language,label,iteration,ts) "
                "VALUES (?,?,?,?,?,?,?)",
                (session_id, filename, filepath, language, label, iteration, now())
            )


def get_task_files(session_id):
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM task_files WHERE session_id=? ORDER BY id",
            (session_id,)
        ).fetchall()


def delete_task_file_record(session_id, filename):
    with get_conn() as conn:
        row = conn.execute(
            "SELECT filepath FROM task_files WHERE session_id=? AND filename=?",
            (session_id, filename)
        ).fetchone()
        conn.execute(
            "DELETE FROM task_files WHERE session_id=? AND filename=?",
            (session_id, filename)
        )
        return row["filepath"] if row else None


def delete_session(session_id):
    with get_conn() as conn:
        for table in ["task_files", "agent_messages", "scores",
                       "eval_metrics", "screenshots", "session_context"]:
            try:
                conn.execute(f"DELETE FROM {table} WHERE session_id=?", (session_id,))
            except Exception:
                pass
        conn.execute("DELETE FROM sessions WHERE id=?", (session_id,))


def save_session_context(session_id, context):
    import json as _j
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO session_context(session_id, context_json, updated_at) "
            "VALUES (?,?,?) ON CONFLICT(session_id) DO UPDATE SET "
            "context_json=excluded.context_json, updated_at=excluded.updated_at",
            (session_id, _j.dumps(context), now())
        )


def load_session_context(session_id):
    import json as _j
    with get_conn() as conn:
        row = conn.execute(
            "SELECT context_json FROM session_context WHERE session_id=?",
            (session_id,)
        ).fetchone()
    return _j.loads(row["context_json"]) if row else {}