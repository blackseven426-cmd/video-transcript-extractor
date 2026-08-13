import json
import os
import queue
import tempfile
import unittest
from io import BytesIO
from unittest.mock import patch

import openpyxl
from PIL import Image

import db
from app import app
from services import visual_review
from task_queue import _jobs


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
    LABELS = [
        {"id": "creative_opening", "name": "创意开屏", "description": "视觉开屏"},
        {"id": "product_display", "name": "产品展示", "description": "产品主体画面"},
    ]

    def test_only_high_confidence_clear_non_ai_is_auto_passed(self):
        high = visual_review.parse_kimi_result(json.dumps({
            "frame_recognizable": True,
            "non_ai_confidence": 0.80,
            "evidence": ["真人实拍连续"],
            "reason": "未见 AI 痕迹",
        }, ensure_ascii=False), self.LABELS)
        low = visual_review.parse_kimi_result(json.dumps({
            "frame_recognizable": True,
            "non_ai_confidence": 0.79,
        }, ensure_ascii=False), self.LABELS)

        self.assertEqual(high["review_status"], "auto_passed")
        self.assertEqual(low["review_status"], "needs_review")

    def test_low_non_ai_confidence_auto_marks_ai_and_maps_business_type(self):
        result = visual_review.parse_kimi_result(json.dumps({
            "frame_recognizable": True,
            "non_ai_confidence": 18,
            "suggested_ai_type": "创意开屏",
            "alternate_ai_type": "产品展示",
            "type_confidence": 0.76,
        }, ensure_ascii=False), self.LABELS)
        self.assertEqual(result["ai_decision"], "suspected_ai")
        self.assertEqual(result["review_status"], "auto_ai")
        self.assertEqual(result["suggested_type_id"], "creative_opening")
        self.assertEqual(result["alternate_type_id"], "product_display")

    def test_unrecognizable_frames_do_not_count_as_ai(self):
        result = visual_review.parse_kimi_result(json.dumps({
            "frame_recognizable": False,
            "non_ai_confidence": 0.05,
            "suggested_ai_type": "创意开屏",
        }, ensure_ascii=False), self.LABELS)

        self.assertEqual(result["review_status"], "unrecognized")
        self.assertEqual(result["ai_decision"], "uncertain")

    def test_kimi_request_uses_visual_input_json_mode_and_disables_thinking(self):
        class Response:
            status_code = 200

            @staticmethod
            def json():
                return {"choices": [{"message": {"content": json.dumps({
                    "frame_recognizable": True, "non_ai_confidence": 0.5,
                    "suggested_ai_type": "产品展示",
                })}}]}

        with tempfile.TemporaryDirectory() as folder:
            image_path = os.path.join(folder, "sheet.jpg")
            with open(image_path, "wb") as handle:
                handle.write(b"fake-jpeg")
            with patch.object(visual_review, "KIMI_API_KEY", "test-key"), patch.object(
                visual_review.requests, "post", return_value=Response()
            ) as post:
                visual_review.call_kimi(
                    image_path,
                    {"label": "钩子", "text": "测试文案"},
                    labels=self.LABELS,
                )

        payload = post.call_args.kwargs["json"]
        self.assertEqual(payload["model"], "kimi-k2.6")
        self.assertEqual(payload["thinking"], {"type": "disabled"})
        self.assertEqual(payload["response_format"], {"type": "json_object"})
        self.assertEqual(payload["messages"][1]["content"][0]["type"], "image_url")


class HumanReviewPersistenceTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_db_path = db.DB_PATH
        db.DB_PATH = os.path.join(self.temp_dir.name, "test.db")
        db.init_db()

    def tearDown(self):
        db.DB_PATH = self.original_db_path
        self.temp_dir.cleanup()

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
                "human_types": ["创意开屏"],
                "human_note": "人物边缘异常",
            }, "reviewer")
            saved = visual_review.load_json(path)["segments"][0]

        self.assertEqual(saved["human_types"], ["creative_opening"])
        self.assertEqual(saved["reviewed_by"], "reviewer")
        self.assertEqual(summary["pending"], 0)

    def test_unknown_or_disabled_type_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "review.json")
            visual_review._write_json_atomic(path, {
                "segments": [{"id": "seg-1", "review_status": "needs_review", "human_decision": ""}],
            })
            with self.assertRaisesRegex(ValueError, "至少选择一种"):
                visual_review.update_human_review(path, "seg-1", {
                    "human_decision": "confirmed_ai",
                    "human_types": ["旧技术类型"],
                }, "reviewer")

    def test_auto_ai_segment_accepts_final_type_and_records_action(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "review.json")
            visual_review._write_json_atomic(path, {
                "segments": [{"id": "seg-1", "review_status": "auto_ai", "human_decision": ""}],
            })
            visual_review.update_human_review(path, "seg-1", {
                "human_decision": "confirmed_ai",
                "human_types": ["product_display"],
                "type_action": "adopted_suggestion",
            }, "reviewer")
            saved = visual_review.load_json(path)["segments"][0]

        self.assertEqual(saved["human_types"], ["product_display"])
        self.assertEqual(saved["type_action"], "adopted_suggestion")

    def test_auto_ai_confirmed_no_ai_is_complete_without_type(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "review.json")
            visual_review._write_json_atomic(path, {
                "segments": [{
                    "id": "seg-1", "review_status": "auto_ai",
                    "human_decision": "", "human_types": [],
                }],
            })

            segment, summary = visual_review.update_human_review(path, "seg-1", {
                "human_decision": "confirmed_no_ai",
                "human_types": [],
            }, "reviewer")

        self.assertEqual(segment["human_decision"], "confirmed_no_ai")
        self.assertEqual(segment["human_types"], [])
        self.assertEqual(summary["pending_type"], 0)
        self.assertEqual(summary["pending"], 0)

    def test_audio_human_review_is_persisted(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "review.json")
            visual_review._write_json_atomic(path, {
                "segments": [],
                "audio_reviews": [{"media_id": "media-1", "status": "suspected_ai"}],
            })
            _item, summary = visual_review.update_audio_review(path, "media-1", {
                "human_decision": "confirmed_ai", "human_note": "试听为合成音",
            }, "reviewer")
            saved = visual_review.load_json(path)["audio_reviews"][0]

        self.assertEqual(saved["human_decision"], "confirmed_ai")
        self.assertEqual(saved["reviewed_by"], "reviewer")
        self.assertEqual(summary["audio"]["confirmed_ai"], 1)


class VisualReviewResumeTests(unittest.TestCase):
    def test_partial_review_only_runs_missing_segments_and_preserves_reviews(self):
        with tempfile.TemporaryDirectory() as folder:
            review_path = os.path.join(folder, "review.json")
            existing = {
                "id": "segment-1", "source_row": 0, "segment_order": 0,
                "media_id": "media-1", "review_status": "needs_review",
                "human_decision": "confirmed_ai", "human_types": ["creative_opening"],
                "reviewed_by": "owner", "reviewed_at": "2026-08-13 16:00:00",
            }
            audio_review = {
                "media_id": "media-1", "status": "suspected_ai",
                "human_decision": "confirmed_ai", "reviewed_by": "owner",
            }
            visual_review._write_json_atomic(review_path, {
                "version": 2, "job_id": "resume-job", "structure_job_id": "structure-job",
                "owner": "owner", "status": "partial", "created_at": "2026-08-13 15:00:00",
                "segments": [existing], "audio_reviews": [audio_review],
            })
            segments = [
                {"id": "segment-1", "source_row": 0, "segment_order": 0, "media_id": "media-1"},
                {"id": "segment-2", "source_row": 0, "segment_order": 1, "media_id": "media-1"},
            ]
            _jobs["resume-job"] = {
                "queue": queue.Queue(), "results": [], "status": "running", "stop": False,
                "user": "owner",
            }

            def classify(_job_dir, segment):
                return {
                    **segment, "review_status": "auto_passed", "human_decision": "",
                    "human_types": [],
                }

            try:
                with patch.object(visual_review, "_classify_segment", side_effect=classify) as classify_mock, patch.object(
                    visual_review, "build_audio_reviews"
                ) as audio_mock, patch.object(visual_review, "update_task"):
                    visual_review.run_visual_review("resume-job", {
                        "segments": segments, "job_dir": folder, "review_path": review_path,
                        "structure_job_id": "structure-job", "resume": True,
                    })
            finally:
                _jobs.pop("resume-job", None)

            saved = visual_review.load_json(review_path)

        self.assertEqual(classify_mock.call_count, 1)
        self.assertEqual(classify_mock.call_args.args[1]["id"], "segment-2")
        self.assertEqual(saved["status"], "done")
        self.assertEqual([item["id"] for item in saved["segments"]], ["segment-1", "segment-2"])
        self.assertEqual(saved["segments"][0]["human_decision"], "confirmed_ai")
        self.assertEqual(saved["segments"][0]["human_types"], ["creative_opening"])
        self.assertEqual(saved["audio_reviews"][0]["human_decision"], "confirmed_ai")
        audio_mock.assert_not_called()


class AudioScreeningTests(unittest.TestCase):
    SEGMENTS = [{
        "media_id": "media-1", "title": "测试视频", "media_relpath": "review_media/media-1.mp4",
        "mapping_status": "mapped", "start_ms": 0, "end_ms": 3000,
    }, {
        "media_id": "media-1", "title": "测试视频", "media_relpath": "review_media/media-1.mp4",
        "mapping_status": "mapped", "start_ms": 4000, "end_ms": 7000,
    }, {
        "media_id": "media-1", "title": "测试视频", "media_relpath": "review_media/media-1.mp4",
        "mapping_status": "mapped", "start_ms": 8000, "end_ms": 11000,
    }]

    def test_missing_local_model_is_reported_without_fake_score(self):
        with patch.object(visual_review, "VISUAL_REVIEW_AUDIO_COMMAND", ""):
            reviews = visual_review.build_audio_reviews("/tmp/job", self.SEGMENTS)

        self.assertEqual(reviews[0]["status"], "not_configured")
        self.assertIsNone(reviews[0]["ai_probability"])

    def test_local_detector_uses_three_samples_and_marks_suspected_ai(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(
            visual_review, "VISUAL_REVIEW_AUDIO_COMMAND", "detector"
        ), patch.object(
            visual_review, "_extract_audio_sample"
        ) as extract, patch.object(
            visual_review, "_run_audio_detector", side_effect=[0.18, 0.82, 0.27]
        ):
            reviews = visual_review.build_audio_reviews(folder, self.SEGMENTS)

        self.assertEqual(extract.call_count, 3)
        self.assertEqual(reviews[0]["status"], "suspected_ai")
        self.assertEqual(reviews[0]["ai_probability"], 0.82)

    def test_audio_decisions_are_optional_but_uncertain_visual_remains_pending(self):
        document = {
            "segments": [{
                "review_status": "needs_review",
                "human_decision": "uncertain",
                "human_types": [],
            }],
            "audio_reviews": [{
                "status": "suspected_ai",
                "human_decision": "uncertain",
            }],
        }

        summary = visual_review.summarize_review_document(document)
        self.assertEqual(visual_review.pending_human_review_count(document), 1)
        self.assertEqual(summary["audio"]["needs_review"], 1)


class VisualReviewRouteTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_db_path = db.DB_PATH
        db.DB_PATH = os.path.join(self.temp_dir.name, "test.db")
        db.init_db()
        self.review_path = os.path.join(self.temp_dir.name, "review.json")
        self.structure_path = os.path.join(self.temp_dir.name, "Sheet1-结构化.xlsx")
        structure_workbook = openpyxl.Workbook()
        structure_sheet = structure_workbook.active
        structure_sheet.title = "结构化"
        structure_sheet.append(["标题", "抖音链接", "文案", "顺序拆解", "素材ID"])
        structure_sheet.append([
            "测试视频", "https://example.com/video", "测试文案",
            "钩子：自然画面｜买点：疑似片段", "media-1",
        ])
        structure_workbook.save(self.structure_path)
        self.media_path = os.path.join(self.temp_dir.name, "review_media", "media-1.mp4")
        os.makedirs(os.path.dirname(self.media_path), exist_ok=True)
        with open(self.media_path, "wb") as handle:
            handle.write(b"video-bytes")
        self.contact_path = os.path.join(self.temp_dir.name, "visual_review", "contact_sheets", "media-1", "auto.jpg")
        os.makedirs(os.path.dirname(self.contact_path), exist_ok=True)
        Image.new("RGB", (120, 80), color=(230, 160, 90)).save(self.contact_path, format="JPEG")
        with open(self.contact_path, "rb") as handle:
            self.contact_bytes = handle.read()
        visual_review._write_json_atomic(self.review_path, {
            "status": "done",
            "segments": [
                {
                    "id": "auto", "media_id": "media-1", "media_relpath": "review_media/media-1.mp4",
                    "review_status": "auto_passed", "human_decision": "",
                    "contact_sheet_relpath": "visual_review/contact_sheets/media-1/auto.jpg",
                    "source_row": 0, "segment_order": 0, "label": "钩子",
                    "text": "自然画面", "start_ms": 0, "end_ms": 1000,
                    "suggested_type_id": "creative_opening", "type_confidence": 0.65,
                },
                {
                    "id": "suspect", "media_id": "media-1", "media_relpath": "review_media/media-1.mp4",
                    "review_status": "needs_review", "human_decision": "", "human_types": [],
                    "source_row": 0, "segment_order": 1, "label": "买点",
                    "contact_sheet_relpath": "", "text": "疑似片段", "start_ms": 1000, "end_ms": 2000,
                    "suggested_type_id": "product_display", "type_confidence": 0.82,
                },
            ],
            "audio_reviews": [{
                "media_id": "media-1", "media_relpath": "review_media/media-1.mp4",
                "status": "suspected_ai", "human_decision": "",
                "samples": [{"start_ms": 0, "end_ms": 1000, "label": "样本 1"}],
                "reason": "本地模型检测到疑似 AI 配音",
            }],
        })
        with db.db_conn() as connection:
            connection.execute(
                "INSERT INTO tasks(id,user,type,title,status,created_at,updated_at,total,done,input_path,out_path,job_dir) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    "review-job", "owner", "visual_review", "AI 画面审核", "done",
                    "2026-08-08 10:00:00", "2026-08-08 10:00:00", 2, 2,
                    self.structure_path, self.review_path, self.temp_dir.name,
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

    def test_progress_stream_closes_cleanly_when_client_disconnects(self):
        self._login()
        progress = queue.Queue()
        progress.put({"type": "result", "current": 1})
        _jobs["review-job"] = {"queue": progress}
        try:
            response = self.client.get("/stream/review-job", buffered=False)
            self.assertIn(b'"type": "result"', next(response.response))
            response.close()
        finally:
            _jobs.pop("review-job", None)

    def test_partial_review_is_resumed_with_same_job_and_saved_progress(self):
        self._login()
        manifest_path = os.path.join(self.temp_dir.name, "visual_review_sources.json")
        with open(manifest_path, "w", encoding="utf-8") as handle:
            json.dump({"records": []}, handle)
        partial_segment = {
            "id": "segment-1", "source_row": 0, "segment_order": 0,
            "media_id": "media-1", "review_status": "auto_passed",
            "human_decision": "", "human_types": [],
        }
        visual_review._write_json_atomic(self.review_path, {
            "version": 2, "job_id": "review-job", "structure_job_id": "structure-job",
            "owner": "owner", "status": "partial", "segments": [partial_segment],
            "audio_reviews": [],
        })
        with db.db_conn() as connection:
            connection.execute(
                "INSERT INTO tasks(id,user,type,title,status,created_at,updated_at,input_path,out_path,job_dir) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    "structure-job", "owner", "structure", "文案结构化", "done",
                    "2026-08-13 15:00:00", "2026-08-13 15:10:00",
                    self.structure_path, self.structure_path, self.temp_dir.name,
                ),
            )
            connection.execute(
                "UPDATE tasks SET status='partial',done=1,total=2,error=NULL WHERE id='review-job'"
            )
        segments = [
            {"id": "segment-1", "source_row": 0, "segment_order": 0, "media_id": "media-1"},
            {"id": "segment-2", "source_row": 0, "segment_order": 1, "media_id": "media-1"},
        ]
        try:
            with patch("routes.visual_review_routes.KIMI_API_KEY", "test-key"), patch(
                "routes.visual_review_routes.source_manifest_path", return_value=manifest_path
            ), patch(
                "routes.visual_review_routes.prepare_review_segments", return_value=(segments, {})
            ), patch("routes.visual_review_routes.threading.Thread") as thread:
                response = self.client.post(
                    "/api/visual-review/start", json={"structure_job_id": "structure-job"}
                )
        finally:
            resumed_job = _jobs.pop("review-job", None)

        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(data["job_id"], "review-job")
        self.assertTrue(data["resumed"])
        self.assertEqual(data["done"], 1)
        self.assertEqual(data["remaining"], 1)
        self.assertEqual([item["id"] for item in resumed_job["results"]], ["segment-1"])
        thread.return_value.start.assert_called_once()
        with db.db_conn() as connection:
            task = dict(connection.execute("SELECT * FROM tasks WHERE id='review-job'").fetchone())
        self.assertEqual(task["status"], "running")
        self.assertEqual(task["done"], 1)
        self.assertEqual(task["total"], 2)
        self.assertIsNone(task["error"])

    def test_interrupted_database_status_overrides_stale_running_document(self):
        self._login()
        document = visual_review.load_json(self.review_path)
        document["status"] = "running"
        visual_review._write_json_atomic(self.review_path, document)
        with db.db_conn() as connection:
            connection.execute(
                "UPDATE tasks SET status='error',error='服务重启，运行中任务已中断' WHERE id='review-job'"
            )

        response = self.client.get("/api/visual-review/review-job")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["status"], "error")
        self.assertEqual(response.get_json()["error"], "服务重启，运行中任务已中断")

    def test_api_returns_auto_passed_and_suspected_segments_for_visual_matching(self):
        self._login()
        response = self.client.get("/api/visual-review/review-job")
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual([item["id"] for item in data["segments"]], ["auto", "suspect"])
        self.assertEqual(data["summary"]["auto_passed"], 1)
        self.assertEqual(data["summary"]["audio"]["needs_review"], 1)
        self.assertEqual(data["audio_type_label"], "AI音频")
        self.assertNotIn("media_relpath", data["segments"][0])
        self.assertNotIn("contact_sheet_relpath", data["segments"][0])
        self.assertTrue(data["segments"][0]["contact_sheet_url"].endswith("/contact/auto"))

    def test_task_list_only_counts_required_visual_review(self):
        self._login()

        response = self.client.get("/tasks")

        self.assertEqual(response.status_code, 200)
        task = next(item for item in response.get_json()["tasks"] if item["id"] == "review-job")
        self.assertEqual(task["review_pending"], 1)
        self.assertFalse(task["review_ready"])

    def test_document_workbench_contains_visual_review_panel(self):
        self._login()
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("AI 画面审核工作台", response.get_data(as_text=True))
        self.assertIn("结构与画面对照", response.get_data(as_text=True))
        self.assertIn('data-vr-filter="auto_passed"', response.get_data(as_text=True))
        self.assertIn('id="visual-review-type-select"', response.get_data(as_text=True))
        self.assertIn('id="visual-review-audio-state"', response.get_data(as_text=True))
        self.assertIn('id="btn-ai-type-manager"', response.get_data(as_text=True))
        response.close()

    def test_other_user_cannot_read_review_or_media(self):
        self._login("other")
        self.assertEqual(self.client.get("/api/visual-review/review-job").status_code, 404)
        self.assertEqual(self.client.get("/api/visual-review/review-job/media/media-1").status_code, 404)
        self.assertEqual(self.client.get("/api/visual-review/review-job/export").status_code, 404)

    def test_owner_can_save_human_label(self):
        self._login()
        response = self.client.post(
            "/api/visual-review/review-job/segments/suspect",
            json={"human_decision": "confirmed_no_ai", "human_types": []},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["summary"]["pending"], 0)

    def test_owner_can_save_admin_managed_ai_type(self):
        self._login()
        response = self.client.post(
            "/api/visual-review/review-job/segments/suspect",
            json={
                "human_decision": "confirmed_ai",
                "human_types": ["creative_opening"],
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["segment"]["human_types"], ["creative_opening"])

    def test_only_admin_can_manage_ai_type_labels(self):
        self._login()
        response = self.client.post(
            "/api/visual-review/labels",
            json={"name": "新品类", "description": "测试标签"},
        )
        self.assertEqual(response.status_code, 403)

        self._login("admin")
        created = self.client.post(
            "/api/visual-review/labels",
            json={"name": "新品类", "description": "测试标签"},
        )
        self.assertEqual(created.status_code, 200)
        new_label = next(item for item in created.get_json()["labels"] if item["name"] == "新品类")
        updated = self.client.patch(
            f"/api/visual-review/labels/{new_label['id']}",
            json={"name": "新品类已改", "enabled": False},
        )
        self.assertEqual(updated.status_code, 200)
        changed = next(item for item in updated.get_json()["labels"] if item["id"] == new_label["id"])
        self.assertEqual(changed["name"], "新品类已改")
        self.assertFalse(changed["enabled"])

    def test_owner_can_confirm_ai_audio(self):
        self._login()
        response = self.client.post(
            "/api/visual-review/review-job/audio/media-1",
            json={"human_decision": "confirmed_ai", "human_note": "试听为合成音"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["audio_review"]["human_decision"], "confirmed_ai")
        self.assertEqual(response.get_json()["summary"]["audio"]["confirmed_ai"], 1)

    def test_owner_can_export_structure_with_visual_review_details(self):
        self._login()
        saved = self.client.post(
            "/api/visual-review/review-job/segments/suspect",
            json={
                "human_decision": "confirmed_ai",
                "human_types": ["creative_opening"],
            },
        )
        self.assertEqual(saved.status_code, 200)
        audio_saved = self.client.post(
            "/api/visual-review/review-job/audio/media-1",
            json={"human_decision": "confirmed_ai"},
        )
        self.assertEqual(audio_saved.status_code, 200)

        tasks_response = self.client.get("/tasks")
        task = next(item for item in tasks_response.get_json()["tasks"] if item["id"] == "review-job")
        self.assertEqual(task["review_pending"], 0)
        self.assertTrue(task["review_ready"])

        response = self.client.get("/api/visual-review/review-job/export")
        self.assertEqual(response.status_code, 200)
        self.assertIn("Sheet1-%E7%BB%93%E6%9E%84%E5%8C%96-%E7%94%BB%E9%9D%A2%E5%AE%A1%E6%A0%B8.xlsx", response.headers["Content-Disposition"])
        workbook = openpyxl.load_workbook(BytesIO(response.data))
        self.assertIn("文案", workbook.sheetnames)
        self.assertIn("AI类型统计", workbook.sheetnames)
        self.assertNotIn("结构画面审核", workbook.sheetnames)
        main = workbook["文案"]
        self.assertEqual(
            [cell.value for cell in main[1]],
            [
                "品牌", "产品", "视频标题", "抖音链接", "完整文案", "结构", "对应文案",
                "语音时间段", "六帧画面", "片段是否 AI", "AI类型", "审核状态",
                "AI音频判断", "AI类型（整条素材汇总）",
            ],
        )
        self.assertEqual(main["K3"].value, "创意开屏")
        self.assertEqual(main["M2"].value, "确认 AI 音频")
        self.assertIn("创意开屏", main["N2"].value)
        self.assertIn("AI音频", main["N2"].value)
        self.assertEqual(len(main._images), 1)
        self.assertTrue(main.data_validations.dataValidation)
        self.assertEqual(workbook["_AI类型字典"].sheet_state, "veryHidden")
        workbook.close()
        response.close()

    def test_audio_review_does_not_block_export_or_add_type_without_human_confirmation(self):
        self._login()
        saved = self.client.post(
            "/api/visual-review/review-job/segments/suspect",
            json={
                "human_decision": "confirmed_ai",
                "human_types": ["creative_opening"],
            },
        )
        self.assertEqual(saved.status_code, 200)

        tasks_response = self.client.get("/tasks")
        task = next(item for item in tasks_response.get_json()["tasks"] if item["id"] == "review-job")
        self.assertEqual(task["review_pending"], 0)
        self.assertTrue(task["review_ready"])

        response = self.client.get("/api/visual-review/review-job/export")
        self.assertEqual(response.status_code, 200)
        workbook = openpyxl.load_workbook(BytesIO(response.data))
        self.assertNotIn("AI音频", workbook["文案"]["N2"].value or "")
        workbook.close()
        response.close()

    def test_export_is_blocked_while_human_review_is_pending(self):
        self._login()

        response = self.client.get("/api/visual-review/review-job/export")

        self.assertEqual(response.status_code, 409)
        self.assertIn("还有 1 项待人工校对", response.get_json()["error"])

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
        self.assertEqual(response.data, self.contact_bytes)
        response.close()


if __name__ == "__main__":
    unittest.main()
