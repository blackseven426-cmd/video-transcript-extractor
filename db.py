import os
import time
import sqlite3
from config import DB_PATH


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def db_conn():
    db_dir = os.path.dirname(os.path.abspath(DB_PATH))
    os.makedirs(db_dir, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with db_conn() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS tasks (
                id TEXT PRIMARY KEY,
                user TEXT NOT NULL,
                type TEXT NOT NULL,
                title TEXT,
                source_type TEXT,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                total INTEGER DEFAULT 0,
                done INTEGER DEFAULT 0,
                input_path TEXT,
                out_path TEXT,
                job_dir TEXT,
                error TEXT
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_user_time ON tasks(user, created_at DESC)")
        conn.execute(
            "UPDATE tasks SET status='error', error='服务重启，运行中任务已中断', updated_at=? "
            "WHERE status IN ('queued','running','stopping')",
            (_now(),),
        )


def update_task(job_id, **fields):
    if not fields:
        return
    fields["updated_at"] = _now()
    cols = ", ".join(f"{k}=?" for k in fields)
    vals = list(fields.values()) + [job_id]
    with db_conn() as conn:
        conn.execute(f"UPDATE tasks SET {cols} WHERE id=?", vals)


def get_task(job_id):
    with db_conn() as conn:
        row = conn.execute("SELECT * FROM tasks WHERE id=?", (job_id,)).fetchone()
        return dict(row) if row else None
