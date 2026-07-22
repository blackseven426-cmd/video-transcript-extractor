import os
import time
import sqlite3
import uuid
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
        mix_media_columns = {row["name"] for row in conn.execute("PRAGMA table_info(mix_media)").fetchall()}
        if "split_clip_id" not in mix_media_columns:
            conn.execute("ALTER TABLE mix_media ADD COLUMN split_clip_id TEXT")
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
        conn.execute("""
            CREATE TABLE IF NOT EXISTS split_projects (
                id TEXT PRIMARY KEY,
                mix_project_id TEXT NOT NULL,
                user TEXT NOT NULL,
                name TEXT NOT NULL,
                source_name TEXT NOT NULL,
                source_path TEXT NOT NULL,
                proxy_path TEXT,
                thumbnails_json TEXT NOT NULL DEFAULT '[]',
                status TEXT NOT NULL,
                duration REAL NOT NULL DEFAULT 0,
                width INTEGER,
                height INTEGER,
                fps REAL,
                error TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY(mix_project_id) REFERENCES mix_projects(id)
            )
        """)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_split_projects_mix_project "
            "ON split_projects(mix_project_id, created_at DESC)"
        )
        conn.execute("""
            CREATE TABLE IF NOT EXISTS remix_asset_projects (
                id TEXT PRIMARY KEY,
                user TEXT NOT NULL,
                name TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(user, name)
            )
        """)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_remix_asset_projects_user_time "
            "ON remix_asset_projects(user, updated_at DESC)"
        )
        conn.execute("""
            CREATE TABLE IF NOT EXISTS split_markers (
                id TEXT PRIMARY KEY,
                split_project_id TEXT NOT NULL,
                user TEXT NOT NULL,
                frame_number INTEGER NOT NULL,
                time_seconds REAL NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(split_project_id, frame_number),
                FOREIGN KEY(split_project_id) REFERENCES split_projects(id)
            )
        """)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_split_markers_project "
            "ON split_markers(split_project_id, frame_number)"
        )
        conn.execute("""
            CREATE TABLE IF NOT EXISTS split_clips (
                id TEXT PRIMARY KEY,
                split_project_id TEXT NOT NULL,
                user TEXT NOT NULL,
                start_frame INTEGER NOT NULL,
                end_frame INTEGER NOT NULL,
                start_seconds REAL NOT NULL,
                end_seconds REAL NOT NULL,
                name TEXT NOT NULL,
                stored_path TEXT,
                duration REAL NOT NULL DEFAULT 0,
                status TEXT NOT NULL,
                error TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(split_project_id, start_frame, end_frame),
                FOREIGN KEY(split_project_id) REFERENCES split_projects(id)
            )
        """)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_split_clips_project "
            "ON split_clips(split_project_id, created_at)"
        )
        conn.execute("""
            CREATE TABLE IF NOT EXISTS split_clip_refs (
                id TEXT PRIMARY KEY,
                split_clip_id TEXT NOT NULL,
                mix_project_id TEXT NOT NULL,
                slot_id TEXT NOT NULL,
                user TEXT NOT NULL,
                mix_media_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(split_clip_id, mix_project_id, slot_id),
                FOREIGN KEY(split_clip_id) REFERENCES split_clips(id),
                FOREIGN KEY(mix_project_id) REFERENCES mix_projects(id)
            )
        """)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_split_refs_clip "
            "ON split_clip_refs(split_clip_id, created_at)"
        )
        conn.execute("""
            CREATE TABLE IF NOT EXISTS remix_asset_structures (
                id TEXT PRIMARY KEY,
                user TEXT NOT NULL,
                name TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(user, name)
            )
        """)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_remix_asset_structures_user_time "
            "ON remix_asset_structures(user, updated_at DESC)"
        )
        conn.execute("""
            CREATE TABLE IF NOT EXISTS remix_asset_structure_clips (
                id TEXT PRIMARY KEY,
                structure_id TEXT NOT NULL,
                split_clip_id TEXT NOT NULL,
                user TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(structure_id, split_clip_id),
                FOREIGN KEY(structure_id) REFERENCES remix_asset_structures(id),
                FOREIGN KEY(split_clip_id) REFERENCES split_clips(id)
            )
        """)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_remix_asset_structure_clips_structure "
            "ON remix_asset_structure_clips(structure_id, created_at DESC)"
        )
        split_columns = {row["name"] for row in conn.execute("PRAGMA table_info(split_projects)").fetchall()}
        if "asset_project_id" not in split_columns:
            conn.execute("ALTER TABLE split_projects ADD COLUMN asset_project_id TEXT")
        structure_columns = {row["name"] for row in conn.execute("PRAGMA table_info(remix_asset_structures)").fetchall()}
        if "asset_project_id" not in structure_columns:
            conn.execute("ALTER TABLE remix_asset_structures ADD COLUMN asset_project_id TEXT")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_split_projects_asset_project "
            "ON split_projects(user, asset_project_id, created_at DESC)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_remix_asset_structures_asset_project "
            "ON remix_asset_structures(user, asset_project_id, updated_at DESC)"
        )
        legacy_users = [row["user"] for row in conn.execute(
            "SELECT DISTINCT user FROM remix_asset_structures WHERE asset_project_id IS NULL "
            "UNION SELECT DISTINCT user FROM split_projects WHERE asset_project_id IS NULL"
        ).fetchall()]
        for user in legacy_users:
            default_project = conn.execute(
                "SELECT id FROM remix_asset_projects WHERE user=? AND name='未归类素材项目'", (user,)
            ).fetchone()
            if not default_project:
                default_id = uuid.uuid4().hex
                conn.execute(
                    "INSERT INTO remix_asset_projects(id,user,name,created_at,updated_at) VALUES(?,?,?,?,?)",
                    (default_id, user, "未归类素材项目", _now(), _now()),
                )
            else:
                default_id = default_project["id"]
            conn.execute(
                "UPDATE remix_asset_structures SET asset_project_id=? WHERE user=? AND asset_project_id IS NULL",
                (default_id, user),
            )
            conn.execute(
                "UPDATE split_projects SET asset_project_id=? WHERE user=? AND asset_project_id IS NULL",
                (default_id, user),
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
