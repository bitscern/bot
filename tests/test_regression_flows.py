import json
import tempfile
import types
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import config
import backend_worker
import review_queue
from article_state import STATUS_DRAFTED_MANUAL, STATUS_PENDING_REVIEW, STATUS_PUBLISHED_MANUAL, STATUS_PUBLISHING_MANUAL


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


def _read_json(path: Path) -> dict:
    with open(path, "r", encoding="utf-8-sig") as f:
        return json.load(f)


class RegressionFlowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base_dir = Path(self.tmp.name)
        self.status_file = self.base_dir / "status.json"
        self.database_file = self.base_dir / "database.json"
        self.cognitive_state_file = self.base_dir / "cognitive_state.json"
        self.cognitive_articles_dir = self.base_dir / "cognitive_articles"

        self.patches = [
            mock.patch.object(config, "BASE_DIR", self.base_dir),
            mock.patch.object(config, "STATUS_FILE", self.status_file),
            mock.patch.object(config, "DATABASE_FILE", self.database_file),
            mock.patch.object(config, "COGNITIVE_STATE_FILE", self.cognitive_state_file),
            mock.patch.object(config, "COGNITIVE_ARTICLES_DIR", self.cognitive_articles_dir),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self) -> None:
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def test_manual_publish_transitions_and_idempotent_second_call(self) -> None:
        rid = "ab12cd34"
        _write_json(
            self.database_file,
            {
                "last_fetch_time": "1970-01-01T00:00:00+00:00",
                "history": [
                    {
                        "review_id": rid,
                        "status": STATUS_PENDING_REVIEW,
                        "title": "T",
                        "summary": "S",
                        "final_url": "https://example.com/a",
                        "source_name": "CoinDesk",
                        "score": 70,
                        "processed_at": "2026-02-17T00:00:00+00:00",
                    }
                ],
            },
        )

        class DummyAI:
            def rewrite_article(self, *_args, **_kwargs):
                return "<h1>??</h1><p>??</p>"

            def rewrite_cognition_article(self, *_args, **_kwargs):
                return "<h1>??</h1><p>??</p>"

            def extract_title_from_html(self, *_args, **_kwargs):
                return "????"

            def _is_mostly_chinese(self, *_args, **_kwargs):
                return True

            def generate_chinese_title(self, *_args, **_kwargs):
                return "????"

            def extract_cover_subject(self, *_args, **_kwargs):
                return "subject"

            def generate_cover_image(self, *_args, **_kwargs):
                return {}

        class DummyPub:
            def remove_images_from_html(self, html):
                return html

            def upload_draft(self, *_args, **_kwargs):
                return "mid123"

            def publish_draft(self, *_args, **_kwargs):
                return "pid123"

        fake_backend = types.ModuleType("backend_worker")
        fake_backend.send_dingtalk_alert = lambda **_kwargs: None

        with (
            mock.patch.object(review_queue, "AIProcessor", DummyAI),
            mock.patch.object(review_queue, "WeChatPublisher", DummyPub),
            mock.patch.object(review_queue.trafilatura, "fetch_url", return_value="html"),
            mock.patch.object(review_queue.trafilatura, "extract", return_value="content"),
            mock.patch.dict("sys.modules", {"backend_worker": fake_backend}),
            mock.patch.object(config, "WECHAT_AUTO_PUBLISH", True),
        ):
            ok, msg = review_queue.publish_pending(rid)
            self.assertTrue(ok, msg)

            db = _read_json(self.database_file)
            item = db["history"][0]
            self.assertEqual(item["status"], STATUS_PUBLISHED_MANUAL)
            self.assertEqual(item["publish_id"], "pid123")
            history = item.get("status_history", [])
            self.assertGreaterEqual(len(history), 2)
            self.assertEqual(history[-2]["to"], STATUS_PUBLISHING_MANUAL)
            self.assertEqual(history[-1]["to"], STATUS_PUBLISHED_MANUAL)

            ok2, msg2 = review_queue.publish_pending(rid)
            self.assertTrue(ok2, msg2)
            self.assertIn("Already processed", msg2)

    def test_auto_publish_failure_falls_back_to_pending_review(self) -> None:
        _write_json(self.status_file, {"is_running": True, "updated_at": "2026-02-17T00:00:00+00:00"})
        _write_json(self.database_file, {"last_fetch_time": "1970-01-01T00:00:00+00:00", "history": []})

        news_item = {
            "title": "News",
            "summary": "Summary",
            "link": "https://example.com/n1",
            "source_name": "CoinDesk",
            "published_at_dt": datetime(2026, 2, 17, 1, 0, tzinfo=timezone.utc),
            "published_at": "2026-02-17T01:00:00+00:00",
        }

        class DummyAI:
            def score_article(self, *_args, **_kwargs):
                return 95

            def rewrite_article(self, *_args, **_kwargs):
                raise RuntimeError("rewrite failed")

            def generate_chinese_title(self, *_args, **_kwargs):
                return "????"

            def extract_cover_subject(self, *_args, **_kwargs):
                return "subject"

            def generate_cover_image(self, *_args, **_kwargs):
                return {}

            def generate_chinese_summary(self, *_args, **_kwargs):
                return "????"

        class DummyPub:
            pass

        with (
            mock.patch.object(backend_worker, "build_http_session", return_value=object()),
            mock.patch.object(backend_worker, "fetch_news_items", return_value=[news_item]),
            mock.patch.object(backend_worker, "source_in_whitelist", return_value=True),
            mock.patch.object(backend_worker, "resolve_final_url", return_value="https://example.com/n1"),
            mock.patch.object(backend_worker, "extract_content", return_value="body"),
            mock.patch.object(backend_worker, "AIProcessor", DummyAI),
            mock.patch.object(backend_worker, "WeChatPublisher", DummyPub),
            mock.patch.object(backend_worker, "send_dingtalk_alert") as alert_mock,
        ):
            backend_worker.fetch_and_process()

        db = _read_json(self.database_file)
        self.assertEqual(len(db.get("history", [])), 1)
        item = db["history"][0]
        self.assertEqual(item["status"], STATUS_PENDING_REVIEW)
        self.assertTrue(item.get("status_history"))
        self.assertEqual(item["status_history"][-1]["to"], STATUS_PENDING_REVIEW)
        self.assertEqual(alert_mock.call_count, 1)
        self.assertEqual(alert_mock.call_args.kwargs.get("alert_type"), "auto_failed_needs_review")

    def test_publish_lock_blocks_reentry(self) -> None:
        rid = "lock1234"
        _write_json(
            self.database_file,
            {
                "last_fetch_time": "1970-01-01T00:00:00+00:00",
                "history": [
                    {
                        "review_id": rid,
                        "status": STATUS_PENDING_REVIEW,
                        "title": "T",
                        "summary": "S",
                        "final_url": "https://example.com/a",
                    }
                ],
            },
        )
        lock_path = self.base_dir / ".run" / "publish_locks" / f"{rid}.lock"
        _write_json(lock_path, {"locked": True})
        ok, msg = review_queue.publish_pending(rid)
        self.assertFalse(ok)
        self.assertTrue(isinstance(msg, str) and len(msg) > 0)

    def test_reject_can_cancel_publishing_status(self) -> None:
        rid = "cancel123"
        _write_json(
            self.database_file,
            {
                "last_fetch_time": "1970-01-01T00:00:00+00:00",
                "history": [
                    {
                        "review_id": rid,
                        "status": STATUS_PUBLISHING_MANUAL,
                        "title": "T",
                        "summary": "S",
                    }
                ],
            },
        )
        ok, msg = review_queue.reject_pending(rid)
        self.assertTrue(ok, msg)
        db = _read_json(self.database_file)
        item = db["history"][0]
        self.assertEqual(item["status"], "rejected")

    def test_no_new_articles_updates_attempt_time_only(self) -> None:
        _write_json(self.status_file, {"is_running": True, "updated_at": "2026-02-17T00:00:00+00:00"})
        _write_json(
            self.database_file,
            {
                "last_fetch_time": "2026-02-17T03:10:12+00:00",
                "last_fetch_attempt_time": "2000-01-01T00:00:00+00:00",
                "history": [],
            },
        )

        class DummyAI:
            pass

        class DummyPub:
            pass

        with (
            mock.patch.object(backend_worker, "build_http_session", return_value=object()),
            mock.patch.object(backend_worker, "fetch_news_items", return_value=[]),
            mock.patch.object(backend_worker, "AIProcessor", DummyAI),
            mock.patch.object(backend_worker, "WeChatPublisher", DummyPub),
        ):
            backend_worker.fetch_and_process()

        db = _read_json(self.database_file)
        self.assertEqual(db["last_fetch_time"], "2026-02-17T03:10:12+00:00")
        self.assertNotEqual(db["last_fetch_attempt_time"], "2000-01-01T00:00:00+00:00")

    def test_cognitive_schedule_queues_once_in_window(self) -> None:
        self.cognitive_articles_dir.mkdir(parents=True, exist_ok=True)
        article_path = self.cognitive_articles_dir / "2026-02-17-note.md"
        article_path.write_text("# evening cognition\\nbody text", encoding="utf-8")
        _write_json(self.database_file, {"last_fetch_time": "1970-01-01T00:00:00+00:00", "history": []})

        with (
            mock.patch.object(config, "COGNITIVE_PUBLISH_ENABLED", True),
            mock.patch.object(config, "COGNITIVE_PUBLISH_HOUR_LOCAL", 20),
            mock.patch.object(config, "COGNITIVE_PUBLISH_MINUTE_LOCAL", 0),
            mock.patch.object(config, "COGNITIVE_TRIGGER_WINDOW_MINUTES", 15),
            mock.patch.object(config, "COGNITION_FEEDS", []),
            mock.patch.object(backend_worker, "send_dingtalk_alert") as alert_mock,
        ):
            local_tz = datetime.now().astimezone().tzinfo
            dt = datetime(2026, 2, 17, 20, 5, tzinfo=local_tz)
            backend_worker.process_cognitive_schedule(is_running=True, now_local=dt)
            backend_worker.process_cognitive_schedule(is_running=True, now_local=dt)

        self.assertEqual(alert_mock.call_count, 1)
        state = _read_json(self.cognitive_state_file)
        self.assertEqual(state.get("last_attempt_date"), dt.date().isoformat())
        self.assertIn("cognitive_articles/2026-02-17-note.md", state.get("published_files", []))

        db = _read_json(self.database_file)
        self.assertEqual(len(db.get("history", [])), 1)
        item = db["history"][0]
        self.assertEqual(item.get("status"), STATUS_PENDING_REVIEW)
        self.assertEqual(item.get("content_route"), "cognition")

    def test_manual_publish_cognition_draft_only(self) -> None:
        rid = "cg123abc"
        _write_json(
            self.database_file,
            {
                "last_fetch_time": "1970-01-01T00:00:00+00:00",
                "history": [
                    {
                        "review_id": rid,
                        "status": STATUS_PENDING_REVIEW,
                        "title": "????",
                        "summary": "????",
                        "source_name": "????",
                        "content_route": "cognition",
                        "raw_content": "????????",
                        "processed_at": "2026-02-17T00:00:00+00:00",
                    }
                ],
            },
        )

        class DummyAI:
            def rewrite_cognition_article(self, *_args, **_kwargs):
                return "<h1>????</h1><p>????</p>"

            def rewrite_article(self, *_args, **_kwargs):
                raise AssertionError("cognition route should not call rewrite_article")

            def extract_title_from_html(self, *_args, **_kwargs):
                return "????"

            def _is_mostly_chinese(self, *_args, **_kwargs):
                return True

            def generate_chinese_title(self, *_args, **_kwargs):
                return "????"

            def extract_cover_subject(self, *_args, **_kwargs):
                return "subject"

            def generate_cover_image(self, *_args, **_kwargs):
                return {}

        class DummyPub:
            def remove_images_from_html(self, html):
                return html

            def upload_draft(self, *_args, **_kwargs):
                return "mid-cognition-1"

            def publish_draft(self, *_args, **_kwargs):
                raise AssertionError("cognition route should be draft-only")

        fake_backend = types.ModuleType("backend_worker")
        fake_backend.send_dingtalk_alert = lambda **_kwargs: None

        with (
            mock.patch.object(review_queue, "AIProcessor", DummyAI),
            mock.patch.object(review_queue, "WeChatPublisher", DummyPub),
            mock.patch.dict("sys.modules", {"backend_worker": fake_backend}),
            mock.patch.object(config, "WECHAT_AUTO_PUBLISH", True),
        ):
            ok, msg = review_queue.publish_pending(rid)
            self.assertTrue(ok, msg)
            self.assertIn("??", msg)

        db = _read_json(self.database_file)
        item = db["history"][0]
        self.assertEqual(item["status"], STATUS_DRAFTED_MANUAL)
        self.assertEqual(item["draft_media_id"], "mid-cognition-1")
        self.assertEqual(item["publish_id"], "")

    def test_manual_publish_title_collision_is_renamed(self) -> None:
        rid_old = "old00001"
        rid_new = "new00001"
        duplicate_title = "duplicate_title_same"
        _write_json(
            self.database_file,
            {
                "last_fetch_time": "1970-01-01T00:00:00+00:00",
                "history": [
                    {
                        "review_id": rid_new,
                        "status": STATUS_PENDING_REVIEW,
                        "title": "New Source",
                        "summary": "New Summary",
                        "raw_content": "new content body",
                        "final_url": "https://example.com/new",
                        "source_name": "CoinDesk",
                        "score": 88,
                        "processed_at": "2026-02-18T00:00:00+00:00",
                    },
                    {
                        "review_id": rid_old,
                        "status": STATUS_DRAFTED_MANUAL,
                        "title": "Old Source",
                        "summary": "Old Summary",
                        "wechat_title": duplicate_title,
                        "final_url": "https://example.com/old",
                        "source_name": "CoinDesk",
                        "score": 90,
                        "processed_at": "2026-02-17T00:00:00+00:00",
                    },
                ],
            },
        )

        class DummyAI:
            def rewrite_article(self, *_args, **_kwargs):
                return "<h1>dup</h1><p>body</p>"

            def rewrite_cognition_article(self, *_args, **_kwargs):
                return "<h1>dup</h1><p>body</p>"

            def extract_title_from_html(self, *_args, **_kwargs):
                return duplicate_title

            def _is_mostly_chinese(self, *_args, **_kwargs):
                return True

            def generate_chinese_title(self, *_args, **_kwargs):
                return duplicate_title

            def extract_cover_subject(self, *_args, **_kwargs):
                return "subject"

            def generate_cover_image(self, *_args, **_kwargs):
                return {}

        captured = {"title": ""}

        class DummyPub:
            def remove_images_from_html(self, html):
                return html

            def upload_draft(self, title, *_args, **_kwargs):
                captured["title"] = title
                return "mid-new-1"

            def publish_draft(self, *_args, **_kwargs):
                return "pid-new-1"

        fake_backend = types.ModuleType("backend_worker")
        fake_backend.send_dingtalk_alert = lambda **_kwargs: None

        with (
            mock.patch.object(review_queue, "AIProcessor", DummyAI),
            mock.patch.object(review_queue, "WeChatPublisher", DummyPub),
            mock.patch.dict("sys.modules", {"backend_worker": fake_backend}),
            mock.patch.object(config, "WECHAT_AUTO_PUBLISH", True),
            mock.patch.object(config, "WECHAT_TITLE_MAX_CHARS", 20),
        ):
            ok, msg = review_queue.publish_pending(rid_new)
            self.assertTrue(ok, msg)

        self.assertNotEqual(captured["title"], duplicate_title)

        db = _read_json(self.database_file)
        item = [x for x in db["history"] if x["review_id"] == rid_new][0]
        self.assertEqual(item["status"], STATUS_PUBLISHED_MANUAL)
        self.assertTrue(item.get("wechat_title"))
        self.assertNotEqual(item.get("wechat_title"), duplicate_title)

    def test_cognitive_schedule_skips_outside_window(self) -> None:
        with (
            mock.patch.object(config, "COGNITIVE_PUBLISH_ENABLED", True),
            mock.patch.object(config, "COGNITIVE_PUBLISH_HOUR_LOCAL", 20),
            mock.patch.object(config, "COGNITIVE_PUBLISH_MINUTE_LOCAL", 0),
            mock.patch.object(config, "COGNITIVE_TRIGGER_WINDOW_MINUTES", 15),
            mock.patch.object(config, "COGNITION_FEEDS", []),
        ):
            local_tz = datetime.now().astimezone().tzinfo
            dt = datetime(2026, 2, 17, 21, 0, tzinfo=local_tz)
            backend_worker.process_cognitive_schedule(is_running=True, now_local=dt)

        self.assertFalse(self.cognitive_state_file.exists())


if __name__ == "__main__":
    unittest.main()
