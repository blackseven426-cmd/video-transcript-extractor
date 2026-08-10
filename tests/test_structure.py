import json
import os
import queue
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import openpyxl

import structure
from services import structuring


class _Response:
    def __init__(self, content, status_code=200, headers=None):
        self._content = content
        self.status_code = status_code
        self.headers = headers or {}

    def json(self):
        return {"choices": [{"message": {"content": self._content}}]}


class StructureTests(unittest.TestCase):
    def _payload(self):
        return json.dumps({
            "钩子": ["别再乱买了"], "痛点": "脸干起皮", "功效": ["补水"],
            "买点": "上脸不黏", "促单": "今天半价",
            "结构序列": ["钩子", "痛点", "功效", "买点", "促单"],
            "顺序拆解": [{"所属字段": "钩子", "原文": "别再乱买了"}],
            "备注": "",
        }, ensure_ascii=False)

    @patch.object(structure.time, "sleep")
    @patch.object(structure, "DEEPSEEK_KEY", "test-key")
    def test_structure_uses_flash_with_adequate_output_budget(self, _sleep):
        with patch.object(structure._req, "post", return_value=_Response(self._payload())) as post:
            result = structure.structure_one("别再乱买了，脸干起皮，这款补水，上脸不黏，今天半价。")
        self.assertEqual(result["结构序列"], "钩子→痛点→功效→买点→促单")
        self.assertEqual(post.call_args.kwargs["json"]["model"], "deepseek-v4-flash")
        self.assertEqual(post.call_args.kwargs["json"]["max_tokens"], 4096)
        self.assertEqual(post.call_args.kwargs["json"]["response_format"], {"type": "json_object"})
        self.assertEqual(post.call_args.kwargs["json"]["thinking"], {"type": "disabled"})

    @patch.object(structure, "_wait_before_retry", return_value=True)
    @patch.object(structure, "DEEPSEEK_KEY", "test-key")
    def test_missing_sequence_is_retried_and_reported(self, _wait):
        incomplete = json.dumps({"钩子": ["别再乱买了"]}, ensure_ascii=False)
        with patch.object(structure._req, "post", return_value=_Response(incomplete)) as post:
            result = structure.structure_one("别再乱买了")
        self.assertIn("缺少有效的“结构序列”", result["_error"])
        self.assertEqual(post.call_count, 3)

    @patch.object(structure, "_wait_before_retry", return_value=True)
    @patch.object(structure, "DEEPSEEK_KEY", "test-key")
    def test_service_busy_is_retried_and_reported(self, _wait):
        with patch.object(structure._req, "post", return_value=_Response("", status_code=503)) as post:
            result = structure.structure_one("别再乱买了")
        self.assertEqual(post.call_count, 3)
        self.assertEqual(result["_error"], "HTTP 503（DeepSeek 服务繁忙），已重试 2 次，请稍后重试")

    @patch.object(structure, "DEEPSEEK_KEY", "test-key")
    def test_cancelled_item_does_not_call_model(self):
        with patch.object(structure._req, "post") as post:
            result = structure.structure_one("别再乱买了", is_cancelled=lambda: True)
        post.assert_not_called()
        self.assertEqual(result["_error"], "任务已停止")

    @patch.object(structure, "DEEPSEEK_KEY", "test-key")
    def test_overlong_source_is_reported_without_calling_model(self):
        with patch.object(structure._req, "post") as post:
            result = structure.structure_one("文" * (structure._MAX_SOURCE_TEXT_CHARS + 1))
        self.assertIn("文案过长", result["_error"])
        post.assert_not_called()

    def test_prompt_keeps_source_and_reduces_references_first(self):
        text = "原文" * 5000
        examples = [{"text": "案例" * 500, "assistant": {"钩子": ["案例"]}} for _ in range(5)]
        prompt, user_msg, notice = structure._build_structure_request(text, ["高频句" * 50] * 100, examples)
        self.assertTrue(user_msg.startswith(text))
        self.assertLessEqual(len(user_msg), structure._MAX_USER_MESSAGE_CHARS)
        self.assertIn("缩减", notice)
        self.assertIn("历史标准案例", prompt)


class StructuringServiceTests(unittest.TestCase):
    def _write_input(self, folder, count):
        path = os.path.join(folder, "input.xlsx")
        workbook = openpyxl.Workbook()
        sheet = workbook.active
        sheet.append(["抖音链接", "文案"])
        for index in range(count):
            sheet.append([f"https://example.com/{index}", f"测试文案 {index}"])
        workbook.save(path)
        return path

    @staticmethod
    def _job():
        return {
            "queue": queue.Queue(), "results": [], "status": "running", "stop": False,
            "paused": False, "lock": threading.Lock(), "type": "structure",
        }

    @staticmethod
    def _result():
        return {
            "钩子": "测试", "痛点": "", "功效": "", "买点": "", "促单": "",
            "结构序列": "钩子", "顺序拆解": "钩子：测试", "备注": "",
        }

    def test_service_caps_requested_concurrency_at_twenty(self):
        with tempfile.TemporaryDirectory() as folder:
            path = self._write_input(folder, 10)
            job_id, job = "test-concurrency", self._job()
            active = peak = 0
            active_lock = threading.Lock()

            def fake_structure(*_args, **_kwargs):
                nonlocal active, peak
                with active_lock:
                    active += 1
                    peak = max(peak, active)
                time.sleep(0.03)
                with active_lock:
                    active -= 1
                return self._result()

            structuring._jobs[job_id] = job
            try:
                with patch.object(structuring.stru, "structure_one", side_effect=fake_structure), patch.object(structuring, "update_task"):
                    structuring.run_structure(job_id, {"excel_path": path, "limit": 10, "concurrency": 50})
            finally:
                structuring._jobs.pop(job_id, None)

        self.assertEqual(job["status"], "done")
        self.assertLessEqual(peak, 20)
        logs = [item["msg"] for item in list(job["queue"].queue) if item["type"] == "log"]
        self.assertTrue(any("限制为 20" in message for message in logs))

    def test_service_preserves_title_product_brand_and_media_id(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "visual-input.xlsx")
            workbook = openpyxl.Workbook()
            sheet = workbook.active
            sheet.append(["品牌", "产品", "标题", "抖音链接", "文案", "素材ID"])
            sheet.append(["测试品牌", "测试产品", "画面标题", "https://example.com/1", "测试文案", "media-1"])
            workbook.save(path)
            job_id, job = "test-visual-fields", self._job()
            structuring._jobs[job_id] = job
            try:
                with patch.object(structuring.stru, "structure_one", return_value=self._result()), patch.object(structuring, "update_task"):
                    structuring.run_structure(job_id, {"excel_path": path, "limit": 1, "concurrency": 1})
            finally:
                structuring._jobs.pop(job_id, None)

            result = job["results"][0]
            output = openpyxl.load_workbook(job["out_path"], read_only=True)
            headers = [cell.value for cell in next(output.active.iter_rows())]
            output.close()

        self.assertEqual(result["标题"], "画面标题")
        self.assertEqual(result["产品"], "测试产品")
        self.assertEqual(result["品牌"], "测试品牌")
        self.assertEqual(result["素材ID"], "media-1")
        self.assertIn("标题", headers)

    def test_service_stop_returns_without_waiting_for_requests(self):
        with tempfile.TemporaryDirectory() as folder:
            path = self._write_input(folder, 8)
            job_id, job = "test-stop", self._job()
            started = threading.Event()

            def pending_structure(*_args, is_cancelled=None, **_kwargs):
                started.set()
                while not is_cancelled():
                    time.sleep(0.01)
                return self._result()

            structuring._jobs[job_id] = job
            try:
                with patch.object(structuring.stru, "structure_one", side_effect=pending_structure), patch.object(structuring, "update_task"):
                    runner = threading.Thread(
                        target=structuring.run_structure,
                        args=(job_id, {"excel_path": path, "limit": 8, "concurrency": 4}),
                    )
                    runner.start()
                    self.assertTrue(started.wait(1))
                    job["stop"] = True
                    runner.join(1)
            finally:
                structuring._jobs.pop(job_id, None)

        self.assertFalse(runner.is_alive())
        self.assertEqual(job["status"], "partial")
