import io
import os
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import db
import routes.remix_routes as remix_routes
from app import app
from services.remix.planner import build_plan, calculate_capacity
from services.remix.media_probe import probe_media
from services.remix.renderer import render_item


def sample_spec():
    return {
        "slots": [
            {
                "id": "hook",
                "name": "钩子",
                "required": True,
                "sound_mode": "main",
                "clip_assets": [
                    {"id": "hook-1", "name": "钩子 1"},
                    {"id": "hook-2", "name": "钩子 2"},
                ],
            },
            {
                "id": "demo",
                "name": "产品展示",
                "required": True,
                "sound_mode": "original",
                "clip_assets": [
                    {"id": "demo-1", "name": "展示 1"},
                    {"id": "demo-2", "name": "展示 2"},
                ],
            },
        ],
        "audio_assets": [
            {"id": "audio-1", "name": "口播 1"},
            {"id": "audio-2", "name": "口播 2"},
        ],
        "target_count": 8,
        "seed": 42,
        "dedupe": True,
    }


class RemixPlannerTests(unittest.TestCase):
    def test_capacity_and_unique_signatures(self):
        spec = sample_spec()
        self.assertEqual(calculate_capacity(spec), 8)
        plan = build_plan(spec, 8, 42)
        signatures = {item["signature"] for item in plan["items"]}
        self.assertEqual(len(signatures), 8)
        self.assertEqual(plan["items"][0]["original_sound_slots"], ["产品展示"])

    def test_target_cannot_exceed_capacity(self):
        with self.assertRaisesRegex(ValueError, "最多只能生成 8"):
            build_plan(sample_spec(), 9, 42)

    def test_voiceover_audio_is_ignored_when_every_slot_uses_original_sound(self):
        spec = sample_spec()
        spec["audio_type"] = "voiceover"
        for slot in spec["slots"]:
            slot["sound_mode"] = "original"
        self.assertEqual(calculate_capacity(spec), 4)
        plan = build_plan(spec, 4, 42)
        self.assertTrue(all(item["audio_id"] is None for item in plan["items"]))

        spec["audio_type"] = "bgm"
        self.assertEqual(calculate_capacity(spec), 8)


class RemixApiTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_db_path = db.DB_PATH
        self.original_media_dir = remix_routes.REMIX_MEDIA_DIR
        self.original_output_dir = remix_routes.REMIX_OUTPUT_DIR
        db.DB_PATH = os.path.join(self.temp_dir.name, "test.db")
        remix_routes.REMIX_MEDIA_DIR = os.path.join(self.temp_dir.name, "media")
        remix_routes.REMIX_OUTPUT_DIR = os.path.join(self.temp_dir.name, "outputs")
        db.init_db()
        app.config.update(TESTING=True)
        self.client = app.test_client()
        self.login_as("owner")

    def tearDown(self):
        db.DB_PATH = self.original_db_path
        remix_routes.REMIX_MEDIA_DIR = self.original_media_dir
        remix_routes.REMIX_OUTPUT_DIR = self.original_output_dir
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

        response = self.client.post(
            f"/api/remix/projects/{project['id']}/plan",
            json={"target_count": 8, "seed": 42},
        )
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertEqual(body["capacity"], 8)
        self.assertEqual(len({item["signature"] for item in body["items"]}), 8)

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


class RemixRendererTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.video_main = os.path.join(self.temp_dir.name, "main.mp4")
        self.video_original = os.path.join(self.temp_dir.name, "original.mp4")
        self.audio = os.path.join(self.temp_dir.name, "voice.wav")
        self.output = os.path.join(self.temp_dir.name, "output", "preview.mp4")
        self._make_video(self.video_main, "red", 440)
        self._make_video(self.video_original, "blue", 660)
        subprocess.run([
            "ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
            "sine=frequency=330:sample_rate=48000:duration=0.8",
            "-c:a", "pcm_s16le", self.audio,
        ], check=True)

    def tearDown(self):
        self.temp_dir.cleanup()

    def _make_video(self, target, color, frequency):
        subprocess.run([
            "ffmpeg", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", f"color=c={color}:s=180x320:r=24:d=0.45",
            "-f", "lavfi", "-i", f"sine=frequency={frequency}:sample_rate=48000:duration=0.45",
            "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", target,
        ], check=True)

    def test_preview_render_has_video_audio_and_expected_duration(self):
        spec = {
            "resolution": "720x1280",
            "fps": 30,
            "audio_type": "voiceover",
            "master_volume": 0.9,
            "main_track_volume": 0.8,
            "original_volume": 0.7,
            "slots": [
                {"id": "main", "sound_mode": "main", "main_volume": 0.75, "clip_assets": [{"id": "main-clip", "volume": 0.5}]},
                {"id": "original", "sound_mode": "original", "original_volume": 0.65, "clip_assets": [{"id": "original-clip", "volume": 0.6}]},
            ],
            "audio_assets": [{"id": "voice", "volume": 0.85}],
        }
        item = {
            "audio_id": "voice",
            "segments": [
                {"slot_id": "main", "clip_id": "main-clip", "clip_name": "主音轨片段", "sound_mode": "main"},
                {"slot_id": "original", "clip_id": "original-clip", "clip_name": "原声片段", "sound_mode": "original"},
            ],
        }
        media = {
            "main-clip": {"stored_path": self.video_main},
            "original-clip": {"stored_path": self.video_original},
            "voice": {"stored_path": self.audio},
        }

        duration = render_item(item, spec, media, self.output, kind="preview")
        result = probe_media(self.output)
        self.assertTrue(result["has_video"])
        self.assertTrue(result["has_audio"])
        self.assertEqual((result["width"], result["height"]), (360, 640))
        self.assertGreater(duration, 1.1)
        self.assertAlmostEqual(result["duration"], duration, delta=0.2)

    def test_bgm_render_mixes_ducked_music_with_original_track(self):
        spec = {
            "resolution": "720x1280",
            "fps": 30,
            "audio_type": "bgm",
            "master_volume": 1,
            "main_track_volume": 0.8,
            "original_volume": 0.7,
            "bgm_duck_volume": 0.2,
            "slots": [
                {"id": "main", "main_volume": 1, "clip_assets": [{"id": "main-clip", "volume": 1}]},
                {"id": "original", "original_volume": 1, "clip_assets": [{"id": "original-clip", "volume": 1}]},
            ],
            "audio_assets": [{"id": "voice", "volume": 1}],
        }
        item = {
            "audio_id": "voice",
            "segments": [
                {"slot_id": "main", "clip_id": "main-clip", "clip_name": "主音轨片段", "sound_mode": "main"},
                {"slot_id": "original", "clip_id": "original-clip", "clip_name": "原声片段", "sound_mode": "original"},
            ],
        }
        media = {
            "main-clip": {"stored_path": self.video_main},
            "original-clip": {"stored_path": self.video_original},
            "voice": {"stored_path": self.audio},
        }
        bgm_output = os.path.join(self.temp_dir.name, "output", "bgm-preview.mp4")

        duration = render_item(item, spec, media, bgm_output, kind="preview")
        result = probe_media(bgm_output)
        self.assertTrue(result["has_video"])
        self.assertTrue(result["has_audio"])
        self.assertGreater(duration, 0.8)


if __name__ == "__main__":
    unittest.main()
