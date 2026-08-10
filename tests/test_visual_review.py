import json
import os
import tempfile
import unittest
from unittest.mock import patch

import openpyxl

import db
from app import app
from services import visual_review


class VisualReviewMappingTests(unittest.TestCase):
    def test_ordered_segments_map_to_exact_asr_timestamps(self):
        ordered = visual_review.parse_ordered_segments(
            "钩子：姐妹们别再乱买了｜痛点：脸干起皮还卡粉｜功效：这款可以补水"
        )
        timeline = [
            {"text": "姐妹们别再乱买了", "start_ms": 100, "end_ms": 1100},
            {"text": "脸干起皮", "start_ms": 1200, "end_ms": 2100},
            {"text": "还卡粉", "start_ms": 2150, "end_ms": 2800},
            {"text": "这款可以补水", "start_ms": 2900, "end_ms": 3900},
        ]
        mapped = visual_review.map_segments_to_timeline(ordered, timeline)

        self.assertEqual([(item["start_ms"], item["end_ms"]) for item in mapped], [
            (100, 1100), (1200, 2800), (2900, 3900),
        ])
        self.assertTrue(all(item["mapping_status"] == "mapped" for item in mapped))

    def test_unmatched_text_is_not_given_a_fake_precise_timestamp(self):
        mapped = visual_review.map_segments_to_timeline(
            [{"label": "钩子", "text": "原文中不存在"}],
            [{"text": "真实文案", "start_ms": 500, "end_ms": 1500}],
        )
        self.assertEqual(mapped[0]["mapping_status"], "unmapped")
        self.assertEqual(mapped[0]["start_ms"], 0)
        self.assertEqual(mapped[0]["end_ms"], 1500)

    def test_prepare_review_segments_uses_hidden_media_id(self):
        with tempfile.TemporaryDirectory() as folder:
            structure_path = os.path.join(folder, "structure.xlsx")
            workbook = openpyxl.Workbook()
            sheet = workbook.active
            sheet.append(["素材ID", "抖音链接", "文案", "顺序拆解"])
            sheet.append([
                "media-1", "https://example.com/1", "开场，然后展示产品",
                "钩子：开场｜买点：然后展示产品",
            ])
            workbook.save(structure_path)
            manifest_path = os.path.join(folder, visual_review.SOURCE_MANIFEST_NAME)
            visual_review._write_json_atomic(manifest_path, {
                "records": [{
                    "media_id": "media-1",
                    "source_url": "https://example.com/1",
                    "title": "测试视频",
                    "media_relpath": "review_media/media-1.mp4",
                    "transcript": "开场，然后展示产品",
                    "asr_segments": [
                        {"text": "开场", "start_ms": 0, "end_ms": 900},
                        {"text": "然后展示产品", "start_ms": 1000, "end_ms": 2400},
                    ],
                }],
            })

            segments, warnings = visual_review.prepare_review_segments(structure_path, manifest_path)

        self.assertEqual(len(segments), 2)
        self.assertEqual(segments[1]["start_ms"], 1000)
        self.assertEqual(segments[1]["end_ms"], 2400)
        self.assertEqual(warnings, {"missing_media_rows": 0, "unmapped_segments": 0})


class KimiDecisionTests(unittest.TestCase):
    def test_only_high_confidence_clear_non_ai_is_auto_passed(self):
        high = visual_review.parse_kimi_result(json.dumps({
            "decision": "clear_non_ai",
            "non_ai_confidence": 0.97,
            "ai_types": [],
            "frame_quality": "sufficient",
            "evidence": ["真人实拍连续"],
            "reason": "未见 AI 痕迹",
        }, ensure_ascii=False))
        low = visual_review.parse_kimi_result(json.dumps({
            "decision": "clear_non_ai",
            "non_ai_confidence": 0.94,
            "ai_types": [],
            "frame_quality": "sufficient",
        }, ensure_ascii=False))

        self.assertEqual(high["review_status"], "auto_passed")
        self.assertEqual(low["review_status"], "needs_review")

    def test_suspected_ai_type_is_normalized_for_manual_queue(self):
        result = visual_review.parse_kimi_result(json.dumps({
            "decision": "疑似AI",
            "non_ai_confidence": 18,
            "ai_types": ["数字人", "AI 图片"],
            "frame_quality": "sufficient",
        }, ensure_ascii=False))
        self.assertEqual(result["ai_decision"], "suspected_ai")
        self.assertEqual(result["ai_types"], ["digital_human", "ai_image"])
        self.assertEqual(result["review_status"], "needs_review")

    def test_kimi_request_uses_visual_input_json_mode_and_disables_thinking(self):
        class Response:
            status_code = 200

            @staticmethod
            def json():
                return {"choices": [{"message": {"content": json.dumps({
                    "decision": "uncertain", "non_ai_confidence": 0.5,
                    "ai_types": [], "frame_quality": "insufficient",
                })}}]}

        with tempfile.TemporaryDirectory() as folder:
            image_path = os.path.join(folder, "sheet.jpg")
            with open(image_path, "wb") as handle:
                handle.write(b"fake-jpeg")
            with patch.object(visual_review, "KIMI_API_KEY", "test-key"), patch.object(
                visual_review.requests, "post", return_value=Response()
            ) as post:
                visual_review.call_kimi(image_path, {"label": "钩子", "text": "测试文案"})

        payload = post.call_args.kwargs["json"]
        self.assertEqual(payload["model"], "kimi-k2.6")
        self.assertEqual(payload["thinking"], {"type": "disabled"})
        self.assertEqual(payload["response_format"], {"type": "json_object"})
        self.assertEqual(payload["messages"][1]["content"][0]["type"], "image_url")


class HumanReviewPersistenceTests(unittest.TestCase):
    def test_confirmed_ai_requires_type_and_is_persisted(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "review.json")
            visual_review._write_json_atomic(path, {
                "segments": [{"id": "seg-1", "review_status": "needs_review", "human_decision": ""}],
            })
            with self.assertRaisesRegex(ValueError, "至少选择一种"):
                visual_review.update_human_review(path, "seg-1", {
                    "human_decision": "confirmed_ai", "human_types": [],
                }, "reviewer")
            _segment, summary = visual_review.update_human_review(path, "seg-1", {
                "human_decision": "confirmed_ai",
                "human_types": ["AI 图片"],
                "human_note": "人物边缘异常",
            }, "reviewer")
            saved = visual_review.load_json(path)["segments"][0]

        self.assertEqual(saved["human_types"], ["ai_image"])
        self.assertEqual(saved["reviewed_by"], "reviewer")
        self.assertEqual(summary["pending"], 0)


class VisualReviewRouteTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_db_path = db.DB_PATH
        db.DB_PATH = os.path.join(self.temp_dir.name, "test.db")
        db.init_db()
        self.review_path = os.path.join(self.temp_dir.name, "review.json")
        self.media_path = os.path.join(self.temp_dir.name, "review_media", "media-1.mp4")
        os.makedirs(os.path.dirname(self.media_path), exist_ok=True)
        with open(self.media_path, "wb") as handle:
            handle.write(b"video-bytes")
        self.contact_path = os.path.join(self.temp_dir.name, "visual_review", "contact_sheets", "media-1", "auto.jpg")
        os.makedirs(os.path.dirname(self.contact_path), exist_ok=True)
        with open(self.contact_path, "wb") as handle:
            handle.write(b"jpeg-bytes")
        visual_review._write_json_atomic(self.review_path, {
            "status": "done",
            "segments": [
                {
                    "id": "auto", "media_id": "media-1", "media_relpath": "review_media/media-1.mp4",
                    "review_status": "auto_passed", "human_decision": "",
                    "contact_sheet_relpath": "visual_review/contact_sheets/media-1/auto.jpg",
                    "text": "自然画面", "start_ms": 0, "end_ms": 1000,
                },
                {
                    "id": "suspect", "media_id": "media-1", "media_relpath": "review_media/media-1.mp4",
                    "review_status": "needs_review", "human_decision": "", "human_types": [],
                    "contact_sheet_relpath": "", "text": "疑似片段", "start_ms": 0, "end_ms": 1000,
                },
            ],
        })
        with db.db_conn() as connection:
            connection.execute(
                "INSERT INTO tasks(id,user,type,title,status,created_at,updated_at,total,done,out_path,job_dir) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    "review-job", "owner", "visual_review", "AI 画面审核", "done",
                    "2026-08-08 10:00:00", "2026-08-08 10:00:00", 2, 2,
                    self.review_path, self.temp_dir.name,
                ),
            )
        app.config.update(TESTING=True, SECRET_KEY="test-secret")
        self.client = app.test_client()

    def tearDown(self):
        db.DB_PATH = self.original_db_path
        self.temp_dir.cleanup()

    def _login(self, username="owner"):
        with self.client.session_transaction() as flask_session:
            flask_session["user"] = username
            flask_session["role"] = "internal"

    def test_api_returns_auto_passed_and_suspected_segments_for_visual_matching(self):
        self._login()
        response = self.client.get("/api/visual-review/review-job")
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual([item["id"] for item in data["segments"]], ["auto", "suspect"])
        self.assertEqual(data["summary"]["auto_passed"], 1)
        self.assertNotIn("media_relpath", data["segments"][0])
        self.assertNotIn("contact_sheet_relpath", data["segments"][0])
        self.assertTrue(data["segments"][0]["contact_sheet_url"].endswith("/contact/auto"))

    def test_document_workbench_contains_visual_review_panel(self):
        self._login()
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("AI 画面审核工作台", response.get_data(as_text=True))
        self.assertIn("结构与画面对照", response.get_data(as_text=True))
        self.assertIn('data-vr-filter="auto_passed"', response.get_data(as_text=True))
        response.close()

    def test_other_user_cannot_read_review_or_media(self):
        self._login("other")
        self.assertEqual(self.client.get("/api/visual-review/review-job").status_code, 404)
        self.assertEqual(self.client.get("/api/visual-review/review-job/media/media-1").status_code, 404)

    def test_owner_can_save_human_label(self):
        self._login()
        response = self.client.post(
            "/api/visual-review/review-job/segments/suspect",
            json={"human_decision": "confirmed_no_ai", "human_types": []},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["summary"]["pending"], 0)

    def test_owner_video_preview_supports_range_requests(self):
        self._login()
        response = self.client.get(
            "/api/visual-review/review-job/media/media-1",
            headers={"Range": "bytes=0-4"},
        )
        self.assertEqual(response.status_code, 206)
        self.assertEqual(response.data, b"video")
        response.close()

    def test_owner_can_view_auto_passed_contact_sheet(self):
        self._login()
        response = self.client.get("/api/visual-review/review-job/contact/auto")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, b"jpeg-bytes")
        response.close()


if __name__ == "__main__":
    unittest.main()
