import io
import json
import os
import subprocess
import tempfile
import unittest
import uuid
import zipfile
from unittest.mock import patch

import db
import auth
import routes.remix_routes as remix_routes
import services.remix.renderer as remix_renderer
import services.remix.splitter as remix_splitter
import services.remix.video_encoder as video_encoder
from app import app
from services.remix.planner import build_plan, calculate_capacity, score_video_differences
from services.remix.media_probe import probe_image, probe_media
from services.remix.renderer import render_item, run_render_batch
from services.remix.splitter import ensure_clip_poster, export_split_clips, generate_frame_strip, prepare_split_batch, prepare_split_project


def sample_spec():
    return {
        "audio_type": "bgm_timeline",
        "slots": [
            {
                "id": "hook",
                "name": "钩子",
                "required": True,
                "use_original": False,
                "edit_mode": "smart",
                "shot_count": 2,
                "clip_assets": [
                    {"id": "hook-1", "name": "钩子 1"},
                    {"id": "hook-2", "name": "钩子 2"},
                    {"id": "hook-3", "name": "钩子 3"},
                ],
            },
            {
                "id": "demo",
                "name": "产品展示",
                "required": True,
                "use_original": True,
                "edit_mode": "single",
                "shot_count": 1,
                "clip_assets": [
                    {"id": "demo-1", "name": "展示 1"},
                    {"id": "demo-2", "name": "展示 2"},
                ],
            },
        ],
        "audio_assets": [
            {"id": "audio-1", "name": "BGM 1", "start_slot": 1, "end_slot": 1},
            {"id": "audio-2", "name": "BGM 2", "start_slot": 2, "end_slot": 2},
        ],
        "target_count": 12,
        "seed": 42,
        "dedupe": True,
    }


class RemixPlannerTests(unittest.TestCase):
    def test_capacity_and_unique_signatures(self):
        spec = sample_spec()
        self.assertEqual(calculate_capacity(spec), 12)
        plan = build_plan(spec, 12, 42)
        signatures = {item["signature"] for item in plan["items"]}
        self.assertEqual(len(signatures), 12)
        self.assertTrue(all(len(item["segments"][0]["clips"]) == 2 for item in plan["items"]))
        self.assertEqual([track["audio_name"] for track in plan["items"][0]["audio_layout"]], ["BGM 1", "BGM 2"])
        self.assertEqual(plan["items"][0]["original_sound_slots"], ["产品展示"])

    def test_target_cannot_exceed_capacity(self):
        with self.assertRaisesRegex(ValueError, "最多只能生成 12"):
            build_plan(sample_spec(), 13, 42)

    def test_all_original_slots_can_plan_without_bgm(self):
        spec = {
            "slots": [{
                "id": "smart", "name": "智能原声结构", "use_original": True,
                "edit_mode": "smart", "shot_count": 2,
                "clip_assets": [{"id": "clip-a"}, {"id": "clip-b"}],
            }],
            "audio_assets": [],
        }
        self.assertEqual(calculate_capacity(spec), 2)
        item = build_plan(spec, 2, 42)["items"][0]
        self.assertEqual(item["audio_layout"], [])
        self.assertTrue(all(shot["original_audio_clip_id"] == shot["clip_id"] for shot in item["segments"][0]["clips"]))

    def test_non_original_slot_can_plan_without_bgm(self):
        spec = {
            "slots": [{"id": "silent", "name": "无 BGM 结构", "use_original": False, "clip_assets": [{"id": "clip-a"}]}],
            "audio_assets": [],
        }
        self.assertEqual(calculate_capacity(spec), 1)
        item = build_plan(spec, 1, 42)["items"][0]
        self.assertEqual(item["audio_layout"], [])

    def test_plan_binds_original_audio_to_visual_clip(self):
        spec = {
            "slots": [{"id": "slot", "use_original": True, "clip_assets": [{"id": "clip-a"}]}],
            "audio_assets": [],
        }
        item = build_plan(spec, 1, 42)["items"][0]
        self.assertEqual(item["segments"][0]["clips"][0]["original_audio_clip_id"], "clip-a")

    def test_original_clip_can_opt_out_of_bgm(self):
        spec = {
            "audio_type": "bgm_global",
            "slots": [{
                "id": "slot", "use_original": True,
                "clip_assets": [{"id": "clip-a", "use_bgm": False}],
            }],
            "audio_assets": [{"id": "bgm-a"}],
        }
        shot = build_plan(spec, 1, 42)["items"][0]["segments"][0]["clips"][0]
        self.assertFalse(shot["use_bgm"])

    def test_overlapping_bgm_ranges_are_rejected(self):
        spec = sample_spec()
        spec["audio_assets"][0]["end_slot"] = 2
        self.assertEqual(calculate_capacity(spec), 0)
        with self.assertRaisesRegex(ValueError, "区间重叠"):
            build_plan(spec, 1, 42)

    def test_global_bgm_pool_multiplies_capacity_and_distributes_tracks(self):
        spec = sample_spec()
        spec["audio_type"] = "bgm_global"
        self.assertEqual(calculate_capacity(spec), 24)
        plan = build_plan(spec, 24, 42)
        names = [item["audio_layout"][0]["audio_name"] for item in plan["items"]]
        self.assertEqual(names.count("BGM 1"), 12)
        self.assertEqual(names.count("BGM 2"), 12)
        self.assertTrue(all(item["audio_layout"][0]["start_slot"] == 1 for item in plan["items"]))
        self.assertTrue(all(item["audio_layout"][0]["end_slot"] == 2 for item in plan["items"]))

    def test_ten_global_tracks_can_form_one_hundred_unique_outputs(self):
        spec = {
            "audio_type": "bgm_global",
            "slots": [{
                "id": "slot",
                "name": "结构",
                "use_original": False,
                "edit_mode": "single",
                "clip_assets": [{"id": f"clip-{index}"} for index in range(10)],
            }],
            "audio_assets": [
                {"id": f"audio-{index}", "name": f"BGM {index}"}
                for index in range(10)
            ],
        }
        self.assertEqual(calculate_capacity(spec), 100)
        plan = build_plan(spec, 100, 2026)
        audio_ids = [item["audio_layout"][0]["audio_id"] for item in plan["items"]]
        self.assertEqual(len(set(item["signature"] for item in plan["items"])), 100)
        self.assertTrue(all(audio_ids.count(f"audio-{index}") == 10 for index in range(10)))
        first = [item["signature"] for item in build_plan(spec, 20, 2026)["items"]]
        repeated = [item["signature"] for item in build_plan(spec, 20, 2026)["items"]]
        changed = [item["signature"] for item in build_plan(spec, 20, 2027)["items"]]
        self.assertEqual(first, repeated)
        self.assertNotEqual(first, changed)

    def test_timeline_groups_tracks_with_the_same_structure_range(self):
        spec = sample_spec()
        spec["audio_assets"].extend([
            {"id": "audio-1b", "name": "BGM 1B", "start_slot": 1, "end_slot": 1},
            {"id": "audio-2b", "name": "BGM 2B", "start_slot": 2, "end_slot": 2},
        ])
        self.assertEqual(calculate_capacity(spec), 48)
        plan = build_plan(spec, 48, 42)
        timelines = {
            tuple(track["audio_id"] for track in item["audio_layout"])
            for item in plan["items"]
        }
        self.assertEqual(timelines, {
            ("audio-1", "audio-2"),
            ("audio-1", "audio-2b"),
            ("audio-1b", "audio-2"),
            ("audio-1b", "audio-2b"),
        })
        self.assertEqual(len({item["signature"] for item in plan["items"]}), 48)

    def test_video_difference_ranks_visual_outlier_and_ignores_audio(self):
        def item(signature, first, second, audio):
            return {
                "signature": signature,
                "segments": [
                    {"slot_id": "s1", "clips": [{"clip_id": first}]},
                    {"slot_id": "s2", "clips": [{"clip_id": second}]},
                ],
                "audio_layout": [{"audio_id": audio}],
            }

        items = score_video_differences([
            item("a", "same", "left", "audio-1"),
            item("b", "same", "right", "audio-2"),
            item("c", "other", "outlier", "audio-1"),
        ])
        self.assertEqual([row["video_difference_score"] for row in items], [75.0, 75.0, 100.0])

        same_video = score_video_differences([
            item("audio-a", "same", "same", "audio-1"),
            item("audio-b", "same", "same", "audio-2"),
        ])
        self.assertEqual([row["video_difference_score"] for row in same_video], [0.0, 0.0])


class WorkspacePathMigrationTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_db_path = db.DB_PATH
        self.original_base_dir = db.BASE_DIR
        db.DB_PATH = os.path.join(self.temp_dir.name, "test.db")
        db.BASE_DIR = os.path.join(self.temp_dir.name, "windows-aihub")
        os.makedirs(os.path.join(db.BASE_DIR, "data", "remix_media", "owner"), exist_ok=True)
        self.current_media_path = os.path.join(db.BASE_DIR, "data", "remix_media", "owner", "clip.mp4")
        with open(self.current_media_path, "wb") as handle:
            handle.write(b"video")
        db.init_db()

    def tearDown(self):
        db.DB_PATH = self.original_db_path
        db.BASE_DIR = self.original_base_dir
        self.temp_dir.cleanup()

    def test_legacy_workspace_paths_are_mapped_only_when_current_file_exists(self):
        legacy_path = "/Users/old-user/Downloads/ai-hub/data/remix_media/owner/clip.mp4"
        missing_path = "/Users/old-user/Downloads/ai-hub/data/remix_media/owner/missing.mp4"
        now = remix_routes._now()
        with db.db_conn() as connection:
            connection.execute(
                "INSERT INTO mix_projects(id,user,name,status,spec_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                ("project", "owner", "测试项目", "draft", "{}", now, now),
            )
            connection.execute(
                "INSERT INTO mix_media(id,project_id,user,kind,original_name,stored_path,created_at) VALUES(?,?,?,?,?,?,?)",
                ("media-found", "project", "owner", "clip", "clip.mp4", legacy_path, now),
            )
            connection.execute(
                "INSERT INTO mix_media(id,project_id,user,kind,original_name,stored_path,created_at) VALUES(?,?,?,?,?,?,?)",
                ("media-missing", "project", "owner", "clip", "missing.mp4", missing_path, now),
            )

        self.assertEqual(db.migrate_workspace_paths(), 1)
        with db.db_conn() as connection:
            found = connection.execute("SELECT stored_path FROM mix_media WHERE id='media-found'").fetchone()["stored_path"]
            missing = connection.execute("SELECT stored_path FROM mix_media WHERE id='media-missing'").fetchone()["stored_path"]
        self.assertEqual(found, self.current_media_path)
        self.assertEqual(missing, missing_path)


class RemixEncodingTests(unittest.TestCase):
    def test_auto_encoder_retries_with_libx264_after_nvenc_failure(self):
        calls = []

        def fake_run(command, **_kwargs):
            calls.append(command)
            if len(calls) == 1:
                return subprocess.CompletedProcess(command, 1, "", "Cannot load libcuda.so")
            return subprocess.CompletedProcess(command, 0, "", "")

        with patch.object(video_encoder, "REMIX_VIDEO_ENCODER", "auto"), patch.object(video_encoder, "available_h264_encoders", return_value=("h264_nvenc", "libx264")), patch.object(video_encoder.subprocess, "run", side_effect=fake_run):
            selected = video_encoder.run_video_encode(lambda encoder: ["ffmpeg", "-c:v", encoder], label="测试")

        self.assertEqual(selected, "libx264")
        self.assertEqual(calls[0][-1], "h264_nvenc")
        self.assertEqual(calls[1][-1], "libx264")

    def test_auto_encoder_uses_amd_amf_when_available(self):
        calls = []

        def fake_run(command, **_kwargs):
            calls.append(command)
            return subprocess.CompletedProcess(command, 0, "", "")

        with patch.object(video_encoder, "REMIX_VIDEO_ENCODER", "auto"), patch.object(video_encoder, "available_h264_encoders", return_value=("h264_amf", "libx264")), patch.object(video_encoder.subprocess, "run", side_effect=fake_run):
            selected = video_encoder.run_video_encode(lambda encoder: ["ffmpeg", "-c:v", encoder], label="AMD 测试")

        self.assertEqual(selected, "h264_amf")
        self.assertEqual(calls[0][-1], "h264_amf")
        self.assertIn("h264_amf", video_encoder.video_codec_args("h264_amf", "ignored", 28))

    def test_remix_worker_limits_follow_requested_defaults(self):
        with patch.object(remix_renderer, "REMIX_RENDER_WORKERS", 3), patch.object(remix_renderer, "REMIX_PREVIEW_WORKERS", 2), patch.object(remix_splitter, "REMIX_SPLIT_WORKERS", 2):
            self.assertEqual(remix_renderer._render_worker_count("final", 100), 3)
            self.assertEqual(remix_renderer._render_worker_count("preview", 100), 2)
            self.assertEqual(remix_splitter._split_worker_count(100), 2)


class RemixApiTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_db_path = db.DB_PATH
        self.original_media_dir = remix_routes.REMIX_MEDIA_DIR
        self.original_output_dir = remix_routes.REMIX_OUTPUT_DIR
        self.original_split_dir = remix_routes.REMIX_SPLIT_DIR
        db.DB_PATH = os.path.join(self.temp_dir.name, "test.db")
        remix_routes.REMIX_MEDIA_DIR = os.path.join(self.temp_dir.name, "media")
        remix_routes.REMIX_OUTPUT_DIR = os.path.join(self.temp_dir.name, "outputs")
        remix_routes.REMIX_SPLIT_DIR = os.path.join(self.temp_dir.name, "splits")
        db.init_db()
        app.config.update(TESTING=True)
        self.client = app.test_client()
        self.login_as("owner")

    def tearDown(self):
        db.DB_PATH = self.original_db_path
        remix_routes.REMIX_MEDIA_DIR = self.original_media_dir
        remix_routes.REMIX_OUTPUT_DIR = self.original_output_dir
        remix_routes.REMIX_SPLIT_DIR = self.original_split_dir
        self.temp_dir.cleanup()

    def login_as(self, username):
        with self.client.session_transaction() as session:
            session["user"] = username

    def create_project(self):
        response = self.client.post("/api/remix/projects", json={"name": "测试混剪"})
        self.assertEqual(response.status_code, 201)
        return response.get_json()["project"]

    def test_project_is_persisted_and_isolated_by_user(self):
        project = self.create_project()
        response = self.client.get(f"/api/remix/projects/{project['id']}")
        self.assertEqual(response.status_code, 200)

        self.login_as("other-user")
        response = self.client.get(f"/api/remix/projects/{project['id']}")
        self.assertEqual(response.status_code, 404)

    def test_plan_endpoint_returns_unique_combinations(self):
        project = self.create_project()
        spec = project["spec"]
        spec.update(sample_spec())
        response = self.client.put(
            f"/api/remix/projects/{project['id']}",
            json={"name": project["name"], "spec": spec},
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("updated_at", response.get_json())
        self.assertNotIn("project", response.get_json())

        response = self.client.post(
            f"/api/remix/projects/{project['id']}/plan",
            json={"target_count": 12, "seed": 42},
        )
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertEqual(body["capacity"], 12)
        self.assertEqual(len({item["signature"] for item in body["items"]}), 12)

    def test_restart_marks_interrupted_render_state_as_error_and_allows_retry(self):
        project = self.create_project()
        spec = project["spec"]
        spec.update(sample_spec())
        self.client.put(
            f"/api/remix/projects/{project['id']}",
            json={"name": project["name"], "spec": spec},
        )
        plan = self.client.post(
            f"/api/remix/projects/{project['id']}/plan",
            json={"target_count": 1, "seed": 42},
        ).get_json()
        signature = plan["items"][0]["signature"]
        with patch("routes.remix_routes.threading.Thread"):
            started = self.client.post(
                f"/api/remix/projects/{project['id']}/plans/{plan['plan_id']}/render",
                json={"kind": "preview", "signatures": [signature]},
            )
        self.assertEqual(started.status_code, 202)
        batch_id = started.get_json()["batch"]["id"]
        with db.db_conn() as connection:
            connection.execute("UPDATE mix_render_batches SET status='running' WHERE id=?", (batch_id,))
            connection.execute("UPDATE mix_outputs SET status='running' WHERE batch_id=?", (batch_id,))

        db.init_db()

        with db.db_conn() as connection:
            batch = connection.execute("SELECT status,error FROM mix_render_batches WHERE id=?", (batch_id,)).fetchone()
            output = connection.execute("SELECT status,error FROM mix_outputs WHERE batch_id=?", (batch_id,)).fetchone()
        self.assertEqual(batch["status"], "error")
        self.assertEqual(output["status"], "error")
        self.assertIn("服务重启", batch["error"])
        self.assertIn("服务重启", output["error"])

        with patch("routes.remix_routes.threading.Thread"):
            retried = self.client.post(
                f"/api/remix/projects/{project['id']}/plans/{plan['plan_id']}/render",
                json={"kind": "preview", "signatures": [signature]},
            )
        self.assertEqual(retried.status_code, 202)

    def test_render_batch_can_be_cancelled_and_worker_cannot_restart_it(self):
        project = self.create_project()
        spec = project["spec"]
        spec.update(sample_spec())
        self.client.put(
            f"/api/remix/projects/{project['id']}",
            json={"name": project["name"], "spec": spec},
        )
        plan = self.client.post(
            f"/api/remix/projects/{project['id']}/plan",
            json={"target_count": 1, "seed": 42},
        ).get_json()
        signature = plan["items"][0]["signature"]
        with patch("routes.remix_routes.threading.Thread") as thread:
            started = self.client.post(
                f"/api/remix/projects/{project['id']}/plans/{plan['plan_id']}/render",
                json={"kind": "final", "signatures": [signature], "export_name": "可终止任务"},
            )
        self.assertEqual(started.status_code, 202)
        batch_id = started.get_json()["batch"]["id"]
        worker_args = thread.call_args.kwargs["args"]

        cancelled = self.client.post(f"/api/remix/render-batches/{batch_id}/cancel")

        self.assertEqual(cancelled.status_code, 200)
        self.assertEqual(cancelled.get_json()["batch"]["status"], "cancelled")
        self.assertTrue(all(output["status"] == "cancelled" for output in cancelled.get_json()["batch"]["outputs"]))
        with db.db_conn() as connection:
            task = connection.execute("SELECT status FROM tasks WHERE id=?", (batch_id,)).fetchone()
        self.assertEqual(task["status"], "cancelled")

        with patch("services.remix.renderer.render_item") as render:
            run_render_batch(*worker_args)
        render.assert_not_called()
        with db.db_conn() as connection:
            batch = connection.execute("SELECT status FROM mix_render_batches WHERE id=?", (batch_id,)).fetchone()
        self.assertEqual(batch["status"], "cancelled")

        with patch("routes.remix_routes.threading.Thread"):
            retried = self.client.post(
                f"/api/remix/projects/{project['id']}/plans/{plan['plan_id']}/render",
                json={"kind": "final", "signatures": [signature], "export_name": "重试任务"},
            )
        self.assertEqual(retried.status_code, 202)

    def test_preview_review_tag_is_persisted_in_plan(self):
        project = self.create_project()
        spec = project["spec"]
        spec.update(sample_spec())
        self.client.put(
            f"/api/remix/projects/{project['id']}",
            json={"name": project["name"], "spec": spec},
        )
        response = self.client.post(
            f"/api/remix/projects/{project['id']}/plan",
            json={"target_count": 2, "seed": 42},
        )
        plan = response.get_json()
        signature = plan["items"][0]["signature"]

        response = self.client.put(
            f"/api/remix/projects/{project['id']}/plans/{plan['plan_id']}/review",
            json={"signature": signature, "review_tag": "favorite"},
        )
        self.assertEqual(response.status_code, 200)
        latest = self.client.get(f"/api/remix/projects/{project['id']}/latest-plan").get_json()
        reviewed = next(item for item in latest["plan"]["items"] if item["signature"] == signature)
        self.assertEqual(reviewed["review_tag"], "favorite")

        response = self.client.put(
            f"/api/remix/projects/{project['id']}/plans/{plan['plan_id']}/review",
            json={"signature": signature, "review_tag": "invalid"},
        )
        self.assertEqual(response.status_code, 400)

    def test_editor_routes_do_not_return_404(self):
        project = self.create_project()
        response = self.client.get(f"/remix/projects/{project['id']}")
        self.assertEqual(response.status_code, 200)
        response.close()
        response = self.client.get(f"/remix/projects/{project['id']}/splitter")
        self.assertEqual(response.status_code, 200)
        response.close()
        response = self.client.get("/remix/splitter")
        self.assertEqual(response.status_code, 200)
        response.close()
        response = self.client.get(f"/web/remix-project.html?project_id={project['id']}")
        self.assertEqual(response.status_code, 200)
        response.close()

    def test_invalid_upload_does_not_partially_save(self):
        project = self.create_project()
        response = self.client.post(
            f"/api/remix/projects/{project['id']}/media",
            data={
                "kind": "clip",
                "slot_id": "hook",
                "files": [
                    (io.BytesIO(b"video"), "valid.mp4"),
                    (io.BytesIO(b"invalid"), "invalid.exe"),
                ],
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 400)
        with db.db_conn() as connection:
            count = connection.execute("SELECT COUNT(*) FROM mix_media").fetchone()[0]
        self.assertEqual(count, 0)

    def test_delete_media_removes_database_record_and_local_file(self):
        project = self.create_project()
        fake_probe = {
            "duration": 1.2,
            "has_video": True,
            "has_audio": True,
            "width": 720,
            "height": 1280,
            "fps": 30,
        }
        with patch("routes.remix_routes.probe_media", return_value=fake_probe):
            response = self.client.post(
                f"/api/remix/projects/{project['id']}/media",
                data={
                    "kind": "clip",
                    "slot_id": "hook",
                    "files": [(io.BytesIO(b"test-video"), "hook.mp4")],
                },
                content_type="multipart/form-data",
            )
        self.assertEqual(response.status_code, 201)
        asset = response.get_json()["assets"][0]
        with db.db_conn() as connection:
            row = connection.execute("SELECT stored_path FROM mix_media WHERE id=?", (asset["id"],)).fetchone()
        self.assertTrue(os.path.isfile(row["stored_path"]))

        response = self.client.delete(f"/api/remix/projects/{project['id']}/media/{asset['id']}")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(os.path.exists(row["stored_path"]))
        with db.db_conn() as connection:
            count = connection.execute("SELECT COUNT(*) FROM mix_media WHERE id=?", (asset["id"],)).fetchone()[0]
        self.assertEqual(count, 0)

    def test_watermark_upload_replaces_previous_image_and_can_be_deleted(self):
        project = self.create_project()
        image_info = {"width": 320, "height": 120}
        with patch("routes.remix_routes.probe_image", return_value=image_info):
            first = self.client.post(
                f"/api/remix/projects/{project['id']}/media",
                data={"kind": "watermark", "files": [(io.BytesIO(b"image-one"), "brand.png")]},
                content_type="multipart/form-data",
            )
        self.assertEqual(first.status_code, 201)
        first_watermark = first.get_json()["watermark"]
        first_path = os.path.join(remix_routes.REMIX_MEDIA_DIR, "owner", project["id"], f"{first_watermark['asset_id']}.png")
        self.assertTrue(os.path.isfile(first_path))

        with patch("routes.remix_routes.probe_image", return_value=image_info):
            second = self.client.post(
                f"/api/remix/projects/{project['id']}/media",
                data={"kind": "watermark", "files": [(io.BytesIO(b"image-two"), "new-logo.webp")]},
                content_type="multipart/form-data",
            )
        self.assertEqual(second.status_code, 201)
        watermark = second.get_json()["watermark"]
        self.assertNotEqual(watermark["asset_id"], first_watermark["asset_id"])
        self.assertFalse(os.path.exists(first_path))
        saved = self.client.get(f"/api/remix/projects/{project['id']}").get_json()["project"]["spec"]["watermark"]
        self.assertEqual(saved["asset_id"], watermark["asset_id"])
        self.assertTrue(saved["enabled"])

        deleted = self.client.delete(f"/api/remix/projects/{project['id']}/media/{watermark['asset_id']}")
        self.assertEqual(deleted.status_code, 200)
        self.assertFalse(deleted.get_json()["project"]["spec"]["watermark"]["enabled"])

    def _ready_split_project(self, project, name="人工拆分"):
        split_id = "split-" + uuid.uuid4().hex
        workspace = os.path.join(remix_routes.REMIX_SPLIT_DIR, "owner", project["id"], split_id)
        os.makedirs(workspace, exist_ok=True)
        source = os.path.join(workspace, "source.mp4")
        with open(source, "wb") as handle:
            handle.write(b"source-video")
        now = remix_routes._now()
        with db.db_conn() as connection:
            connection.execute(
                "INSERT INTO split_projects(id,mix_project_id,user,name,source_name,source_path,status,duration,width,height,fps,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (split_id, project["id"], "owner", name, "source.mp4", source, "ready", 4.0, 720, 1280, 24, now, now),
            )
        return split_id, source

    def test_source_upload_creates_prepare_task_and_split_project(self):
        project = self.create_project()
        video_info = {"duration": 5.0, "has_video": True, "has_audio": True, "width": 720, "height": 1280, "fps": 24}
        with patch("routes.remix_routes.probe_media", return_value=video_info), patch("routes.remix_routes.threading.Thread") as thread:
            response = self.client.post(
                f"/api/remix/projects/{project['id']}/split-projects",
                data={"name": "包装成片", "source": (io.BytesIO(b"video"), "packaged.mp4")},
                content_type="multipart/form-data",
            )
        self.assertEqual(response.status_code, 202)
        body = response.get_json()
        self.assertEqual(body["split_project"]["status"], "preparing")
        thread.return_value.start.assert_called_once()
        with db.db_conn() as connection:
            task = connection.execute("SELECT * FROM tasks WHERE id=?", (body["task_id"],)).fetchone()
        self.assertEqual(task["type"], "split_prepare")
        self.assertEqual(task["status"], "queued")

    def test_asset_workbench_accepts_batch_sources_and_archives_clips_before_project_import(self):
        video_info = {"duration": 5.0, "has_video": True, "has_audio": True, "width": 720, "height": 1280, "fps": 24}
        with patch("routes.remix_routes.probe_media", return_value=video_info), patch("routes.remix_routes.threading.Thread") as thread:
            response = self.client.post(
                "/api/remix/split-projects",
                data={"sources": [(io.BytesIO(b"one"), "one.mp4"), (io.BytesIO(b"two"), "two.mov")]},
                content_type="multipart/form-data",
            )
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.get_json()["queued"], 2)
        thread.return_value.start.assert_called_once()
        split_id = response.get_json()["split_projects"][0]["id"]
        with db.db_conn() as connection:
            owner = connection.execute("SELECT mix_project_id FROM split_projects WHERE id=?", (split_id,)).fetchone()[0]
        self.assertEqual(owner, remix_routes.SPLIT_LIBRARY_OWNER)

        project = self.create_project()
        spec = project["spec"]
        spec["slots"] = [{"id": "hook", "name": "钩子", "clip_assets": []}]
        self.client.put(f"/api/remix/projects/{project['id']}", json={"name": project["name"], "spec": spec})
        split_id, _ = self._ready_split_project(project)
        with db.db_conn() as connection:
            clip_id = "clip-" + uuid.uuid4().hex
            clip_path = os.path.join(self.temp_dir.name, "archived.mp4")
            with open(clip_path, "wb") as handle:
                handle.write(b"clip")
            connection.execute(
                "INSERT INTO split_clips(id,split_project_id,user,start_frame,end_frame,start_seconds,end_seconds,name,stored_path,duration,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (clip_id, split_id, "owner", 0, 24, 0, 1, "钩子片段", clip_path, 1, "done", remix_routes._now(), remix_routes._now()),
            )
        structure = self.client.post("/api/remix/asset-structures", json={"name": "钩子库"})
        self.assertEqual(structure.status_code, 201)
        structure_id = structure.get_json()["structure"]["id"]
        archived = self.client.post(f"/api/remix/split-projects/{split_id}/archive", json={"structure_id": structure_id, "clip_ids": [clip_id]})
        self.assertEqual(archived.get_json()["archived"], 1)
        with patch("routes.remix_routes.probe_media", return_value=video_info):
            imported = self.client.post(f"/api/remix/projects/{project['id']}/asset-structures/{structure_id}/import", json={"slot_id": "hook"})
        self.assertEqual(imported.status_code, 200)
        self.assertEqual(imported.get_json()["imported"], 1)

    def test_asset_library_accepts_local_clips_and_imports_them_into_a_project_slot(self):
        project = self.create_project()
        spec = project["spec"]
        spec["slots"] = [{"id": "hook", "name": "钩子", "clip_assets": []}]
        self.client.put(f"/api/remix/projects/{project['id']}", json={"name": project["name"], "spec": spec})
        structure = self.client.post("/api/remix/asset-structures", json={"name": "本地上传素材"})
        self.assertEqual(structure.status_code, 201)
        structure_id = structure.get_json()["structure"]["id"]
        video_info = {"duration": 2.5, "has_video": True, "has_audio": True, "width": 720, "height": 1280, "fps": 30}
        with patch("routes.remix_routes.probe_media", return_value=video_info):
            uploaded = self.client.post(
                f"/api/remix/asset-structures/{structure_id}/clips",
                data={"files": [(io.BytesIO(b"clip-one"), "hook-one.mp4"), (io.BytesIO(b"clip-two"), "hook-two.mov")]},
                content_type="multipart/form-data",
            )
            imported = self.client.post(
                f"/api/remix/projects/{project['id']}/asset-structures/{structure_id}/import", json={"slot_id": "hook"}
            )
        self.assertEqual(uploaded.status_code, 201)
        self.assertEqual(uploaded.get_json()["uploaded"], 2)
        listed = self.client.get("/api/remix/asset-structures").get_json()["structures"]
        self.assertEqual(next(item for item in listed if item["id"] == structure_id)["clip_count"], 2)
        split_rows = self.client.get("/api/remix/split-projects").get_json()["split_projects"]
        self.assertFalse(any(item["status"] == "library" for item in split_rows))
        self.assertEqual(imported.status_code, 200)
        self.assertEqual(imported.get_json()["imported"], 2)

    def test_asset_projects_group_structures_and_unclassified_split_clips(self):
        asset_project = self.client.post("/api/remix/asset-projects", json={"name": "防晒霜夏季素材"})
        self.assertEqual(asset_project.status_code, 201)
        asset_project_id = asset_project.get_json()["asset_project"]["id"]
        structure = self.client.post(
            "/api/remix/asset-structures", json={"name": "产品展示", "asset_project_id": asset_project_id}
        )
        self.assertEqual(structure.status_code, 201)
        structure_id = structure.get_json()["structure"]["id"]
        split_id, clip_id, now = uuid.uuid4().hex, uuid.uuid4().hex, remix_routes._now()
        clip_path = os.path.join(self.temp_dir.name, "unclassified.mp4")
        with open(clip_path, "wb") as handle:
            handle.write(b"clip")
        with db.db_conn() as connection:
            connection.execute(
                "INSERT INTO split_projects(id,mix_project_id,user,name,source_name,source_path,status,duration,width,height,fps,created_at,updated_at,asset_project_id) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (split_id, remix_routes.SPLIT_LIBRARY_OWNER, "owner", "源成片", "source.mp4", clip_path, "archived", 1, 720, 1280, 30, now, now, asset_project_id),
            )
            connection.execute(
                "INSERT INTO split_clips(id,split_project_id,user,start_frame,end_frame,start_seconds,end_seconds,name,stored_path,duration,status,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (clip_id, split_id, "owner", 0, 30, 0, 1, "未分类包装片段", clip_path, 1, "done", now, now),
            )
        listed = self.client.get("/api/remix/asset-projects").get_json()["asset_projects"]
        current = next(item for item in listed if item["id"] == asset_project_id)
        self.assertEqual(current["structure_count"], 1)
        self.assertEqual(current["unclassified_count"], 1)
        self.assertNotIn("structures", current)
        detailed = self.client.get(f"/api/remix/asset-projects/{asset_project_id}").get_json()["asset_project"]
        self.assertEqual([item["id"] for item in detailed["structures"]], [structure_id])
        self.assertEqual([item["id"] for item in detailed["unclassified_clips"]], [clip_id])
        archived = self.client.post(
            f"/api/remix/asset-structures/{structure_id}/archive", json={"clip_ids": [clip_id]}
        )
        self.assertEqual(archived.status_code, 200)
        self.assertEqual(archived.get_json()["archived"], 1)
        renamed = self.client.put(
            f"/api/remix/asset-projects/{asset_project_id}", json={"name": "防晒霜夏季素材（已整理）"}
        )
        self.assertEqual(renamed.status_code, 200)
        self.assertEqual(renamed.get_json()["asset_project"]["name"], "防晒霜夏季素材（已整理）")
        listed = self.client.get("/api/remix/asset-projects").get_json()["asset_projects"]
        current = next(item for item in listed if item["id"] == asset_project_id)
        self.assertEqual(current["unclassified_count"], 0)
        detailed = self.client.get(f"/api/remix/asset-projects/{asset_project_id}").get_json()["asset_project"]
        self.assertEqual(detailed["structures"][0]["clip_count"], 1)
        removed = self.client.delete(f"/api/remix/asset-projects/{asset_project_id}")
        self.assertEqual(removed.status_code, 200)
        fallback_id = removed.get_json()["moved_to"]
        with db.db_conn() as connection:
            moved_structure = connection.execute(
                "SELECT asset_project_id FROM remix_asset_structures WHERE id=?", (structure_id,)
            ).fetchone()
            moved_source = connection.execute(
                "SELECT asset_project_id FROM split_projects WHERE id=?", (split_id,)
            ).fetchone()
        self.assertEqual(moved_structure["asset_project_id"], fallback_id)
        self.assertEqual(moved_source["asset_project_id"], fallback_id)
        self.assertEqual(self.client.delete(f"/api/remix/asset-projects/{fallback_id}").status_code, 409)

    def test_library_clip_can_move_remove_and_delete_without_copying_file(self):
        asset_project = self.client.post("/api/remix/asset-projects", json={"name": "素材操作测试"}).get_json()["asset_project"]
        source = self.client.post(
            "/api/remix/asset-structures", json={"name": "钩子", "asset_project_id": asset_project["id"]}
        ).get_json()["structure"]
        target = self.client.post(
            "/api/remix/asset-structures", json={"name": "卖点", "asset_project_id": asset_project["id"]}
        ).get_json()["structure"]
        project = self.create_project()
        split_id, source_path = self._ready_split_project(project, "素材操作源成片")
        clip_id = "clip-" + uuid.uuid4().hex
        clip_path = os.path.join(os.path.dirname(source_path), "clips", "asset.mp4")
        os.makedirs(os.path.dirname(clip_path), exist_ok=True)
        with open(clip_path, "wb") as handle:
            handle.write(b"asset")
        now = remix_routes._now()
        with db.db_conn() as connection:
            connection.execute("UPDATE split_projects SET asset_project_id=? WHERE id=?", (asset_project["id"], split_id))
            connection.execute(
                "INSERT INTO split_clips(id,split_project_id,user,start_frame,end_frame,start_seconds,end_seconds,name,stored_path,duration,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (clip_id, split_id, "owner", 0, 24, 0, 1, "可移动素材", clip_path, 1, "done", now, now),
            )
            connection.execute(
                "INSERT INTO remix_asset_structure_clips(id,structure_id,split_clip_id,user,created_at) VALUES(?,?,?,?,?)",
                (uuid.uuid4().hex, source["id"], clip_id, "owner", now),
            )

        moved = self.client.post(
            f"/api/remix/asset-structures/{source['id']}/clips/{clip_id}/move",
            json={"target_structure_id": target["id"]},
        )
        self.assertEqual(moved.status_code, 200)
        self.assertTrue(os.path.isfile(clip_path))
        with db.db_conn() as connection:
            refs = connection.execute(
                "SELECT structure_id FROM remix_asset_structure_clips WHERE split_clip_id=? ORDER BY structure_id", (clip_id,)
            ).fetchall()
        self.assertEqual([row["structure_id"] for row in refs], [target["id"]])

        removed = self.client.delete(f"/api/remix/asset-structures/{target['id']}/clips/{clip_id}")
        self.assertEqual(removed.status_code, 200)
        self.assertTrue(os.path.isfile(clip_path))
        self.client.post(f"/api/remix/asset-structures/{target['id']}/archive", json={"clip_ids": [clip_id]})
        deleted = self.client.delete(f"/api/remix/library-clips/{clip_id}")
        self.assertEqual(deleted.status_code, 200)
        self.assertFalse(os.path.exists(clip_path))
        with db.db_conn() as connection:
            self.assertIsNone(connection.execute("SELECT id FROM split_clips WHERE id=?", (clip_id,)).fetchone())

    def test_failed_split_prepare_can_be_retried_serially(self):
        project = self.create_project()
        split_id, source = self._ready_split_project(project, "可重试源成片")
        with db.db_conn() as connection:
            connection.execute("UPDATE split_projects SET status='error',error='旧的转换失败' WHERE id=?", (split_id,))
        with patch("routes.remix_routes.threading.Thread") as thread:
            response = self.client.post(f"/api/remix/split-projects/{split_id}/retry")
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.get_json()["split_project"]["status"], "preparing")
        thread.return_value.start.assert_called_once()
        with db.db_conn() as connection:
            task = connection.execute(
                "SELECT * FROM tasks WHERE user='owner' AND type='split_prepare' AND input_path=? ORDER BY created_at DESC LIMIT 1",
                (source,),
            ).fetchone()
        self.assertEqual(task["status"], "queued")
        self.assertIn("重试", task["title"])

    def test_split_prepare_generates_proxy_and_timeline_thumbnails(self):
        project = self.create_project()
        split_id, source = self._ready_split_project(project, "真实预处理")
        subprocess.run([
            "ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
            "color=c=teal:s=160x280:r=24:d=0.5", "-f", "lavfi", "-i",
            "sine=frequency=440:sample_rate=48000:duration=0.5", "-shortest",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", source,
        ], check=True)
        task_id = "prepare-" + uuid.uuid4().hex
        workspace = os.path.dirname(source)
        with db.db_conn() as connection:
            connection.execute("UPDATE split_projects SET duration=? WHERE id=?", (0.5, split_id))
            connection.execute(
                "INSERT INTO tasks(id,user,type,title,status,created_at,updated_at,total,done,input_path,job_dir) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (task_id, "owner", "split_prepare", "真实预处理", "queued", remix_routes._now(), remix_routes._now(), 1, 0, source, workspace),
            )
        proxy = os.path.join(workspace, "proxy.mp4")
        prepare_split_project(split_id, task_id, proxy, os.path.join(workspace, "thumbnails"))
        with db.db_conn() as connection:
            split_project = connection.execute("SELECT * FROM split_projects WHERE id=?", (split_id,)).fetchone()
            task = connection.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        self.assertEqual(split_project["status"], "ready", split_project["error"])
        self.assertTrue(os.path.isfile(proxy))
        thumbnails = json.loads(split_project["thumbnails_json"])
        self.assertGreaterEqual(len(thumbnails), 10)
        self.assertTrue(all(item["path"].endswith(".jpg") and os.path.isfile(item["path"]) for item in thumbnails))
        continuous_frames = sorted(os.listdir(os.path.join(workspace, "continuous_frames")))
        self.assertEqual(len(continuous_frames), 12)
        self.assertTrue(all(name.endswith(".jpg") for name in continuous_frames))
        self.assertEqual(task["status"], "done")

        continuous_response = self.client.get(f"/api/remix/split-projects/{split_id}/continuous-frames/6")
        self.assertEqual(continuous_response.status_code, 200)
        self.assertEqual(continuous_response.mimetype, "image/jpeg")
        continuous_response.close()

        clip_id = "clip-" + uuid.uuid4().hex
        export_task_id = "export-" + uuid.uuid4().hex
        clip_path = os.path.join(workspace, "clips", "clip.mp4")
        with db.db_conn() as connection:
            connection.execute(
                "INSERT INTO tasks(id,user,type,title,status,created_at,updated_at,total,done,input_path,job_dir) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (export_task_id, "owner", "split_export", "真实导出", "queued", remix_routes._now(), remix_routes._now(), 1, 0, source, os.path.dirname(clip_path)),
            )
            connection.execute(
                "INSERT INTO split_clips(id,split_project_id,user,start_frame,end_frame,start_seconds,end_seconds,name,stored_path,duration,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (clip_id, split_id, "owner", 3, 9, 0.125, 0.375, "片段 01", clip_path, 0.25, "queued", remix_routes._now(), remix_routes._now()),
            )
        export_split_clips(split_id, export_task_id, source, [{"id": clip_id, "start_seconds": 0.125, "end_seconds": 0.375, "stored_path": clip_path}])
        with db.db_conn() as connection:
            clip = connection.execute("SELECT * FROM split_clips WHERE id=?", (clip_id,)).fetchone()
            export_task = connection.execute("SELECT * FROM tasks WHERE id=?", (export_task_id,)).fetchone()
        self.assertEqual(clip["status"], "done")
        self.assertTrue(probe_media(clip_path)["has_video"])
        self.assertEqual(export_task["status"], "done")
        poster_path = os.path.join(workspace, "clips", "clip.poster.png")
        self.assertTrue(os.path.isfile(ensure_clip_poster(clip_path, poster_path)))
        frame_strip = generate_frame_strip(source, 0.5, 24, 6, os.path.join(workspace, "frame_cache"), radius=2)
        self.assertEqual([frame["frame_number"] for frame in frame_strip], [4, 5, 6, 7, 8])
        self.assertTrue(all(os.path.isfile(frame["path"]) for frame in frame_strip))
        poster_response = self.client.get(f"/api/remix/split-clips/{clip_id}/poster")
        self.assertEqual(poster_response.status_code, 200)
        self.assertEqual(poster_response.mimetype, "image/png")
        poster_response.close()
        frame_response = self.client.get(f"/api/remix/split-projects/{split_id}/frame-strip?center_frame=6&radius=2")
        self.assertEqual(frame_response.status_code, 200)
        frames = frame_response.get_json()["frames"]
        self.assertEqual(len(frames), 5)
        cached_frame_response = self.client.get(frames[2]["url"])
        self.assertEqual(cached_frame_response.status_code, 200)
        cached_frame_response.close()

    def test_frame_strip_fast_seeks_and_only_caches_missing_frames(self):
        with tempfile.TemporaryDirectory() as workspace:
            commands = []

            def fake_run(command, timeout=1800):
                commands.append(command)
                self.assertLess(command.index("-ss"), command.index("-i"))
                start = int(command[command.index("-start_number") + 1])
                count = int(command[command.index("-frames:v") + 1])
                for frame_number in range(start, start + count):
                    with open(command[-1] % frame_number, "wb") as handle:
                        handle.write(b"frame")

            with patch("services.remix.splitter._run", side_effect=fake_run):
                first = generate_frame_strip("source.mp4", 10, 24, 6, workspace, radius=2)
                moved = generate_frame_strip("source.mp4", 10, 24, 7, workspace, radius=2)

        self.assertEqual([frame["frame_number"] for frame in first], [4, 5, 6, 7, 8])
        self.assertEqual([frame["frame_number"] for frame in moved], [5, 6, 7, 8, 9])
        self.assertEqual(len(commands), 2)
        self.assertEqual(commands[0][commands[0].index("-frames:v") + 1], "5")
        self.assertEqual(commands[1][commands[1].index("-frames:v") + 1], "1")
        self.assertEqual(commands[1][commands[1].index("-start_number") + 1], "9")

    def test_batch_split_prepare_generates_jpeg_timelines_for_every_source(self):
        project = self.create_project()
        jobs = []
        for index in range(5):
            split_id, source = self._ready_split_project(project, f"批量源成片 {index + 1}")
            subprocess.run([
                "ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                f"color=c={'teal' if index % 2 else 'orange'}:s=160x280:r=24:d=0.5", "-f", "lavfi", "-i",
                f"sine=frequency={440 + index * 20}:sample_rate=48000:duration=0.5", "-shortest",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", source,
            ], check=True)
            task_id = f"batch-prepare-{index}-{uuid.uuid4().hex}"
            workspace = os.path.dirname(source)
            with db.db_conn() as connection:
                connection.execute("UPDATE split_projects SET duration=? WHERE id=?", (0.5, split_id))
                connection.execute(
                    "INSERT INTO tasks(id,user,type,title,status,created_at,updated_at,total,done,input_path,job_dir) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (task_id, "owner", "split_prepare", "批量预处理", "queued", remix_routes._now(), remix_routes._now(), 1, 0, source, workspace),
                )
            jobs.append({
                "split_project_id": split_id,
                "task_id": task_id,
                "proxy_path": os.path.join(workspace, "proxy.mp4"),
                "thumbnails_dir": os.path.join(workspace, "thumbnails"),
            })
        prepare_split_batch(jobs)
        with db.db_conn() as connection:
            prepared = connection.execute(
                "SELECT status,thumbnails_json,error FROM split_projects WHERE name LIKE '批量源成片 %' ORDER BY name"
            ).fetchall()
        self.assertEqual(len(prepared), 5)
        self.assertTrue(all(item["status"] == "ready" for item in prepared), [item["error"] for item in prepared])
        self.assertTrue(all(len(json.loads(item["thumbnails_json"])) >= 10 for item in prepared))

    def test_batch_source_delete_hides_sources_and_keeps_archived_library_clips(self):
        project = self.create_project()
        structure = self.client.post("/api/remix/asset-structures", json={"name": "保留素材"}).get_json()["structure"]
        retained_split_id, retained_source = self._ready_split_project(project, "保留片段的源成片")
        disposable_split_id, disposable_source = self._ready_split_project(project, "可清理的源成片")
        retained_clip_path = os.path.join(os.path.dirname(retained_source), "clips", "retained.mp4")
        disposable_clip_path = os.path.join(os.path.dirname(disposable_source), "clips", "disposable.mp4")
        os.makedirs(os.path.dirname(retained_clip_path), exist_ok=True)
        os.makedirs(os.path.dirname(disposable_clip_path), exist_ok=True)
        with open(retained_clip_path, "wb") as handle:
            handle.write(b"retained")
        with open(disposable_clip_path, "wb") as handle:
            handle.write(b"disposable")
        retained_clip_id, disposable_clip_id = "clip-" + uuid.uuid4().hex, "clip-" + uuid.uuid4().hex
        now = remix_routes._now()
        with db.db_conn() as connection:
            for clip_id, split_id, path in [
                (retained_clip_id, retained_split_id, retained_clip_path),
                (disposable_clip_id, disposable_split_id, disposable_clip_path),
            ]:
                connection.execute(
                    "INSERT INTO split_clips(id,split_project_id,user,start_frame,end_frame,start_seconds,end_seconds,name,stored_path,duration,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (clip_id, split_id, "owner", 0, 24, 0, 1, clip_id, path, 1, "done", now, now),
                )
            connection.execute(
                "INSERT INTO remix_asset_structure_clips(id,structure_id,split_clip_id,user,created_at) VALUES(?,?,?,?,?)",
                (uuid.uuid4().hex, structure["id"], retained_clip_id, "owner", now),
            )
        response = self.client.post(
            "/api/remix/split-projects/batch-delete", json={"ids": [retained_split_id, disposable_split_id]}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["deleted"], 2)
        self.assertEqual(response.get_json()["retained_clips"], 1)
        with db.db_conn() as connection:
            retained_source_row = connection.execute("SELECT status FROM split_projects WHERE id=?", (retained_split_id,)).fetchone()
            disposable_source_row = connection.execute("SELECT id FROM split_projects WHERE id=?", (disposable_split_id,)).fetchone()
            retained_clip = connection.execute("SELECT id FROM split_clips WHERE id=?", (retained_clip_id,)).fetchone()
            disposable_clip = connection.execute("SELECT id FROM split_clips WHERE id=?", (disposable_clip_id,)).fetchone()
        self.assertEqual(retained_source_row["status"], "archived")
        self.assertIsNone(disposable_source_row)
        self.assertIsNotNone(retained_clip)
        self.assertIsNone(disposable_clip)
        self.assertFalse(os.path.exists(retained_source))
        self.assertFalse(os.path.exists(disposable_source))
        visible_sources = self.client.get("/api/remix/split-projects").get_json()["split_projects"]
        self.assertFalse(any(item["id"] in {retained_split_id, disposable_split_id} for item in visible_sources))

    def test_manual_markers_export_task_and_import_are_persisted_without_duplicate_refs(self):
        project = self.create_project()
        spec = project["spec"]
        spec["slots"] = [{"id": "hook", "name": "钩子", "clip_assets": []}]
        self.client.put(f"/api/remix/projects/{project['id']}", json={"name": project["name"], "spec": spec})
        split_id, _ = self._ready_split_project(project)

        marker = self.client.post(f"/api/remix/split-projects/{split_id}/markers", json={"time_seconds": 1.0})
        self.assertEqual(marker.status_code, 201)
        self.assertEqual(marker.get_json()["marker"]["frame_number"], 24)
        duplicate = self.client.post(f"/api/remix/split-projects/{split_id}/markers", json={"time_seconds": 1.0})
        self.assertEqual(duplicate.status_code, 409)
        boundary = self.client.post(f"/api/remix/split-projects/{split_id}/markers", json={"time_seconds": 0})
        self.assertEqual(boundary.status_code, 400)

        with patch("routes.remix_routes.threading.Thread") as thread:
            exported = self.client.post(f"/api/remix/split-projects/{split_id}/export")
        self.assertEqual(exported.status_code, 202)
        self.assertEqual(exported.get_json()["total"], 2)
        thread.return_value.start.assert_called_once()

        with db.db_conn() as connection:
            clip = connection.execute("SELECT * FROM split_clips WHERE split_project_id=? ORDER BY start_frame LIMIT 1", (split_id,)).fetchone()
            os.makedirs(os.path.dirname(clip["stored_path"]), exist_ok=True)
            with open(clip["stored_path"], "wb") as handle:
                handle.write(b"clip")
            connection.execute("UPDATE split_clips SET status='done' WHERE id=?", (clip["id"],))
        video_info = {"duration": 1.0, "has_video": True, "has_audio": True, "width": 720, "height": 1280, "fps": 24}
        with patch("routes.remix_routes.probe_media", return_value=video_info):
            imported = self.client.post(
                f"/api/remix/split-projects/{split_id}/import",
                json={"slot_id": "hook", "clip_ids": [clip["id"]]},
            )
        self.assertEqual(imported.status_code, 200)
        self.assertEqual(imported.get_json()["imported"], 1)
        again = self.client.post(
            f"/api/remix/split-projects/{split_id}/import",
            json={"slot_id": "hook", "clip_ids": [clip["id"]]},
        )
        self.assertEqual(again.status_code, 200)
        self.assertEqual(again.get_json()["imported"], 0)
        self.assertEqual(again.get_json()["skipped"], 1)

        media_id = imported.get_json()["project"]["spec"]["slots"][0]["clip_assets"][0]["id"]
        deleted = self.client.delete(f"/api/remix/projects/{project['id']}/media/{media_id}")
        self.assertEqual(deleted.status_code, 200)
        self.assertTrue(os.path.isfile(clip["stored_path"]))
        with db.db_conn() as connection:
            refs = connection.execute("SELECT COUNT(*) FROM split_clip_refs WHERE split_clip_id=?", (clip["id"],)).fetchone()[0]
        self.assertEqual(refs, 0)

    def test_candidate_segment_can_export_without_replacing_other_segments(self):
        project = self.create_project()
        split_id, _ = self._ready_split_project(project)
        marker = self.client.post(f"/api/remix/split-projects/{split_id}/markers", json={"time_seconds": 1.0})
        self.assertEqual(marker.status_code, 201)

        with patch("routes.remix_routes.threading.Thread") as thread:
            exported = self.client.post(
                f"/api/remix/split-projects/{split_id}/export",
                json={"start_frame": 24, "end_frame": 96},
            )
        self.assertEqual(exported.status_code, 202)
        self.assertEqual(exported.get_json()["total"], 1)
        thread.return_value.start.assert_called_once()
        with db.db_conn() as connection:
            clips = connection.execute(
                "SELECT start_frame,end_frame FROM split_clips WHERE split_project_id=?",
                (split_id,),
            ).fetchall()
        self.assertEqual([(row["start_frame"], row["end_frame"]) for row in clips], [(24, 96)])

    def test_final_batch_creates_task_zip_and_server_artifact(self):
        project = self.create_project()
        spec = project["spec"]
        spec.update(sample_spec())
        self.client.put(
            f"/api/remix/projects/{project['id']}",
            json={"name": project["name"], "spec": spec},
        )
        plan_response = self.client.post(
            f"/api/remix/projects/{project['id']}/plan",
            json={"target_count": 2, "seed": 42},
        )
        plan = plan_response.get_json()
        signatures = [item["signature"] for item in plan["items"]]
        with patch("routes.remix_routes.threading.Thread") as thread:
            response = self.client.post(
                f"/api/remix/projects/{project['id']}/plans/{plan['plan_id']}/render",
                json={"kind": "final", "signatures": signatures, "export_name": "夏日测试"},
            )
        self.assertEqual(response.status_code, 202)
        thread.return_value.start.assert_called_once()
        self.assertEqual(thread.call_args.kwargs["args"][-1], "夏日测试")
        batch = response.get_json()["batch"]

        with db.db_conn() as connection:
            task = connection.execute("SELECT * FROM tasks WHERE id=?", (batch["id"],)).fetchone()
            outputs = connection.execute(
                "SELECT id,signature FROM mix_outputs WHERE batch_id=? ORDER BY created_at,id",
                (batch["id"],),
            ).fetchall()
        self.assertEqual(task["type"], "remix_final")
        self.assertEqual(task["status"], "queued")
        self.assertEqual(task["total"], 2)

        items_by_signature = {item["signature"]: item for item in plan["items"]}
        output_jobs = [
            {"output_id": row["id"], "item": items_by_signature[row["signature"]]}
            for row in outputs
        ]

        def fake_render(item, current_spec, media, output_path, kind):
            os.makedirs(os.path.dirname(output_path), exist_ok=True)
            with open(output_path, "wb") as handle:
                handle.write(b"fake-mp4")
            return 1.25

        with patch("services.remix.renderer.render_item", side_effect=fake_render):
            run_render_batch(batch["id"], spec, output_jobs, {}, task["job_dir"], "final", export_name="夏日测试")

        with db.db_conn() as connection:
            task = connection.execute("SELECT * FROM tasks WHERE id=?", (batch["id"],)).fetchone()
            mp4_paths = [row["file_path"] for row in connection.execute(
                "SELECT file_path FROM mix_outputs WHERE batch_id=? ORDER BY created_at,id",
                (batch["id"],),
            ).fetchall()]
        self.assertEqual(task["status"], "done")
        self.assertEqual(task["done"], 2)
        self.assertTrue(os.path.isfile(task["out_path"]))
        self.assertTrue(os.path.basename(task["out_path"]).startswith("夏日测试_高清成片_"))
        with zipfile.ZipFile(task["out_path"]) as archive:
            self.assertEqual(sorted(archive.namelist()), sorted(os.path.basename(path) for path in mp4_paths))

        tasks_response = self.client.get("/tasks")
        self.assertTrue(any(item["id"] == batch["id"] for item in tasks_response.get_json()["tasks"]))
        download_response = self.client.get(f"/download/{batch['id']}")
        self.assertEqual(download_response.status_code, 200)
        self.assertEqual(download_response.mimetype, "application/zip")
        download_response.close()

        artifacts_response = self.client.get("/api/remix/artifacts")
        artifacts = artifacts_response.get_json()["artifacts"]
        self.assertEqual([item["id"] for item in artifacts], [batch["id"]])
        archive_path = task["out_path"]
        delete_response = self.client.delete(f"/api/remix/artifacts/{batch['id']}")
        self.assertEqual(delete_response.status_code, 200)
        self.assertFalse(os.path.exists(archive_path))
        self.assertTrue(all(os.path.isfile(path) for path in mp4_paths))
        with db.db_conn() as connection:
            self.assertIsNone(connection.execute(
                "SELECT out_path FROM tasks WHERE id=?", (batch["id"],),
            ).fetchone()["out_path"])


class RemixOnlyAccessTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_db_path = db.DB_PATH
        db.DB_PATH = os.path.join(self.temp_dir.name, "test.db")
        db.init_db()
        app.config.update(TESTING=True)
        self.client = app.test_client()
        with self.client.session_transaction() as session:
            session["user"] = "trial-user"
            session["role"] = "remix_only"

        now = remix_routes._now()
        with db.db_conn() as connection:
            connection.execute(
                "INSERT INTO tasks(id,user,type,title,status,created_at,updated_at,input_path,out_path,job_dir) VALUES(?,?,?,?,?,?,?,?,?,?)",
                ("legacy-task", "trial-user", "extract", "文案提取", "done", now, now, "/private/input.xlsx", "/private/output.xlsx", "/private/job"),
            )
            connection.execute(
                "INSERT INTO tasks(id,user,type,title,status,created_at,updated_at,input_path,out_path,job_dir) VALUES(?,?,?,?,?,?,?,?,?,?)",
                ("remix-task", "trial-user", "remix_final", "混剪成片", "done", now, now, "/private/input.mp4", "/private/output.zip", "/private/job"),
            )

    def tearDown(self):
        db.DB_PATH = self.original_db_path
        self.temp_dir.cleanup()

    def test_remix_only_user_can_use_remix_but_cannot_access_copy_or_admin_workbench(self):
        self.assertEqual(self.client.get("/").status_code, 302)
        self.assertEqual(self.client.get("/").headers["Location"], "/remix")
        self.assertEqual(self.client.get("/remix").status_code, 200)
        self.assertEqual(self.client.get("/api/remix/projects").status_code, 200)

        self.assertEqual(self.client.get("/app_config").status_code, 403)
        self.assertEqual(self.client.get("/users").status_code, 403)
        self.assertEqual(self.client.post("/start", json={}).status_code, 403)
        self.assertEqual(self.client.get("/download/legacy-task").status_code, 403)
        self.assertEqual(self.client.get("/web/index.html").status_code, 403)

    def test_remix_only_user_can_logout(self):
        response = self.client.post("/logout")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/login")
        with self.client.session_transaction() as session:
            self.assertNotIn("user", session)

    def test_remix_only_users_configures_login_role_and_redirect(self):
        username = "remix-role-qa"
        with patch.dict(os.environ, {
            "PLATFORM_USERS": f"{username}:test-password",
            "REMIX_ONLY_USERS": username,
        }, clear=False):
            client = app.test_client()
            response = client.post("/login", data={"username": username, "password": "test-password"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/remix")
        with client.session_transaction() as session:
            self.assertEqual(session["role"], "remix_only")

    def test_remix_only_tasks_are_filtered_and_do_not_return_server_paths(self):
        response = self.client.get("/tasks")
        self.assertEqual(response.status_code, 200)
        tasks = response.get_json()["tasks"]
        self.assertEqual([task["id"] for task in tasks], ["remix-task"])
        self.assertNotIn("input_path", tasks[0])
        self.assertNotIn("out_path", tasks[0])
        self.assertNotIn("job_dir", tasks[0])


class PublicTrialSecurityTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_db_path = db.DB_PATH
        self.original_login_max_failures = auth.LOGIN_MAX_FAILURES
        self.original_login_window_seconds = auth.LOGIN_WINDOW_SECONDS
        self.original_login_lock_seconds = auth.LOGIN_LOCK_SECONDS
        db.DB_PATH = os.path.join(self.temp_dir.name, "test.db")
        db.init_db()
        app.config.update(TESTING=True)
        auth._login_failures.clear()
        self.client = app.test_client()

    def tearDown(self):
        auth._login_failures.clear()
        auth.LOGIN_MAX_FAILURES = self.original_login_max_failures
        auth.LOGIN_WINDOW_SECONDS = self.original_login_window_seconds
        auth.LOGIN_LOCK_SECONDS = self.original_login_lock_seconds
        db.DB_PATH = self.original_db_path
        self.temp_dir.cleanup()

    def test_hashed_platform_password_can_login(self):
        username, password = "hashed-user", "safe-password"
        with patch.dict(os.environ, {"PLATFORM_USERS": f"{username}:{auth.password_hash(password)}"}, clear=False):
            response = self.client.post("/login", data={"username": username, "password": password})
        self.assertEqual(response.status_code, 302)
        with db.db_conn() as connection:
            event = connection.execute(
                "SELECT event_type,username FROM security_events ORDER BY created_at DESC LIMIT 1"
            ).fetchone()
        self.assertEqual(dict(event), {"event_type": "login_success", "username": username})

    def test_login_is_rate_limited_after_repeated_failures(self):
        auth.LOGIN_MAX_FAILURES = 2
        auth.LOGIN_WINDOW_SECONDS = 60
        auth.LOGIN_LOCK_SECONDS = 60
        with patch.dict(os.environ, {"PLATFORM_USERS": "limited-user:correct-password"}, clear=False):
            self.assertEqual(self.client.post("/login", data={"username": "limited-user", "password": "wrong"}).status_code, 200)
            self.assertEqual(self.client.post("/login", data={"username": "limited-user", "password": "wrong"}).status_code, 429)
            self.assertEqual(self.client.post("/login", data={"username": "limited-user", "password": "correct-password"}).status_code, 429)

    def test_cross_origin_write_request_is_rejected(self):
        with self.client.session_transaction() as session:
            session["user"] = "owner"
        response = self.client.post(
            "/api/remix/projects",
            json={"name": "不应创建"},
            headers={"Origin": "https://attacker.example"},
        )
        self.assertEqual(response.status_code, 403)


class RemixRendererTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.video_main = os.path.join(self.temp_dir.name, "main.mp4")
        self.video_original = os.path.join(self.temp_dir.name, "original.mp4")
        self.audio = os.path.join(self.temp_dir.name, "bgm-one.wav")
        self.audio_two = os.path.join(self.temp_dir.name, "bgm-two.wav")
        self.watermark = os.path.join(self.temp_dir.name, "watermark.png")
        self.output = os.path.join(self.temp_dir.name, "output", "preview.mp4")
        self._make_video(self.video_main, "red", 440)
        self._make_video(self.video_original, "blue", 660)
        self._make_audio(self.audio, 330)
        self._make_audio(self.audio_two, 550)
        subprocess.run([
            "ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
            "color=c=white@0.8:s=72x30:r=1", "-frames:v", "1", self.watermark,
        ], check=True)

    def tearDown(self):
        self.temp_dir.cleanup()

    def _make_audio(self, target, frequency):
        subprocess.run([
            "ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
            f"sine=frequency={frequency}:sample_rate=48000:duration=0.8",
            "-c:a", "pcm_s16le", target,
        ], check=True)

    def _make_video(self, target, color, frequency):
        subprocess.run([
            "ffmpeg", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", f"color=c={color}:s=180x320:r=24:d=0.45",
            "-f", "lavfi", "-i", f"sine=frequency={frequency}:sample_rate=48000:duration=0.45",
            "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", target,
        ], check=True)

    def test_preview_renders_smart_shots_with_two_bgm_ranges(self):
        spec = {
            "resolution": "720x1280", "fps": 30, "audio_type": "bgm_timeline",
            "slots": [
                {"id": "main", "use_original": False, "clip_assets": [{"id": "main-clip", "volume": 0.5}, {"id": "second-clip", "volume": 0.6}]},
                {"id": "original", "use_original": True, "original_volume": 0.65, "clip_assets": [{"id": "original-clip", "volume": 0.6}]},
            ],
            "audio_assets": [
                {"id": "bgm-one", "volume": 0.85, "start_slot": 1, "end_slot": 1},
                {"id": "bgm-two", "volume": 0.75, "start_slot": 2, "end_slot": 2},
            ],
        }
        item = {
            "audio_layout": [
                {"audio_id": "bgm-one", "audio_name": "BGM 1", "start_slot": 1, "end_slot": 1},
                {"audio_id": "bgm-two", "audio_name": "BGM 2", "start_slot": 2, "end_slot": 2},
            ],
            "segments": [
                {"slot_id": "main", "slot_index": 1, "use_original": False, "clips": [
                    {"clip_id": "main-clip", "clip_name": "镜头 1", "clip_volume": 0.5},
                    {"clip_id": "second-clip", "clip_name": "镜头 2", "clip_volume": 0.6},
                ]},
                {"slot_id": "original", "slot_index": 2, "use_original": True, "clips": [
                    {"clip_id": "original-clip", "clip_name": "原声镜头", "clip_volume": 0.6},
                ]},
            ],
        }
        media = {
            "main-clip": {"stored_path": self.video_main},
            "second-clip": {"stored_path": self.video_original},
            "original-clip": {"stored_path": self.video_original},
            "bgm-one": {"stored_path": self.audio},
            "bgm-two": {"stored_path": self.audio_two},
        }

        duration = render_item(item, spec, media, self.output, kind="preview")
        result = probe_media(self.output)
        self.assertTrue(result["has_video"])
        self.assertTrue(result["has_audio"])
        self.assertEqual((result["width"], result["height"]), (360, 640))
        self.assertGreater(duration, 1.2)
        self.assertAlmostEqual(result["duration"], duration, delta=0.2)

    def test_preview_renders_global_bgm_with_optional_original_audio(self):
        spec = {
            "resolution": "720x1280",
            "fps": 30,
            "audio_type": "bgm_global",
            "slots": [
                {"id": "main", "name": "无原声段", "use_original": False, "clip_assets": [{"id": "main-clip"}]},
                {"id": "original", "name": "原声段", "use_original": True, "clip_assets": [{"id": "original-clip"}]},
            ],
            "audio_assets": [{"id": "bgm-one", "name": "全局 BGM", "volume": 0.8}],
        }
        item = build_plan(spec, 1, 42)["items"][0]
        media = {
            "main-clip": {"stored_path": self.video_main},
            "original-clip": {"stored_path": self.video_original},
            "bgm-one": {"stored_path": self.audio},
        }

        duration = render_item(item, spec, media, self.output, kind="preview")
        result = probe_media(self.output)
        self.assertEqual(item["audio_layout"][0]["start_slot"], 1)
        self.assertEqual(item["audio_layout"][0]["end_slot"], 2)
        self.assertTrue(result["has_video"])
        self.assertTrue(result["has_audio"])
        self.assertAlmostEqual(result["duration"], duration, delta=0.2)

    def test_original_clip_can_render_without_bgm(self):
        spec = {
            "resolution": "720x1280", "fps": 30, "audio_type": "bgm_global",
            "slots": [{
                "id": "original", "use_original": True,
                "clip_assets": [{"id": "original-clip", "use_bgm": False}],
            }],
            "audio_assets": [{"id": "bgm-one", "volume": 0.8}],
        }
        item = build_plan(spec, 1, 42)["items"][0]
        media = {
            "original-clip": {"stored_path": self.video_original},
            "bgm-one": {"stored_path": self.audio},
        }

        with patch("services.remix.renderer._make_bgm_original_audio", wraps=remix_renderer._make_bgm_original_audio) as mix:
            duration = render_item(item, spec, media, self.output, kind="preview")

        mix.assert_not_called()
        result = probe_media(self.output)
        self.assertTrue(result["has_audio"])
        self.assertAlmostEqual(result["duration"], duration, delta=0.2)

    def test_non_original_clip_without_bgm_renders_silence(self):
        spec = {
            "resolution": "720x1280", "fps": 30,
            "slots": [{"id": "silent", "use_original": False, "clip_assets": [{"id": "main-clip"}]}],
            "audio_assets": [],
        }
        item = build_plan(spec, 1, 42)["items"][0]
        duration = render_item(item, spec, {"main-clip": {"stored_path": self.video_main}}, self.output, kind="preview")
        result = probe_media(self.output)
        self.assertTrue(result["has_audio"])
        self.assertAlmostEqual(result["duration"], duration, delta=0.2)

    def test_renderer_rejects_original_audio_bound_to_another_visual_clip(self):
        spec = {
            "resolution": "720x1280", "fps": 30,
            "slots": [{"id": "original", "use_original": True, "clip_assets": [{"id": "main-clip"}]}],
            "audio_assets": [],
        }
        item = {
            "audio_layout": [],
            "segments": [{
                "slot_id": "original", "slot_index": 1, "use_original": True,
                "clips": [{
                    "clip_id": "main-clip", "clip_name": "画面镜头",
                    "original_audio_clip_id": "original-clip",
                }],
            }],
        }
        media = {
            "main-clip": {"stored_path": self.video_main},
            "original-clip": {"stored_path": self.video_original},
        }
        with self.assertRaisesRegex(ValueError, "原声绑定与画面不一致"):
            render_item(item, spec, media, self.output, kind="preview")

    def test_preview_renders_project_image_watermark(self):
        spec = {
            "resolution": "720x1280", "fps": 30, "audio_type": "bgm_global",
            "watermark": {"enabled": True, "asset_id": "watermark", "position": "top_right", "scale": 0.2, "opacity": 0.7},
            "slots": [{"id": "main", "use_original": False, "clip_assets": [{"id": "main-clip"}]}],
            "audio_assets": [{"id": "bgm-one", "volume": 0.8}],
        }
        item = build_plan(spec, 1, 42)["items"][0]
        media = {
            "main-clip": {"stored_path": self.video_main},
            "bgm-one": {"stored_path": self.audio},
            "watermark": {"stored_path": self.watermark},
        }
        duration = render_item(item, spec, media, self.output, kind="preview")
        result = probe_media(self.output)
        self.assertTrue(result["has_video"])
        self.assertTrue(result["has_audio"])
        self.assertAlmostEqual(result["duration"], duration, delta=0.2)


if __name__ == "__main__":
    unittest.main()
