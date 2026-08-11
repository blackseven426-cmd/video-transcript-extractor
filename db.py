import os
import time
import sqlite3
import uuid
from config import BASE_DIR, DB_PATH


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def db_conn():
    db_dir = os.path.dirname(os.path.abspath(DB_PATH))
    os.makedirs(db_dir, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def _is_absolute_path(value):
    """同时识别当前系统路径和迁移数据库中遗留的 Windows 路径。"""
    value = str(value or "")
    return os.path.isabs(value) or (len(value) > 2 and value[1] == ":" and value[2] in ("/", "\\"))


def _portable_workspace_path(value):
    """将旧机器的 AI HUB 数据目录路径映射到当前工作目录。

    仅处理项目内部的 data/ 和 uploads/ 文件；外部磁盘路径保持不变，避免误改用户自定义路径。
    """
    raw = str(value or "")
    if not raw or not _is_absolute_path(raw):
        return raw
    normalized = raw.replace("\\", "/")
    lower_path = normalized.lower()
    for marker in ("/data/", "/uploads/"):
        position = lower_path.find(marker)
        if position < 0:
            continue
        relative = normalized[position + 1:].split("/")
        target = os.path.join(BASE_DIR, *relative)
        if os.path.exists(target):
            return target
    return raw


def migrate_workspace_paths():
    """修正从其他电脑迁移过来的项目内部绝对路径，返回实际更新条数。"""
    fields = (
        ("tasks", "id", "input_path"),
        ("tasks", "id", "out_path"),
        ("tasks", "id", "job_dir"),
        ("mix_media", "id", "stored_path"),
        ("split_projects", "id", "source_path"),
        ("split_projects", "id", "proxy_path"),
        ("split_clips", "id", "stored_path"),
        ("mix_outputs", "id", "file_path"),
    )
    updated = 0
    with db_conn() as conn:
        for table, key, field in fields:
            rows = conn.execute(
                f"SELECT {key}, {field} FROM {table} WHERE {field} IS NOT NULL AND {field} != ''"
            ).fetchall()
            for row in rows:
                replacement = _portable_workspace_path(row[field])
                if replacement != row[field]:
                    conn.execute(f"UPDATE {table} SET {field}=? WHERE {key}=?", (replacement, row[key]))
                    updated += 1
    return updated


def init_db():
    with db_conn() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS ai_review_labels (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL UNIQUE,
                description TEXT NOT NULL DEFAULT '',
                sort_order INTEGER NOT NULL DEFAULT 0,
                enabled INTEGER NOT NULL DEFAULT 1,
                selectable INTEGER NOT NULL DEFAULT 1,
                system_key TEXT UNIQUE,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)
        default_ai_labels = [
            ("activity_micro_drama", "活动类微剧情", "围绕促销、节日或品牌活动展开的微剧情", 10, 1, None),
            ("efficacy_micro_drama", "功效类微剧情", "通过剧情展示产品功效、使用变化或效果证明", 20, 1, None),
            ("celebrity_ai", "明星AI", "使用明星形象、相似人物或明星相关生成画面", 30, 1, None),
            ("pain_science", "痛点/微观科普", "放大问题痛点，或使用微观、原理和科普类生成画面", 40, 1, None),
            ("long_story", "长剧情", "以连续人物关系和较完整故事推进为主要内容", 50, 1, None),
            ("persona_talking", "人设口播", "以固定人物、人设或数字人口播为主要表达", 60, 1, None),
            ("beautiful_display", "美好展示", "以理想状态、氛围感或审美展示为主要画面", 70, 1, None),
            ("product_on_face", "产品上脸", "产品在面部、头发或身体上的使用展示", 80, 1, None),
            ("product_display", "产品展示", "以产品包装、质地、成分或使用方式为主体", 90, 1, None),
            ("scent_image", "气味图片", "用花果、香气、粒子或联想画面表达气味", 100, 1, None),
            ("live_photo", "live图", "静态照片带有轻微动态、景深或局部运动效果", 110, 1, None),
            ("creative_opening", "创意开屏", "用于前几秒吸引注意力的生成式开屏或视觉钩子", 120, 1, None),
            ("activity_talking", "活动口播", "围绕活动机制、优惠或节点进行口播", 130, 1, None),
            ("ai_audio", "AI音频", "AI 配音、TTS 合成语音或克隆人声", 140, 0, "ai_audio"),
        ]
        now = _now()
        for label_id, name, description, sort_order, selectable, system_key in default_ai_labels:
            conn.execute(
                "INSERT OR IGNORE INTO ai_review_labels("
                "id,name,description,sort_order,enabled,selectable,system_key,created_at,updated_at"
                ") VALUES(?,?,?,?,1,?,?,?,?)",
                (label_id, name, description, sort_order, selectable, system_key, now, now),
            )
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
            CREATE TABLE IF NOT EXISTS security_events (
                id TEXT PRIMARY KEY,
                event_type TEXT NOT NULL,
                username TEXT,
                remote_addr TEXT,
                details TEXT,
                created_at TEXT NOT NULL
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_security_events_user_time ON security_events(username, created_at DESC)")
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
        conn.execute(
            "UPDATE mix_outputs SET status='error', error='服务重启，渲染任务已中断', updated_at=? "
            "WHERE status IN ('queued','running') AND batch_id IN ("
            "SELECT id FROM mix_render_batches WHERE status IN ('queued','running'))",
            (_now(),),
        )
        conn.execute(
            "UPDATE mix_render_batches SET status='error', error='服务重启，渲染任务已中断', updated_at=? "
            "WHERE status IN ('queued','running')",
            (_now(),),
        )
    migrated = migrate_workspace_paths()
    if migrated:
        print(f"已修复 {migrated} 条迁移后的工作空间文件路径")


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


def add_security_event(event_type, username="", remote_addr="", details=""):
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO security_events(id,event_type,username,remote_addr,details,created_at) VALUES(?,?,?,?,?,?)",
            (uuid.uuid4().hex, event_type, username or None, remote_addr or None, details or None, _now()),
        )
