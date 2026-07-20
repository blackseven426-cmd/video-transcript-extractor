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
        conn.execute("""
            CREATE TABLE IF NOT EXISTS mix_projects (
                id TEXT PRIMARY KEY,
                user TEXT NOT NULL,
                name TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'draft',
                spec_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                last_planned_at TEXT
            )
        """)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_mix_projects_user_time "
            "ON mix_projects(user, updated_at DESC)"
        )
        conn.execute("""
            CREATE TABLE IF NOT EXISTS mix_media (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL,
                user TEXT NOT NULL,
                kind TEXT NOT NULL,
                slot_id TEXT,
                original_name TEXT NOT NULL,
                stored_path TEXT NOT NULL,
                mime_type TEXT,
                size_bytes INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                FOREIGN KEY(project_id) REFERENCES mix_projects(id)
            )
        """)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_mix_media_project "
            "ON mix_media(project_id, created_at)"
        )
        conn.execute("""
            CREATE TABLE IF NOT EXISTS mix_plans (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL,
                user TEXT NOT NULL,
                seed INTEGER NOT NULL,
                target_count INTEGER NOT NULL,
                capacity INTEGER NOT NULL,
                items_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY(project_id) REFERENCES mix_projects(id)
            )
        """)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_mix_plans_project_time "
            "ON mix_plans(project_id, created_at DESC)"
        )
        conn.execute("""
            CREATE TABLE IF NOT EXISTS mix_render_batches (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL,
                plan_id TEXT NOT NULL,
                user TEXT NOT NULL,
                kind TEXT NOT NULL,
                status TEXT NOT NULL,
                total INTEGER NOT NULL DEFAULT 0,
                done INTEGER NOT NULL DEFAULT 0,
                selected_json TEXT NOT NULL,
                error TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY(project_id) REFERENCES mix_projects(id),
                FOREIGN KEY(plan_id) REFERENCES mix_plans(id)
            )
        """)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_mix_batches_project_time "
            "ON mix_render_batches(project_id, created_at DESC)"
        )
        conn.execute("""
            CREATE TABLE IF NOT EXISTS mix_outputs (
                id TEXT PRIMARY KEY,
                batch_id TEXT NOT NULL,
                project_id TEXT NOT NULL,
                plan_id TEXT NOT NULL,
                user TEXT NOT NULL,
                signature TEXT NOT NULL,
                kind TEXT NOT NULL,
                status TEXT NOT NULL,
                file_path TEXT,
                duration REAL,
                error TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY(batch_id) REFERENCES mix_render_batches(id),
                FOREIGN KEY(project_id) REFERENCES mix_projects(id),
                FOREIGN KEY(plan_id) REFERENCES mix_plans(id)
            )
        """)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_mix_outputs_batch "
            "ON mix_outputs(batch_id, created_at)"
        )
        conn.execute(
            "UPDATE tasks SET status='error', error='服务重启，运行中任务已中断', updated_at=? "
            "WHERE status IN ('queued','running','packing','stopping')",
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
