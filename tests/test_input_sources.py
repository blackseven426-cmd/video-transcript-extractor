import io
import os
import tempfile
import unittest
from unittest.mock import patch

import openpyxl

from app import app
from routes.extract_routes import _copy_local_inputs_to_jobdir
from services.excel_parser import count_douyin, detect_excel_source_type, parse_douyin_excel
from services.video import download_douyin


def _workbook_bytes(headers, rows):
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.append(headers)
    for row in rows:
        sheet.append(row)
    output = io.BytesIO()
    workbook.save(output)
    return output.getvalue()


class ExcelSourceDetectionTests(unittest.TestCase):
    def test_feigua_headers_are_detected_and_mapped_by_name(self):
        payload = _workbook_bytes(
            ["排名", "素材标题", "链接", "视频标签", "推广商品", "推广品牌", "预估曝光"],
            [[1, "测试素材", "https://www.douyin.com/video/1234567890", "护肤", "测试面霜", "测试品牌", 10000]],
        )
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "feigua.xlsx")
            with open(path, "wb") as handle:
                handle.write(payload)
            rows = parse_douyin_excel(path, 10)
            self.assertEqual(detect_excel_source_type(path), "feigua")
            self.assertEqual(count_douyin(path), 1)

        self.assertEqual(rows[0]["title"], "测试素材")
        self.assertEqual(rows[0]["url"], "https://www.douyin.com/video/1234567890")
        self.assertEqual(rows[0]["keyword"], "护肤")
        self.assertEqual(rows[0]["product"], "测试面霜")
        self.assertEqual(rows[0]["brand"], "测试品牌")
        self.assertEqual(rows[0]["metadata"]["预估曝光"], "10000")

    def test_old_douyin_sheet_remains_compatible(self):
        payload = _workbook_bytes(
            ["标题", "抖音链接", "关键词"],
            [["旧表素材", "https://www.douyin.com/video/99887766", "口红"]],
        )
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "old.xlsx")
            with open(path, "wb") as handle:
                handle.write(payload)
            rows = parse_douyin_excel(path, 10)
            self.assertEqual(detect_excel_source_type(path), "douyin")
        self.assertEqual(rows[0]["title"], "旧表素材")
        self.assertEqual(rows[0]["keyword"], "口红")


class InputUploadTests(unittest.TestCase):
    def setUp(self):
        app.config["TESTING"] = True
        self.client = app.test_client()
        with self.client.session_transaction() as session:
            session["user"] = "admin"

    def test_excel_upload_returns_detected_source_type(self):
        payload = _workbook_bytes(
            ["素材标题", "链接", "投放平台", "推广品牌"],
            [["素材", "https://www.douyin.com/video/123456", "巨量千川", "品牌"]],
        )
        with tempfile.TemporaryDirectory() as folder, patch("routes.upload_routes.UPLOAD_DIR", folder):
            response = self.client.post("/upload", data={
                "source_type": "auto",
                "file": (io.BytesIO(payload), "飞瓜.xlsx"),
            }, content_type="multipart/form-data")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["source_type"], "feigua")
        self.assertEqual(response.get_json()["count"], 1)

    def test_local_video_upload_and_job_copy_keep_original_name(self):
        with tempfile.TemporaryDirectory() as folder, patch("routes.upload_routes.UPLOAD_DIR", folder):
            response = self.client.post("/upload_local_videos", data={
                "files": (io.BytesIO(b"fake-video"), "测试视频.mp4"),
            }, content_type="multipart/form-data")
            data = response.get_json()
            self.assertEqual(response.status_code, 200)
            self.assertEqual(data["count"], 1)
            with tempfile.TemporaryDirectory() as job_dir:
                copied = _copy_local_inputs_to_jobdir(job_dir, data["files"])
                self.assertEqual(copied[0]["name"], "测试视频.mp4")
                self.assertTrue(os.path.isfile(copied[0]["path"]))


class DouyinDownloadTests(unittest.TestCase):
    def test_short_share_link_returns_file_created_by_f2(self):
        with tempfile.TemporaryDirectory() as folder:
            created = os.path.join(folder, "123456789.mp4")

            def fake_run(*args, **kwargs):
                with open(created, "wb") as handle:
                    handle.write(b"video")

            with patch("services.video.subprocess.run", side_effect=fake_run):
                result = download_douyin("https://v.douyin.com/abc123/", folder, "config.yaml")

        self.assertEqual(result, created)


if __name__ == "__main__":
    unittest.main()
