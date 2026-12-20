"""Comprehensive unit tests for url_parser, database, sheets_client, and web_dashboard."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock

AUTOMATION_DIR = Path(__file__).resolve().parent.parent
if str(AUTOMATION_DIR) not in sys.path:
    sys.path.insert(0, str(AUTOMATION_DIR))

from database import Database
from sheets_client import GoogleSheetClient
from url_parser import is_within_working_hours, parse_whatsapp_url
from web_dashboard import create_app


class TestUrlParser(unittest.TestCase):
    def test_valid_api_whatsapp_with_arabic_text(self):
        url = "https://api.whatsapp.com/send?phone=201012345678&text=%D9%85%D8%B1%D8%AD%D8%A8%D8%A7+%D8%A8%D9%83"
        parsed = parse_whatsapp_url(url)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed.phone, "201012345678")
        self.assertEqual(parsed.text, "مرحبا بك")
        self.assertTrue(
            parsed.web_url.startswith(
                "https://web.whatsapp.com/send?phone=201012345678&text="
            )
        )
        self.assertIn("app_absent=0", parsed.web_url)

    def test_valid_wa_me_and_plus_prefix(self):
        parsed = parse_whatsapp_url("https://wa.me/+201098765432?text=Hello")
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed.phone, "201098765432")
        self.assertEqual(parsed.text, "Hello")

    def test_invalid_links_rejected(self):
        for bad in (
            "",
            "http://api.whatsapp.com/send?phone=201012345678",
            "https://api.whatsapp.com/send?phone=12345",
            "https://evil.example.com/send?phone=201012345678",
            "https://api.whatsapp.com/send?phone=abc123456789",
        ):
            self.assertIsNone(parse_whatsapp_url(bad), f"Expected None for {bad}")

    def test_working_hours_same_day_and_overnight(self):
        self.assertTrue(
            is_within_working_hours(datetime(2026, 12, 13, 14, 0), "09:00", "22:00")
        )
        self.assertFalse(
            is_within_working_hours(datetime(2026, 12, 13, 23, 0), "09:00", "22:00")
        )
        # Overnight window: 20:00 -> 04:00
        self.assertTrue(
            is_within_working_hours(datetime(2026, 12, 13, 23, 30), "20:00", "04:00")
        )
        self.assertTrue(
            is_within_working_hours(datetime(2026, 12, 14, 2, 15), "20:00", "04:00")
        )
        self.assertFalse(
            is_within_working_hours(datetime(2026, 12, 14, 12, 0), "20:00", "04:00")
        )


class TestDatabase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "test.db")

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_settings_update_and_validation(self):
        cfg = self.db.get_settings()
        self.assertEqual(cfg["daily_cap"], 80)

        updated = self.db.update_settings({"daily_cap": 120, "headless": False})
        self.assertEqual(updated["daily_cap"], 120)
        self.assertFalse(updated["headless"])

        with self.assertRaises(ValueError):
            self.db.update_settings({"delay_min_sec": 60, "delay_max_sec": 20})

    def test_message_upsert_and_today_isolation(self):
        self.db.record_message_result(
            "2026-12-13",
            "delay",
            5,
            "S-100",
            "201012345678",
            "https://api.whatsapp.com/send?phone=201012345678",
            "failed",
            error_type="TIMEOUT",
            notes="Timeout",
            attempts=1,
            sheet_synced=True,
        )
        self.assertFalse(self.db.is_sent_today("2026-12-13", "delay", 5))
        failed = self.db.get_failed_messages("2026-12-13")
        self.assertEqual(len(failed), 1)

        # Upgrade same row to sent
        self.db.record_message_result(
            "2026-12-13",
            "delay",
            5,
            "S-100",
            "201012345678",
            "https://api.whatsapp.com/send?phone=201012345678",
            "sent",
            notes="OK",
            attempts=2,
            sheet_synced=True,
        )
        self.assertTrue(self.db.is_sent_today("2026-12-13", "delay", 5))
        self.assertFalse(self.db.is_sent_today("2026-12-14", "delay", 5))
        self.assertEqual(self.db.get_today_sent_count("2026-12-13"), 1)
        self.assertEqual(len(self.db.get_failed_messages("2026-12-13")), 0)

    def test_events_pruned_at_1000(self):
        for i in range(1050):
            self.db.add_event("INFO", f"msg {i}")
        events = self.db.get_recent_events(limit=500)
        self.assertEqual(len(events), 500)
        self.assertEqual(events[0]["message"], "msg 1049")


class TestSheetsClient(unittest.TestCase):
    def test_fetch_and_update_retry_on_busy(self):
        client = GoogleSheetClient("https://example.com/exec")
        mock_session = MagicMock()
        client._session = mock_session

        fetch_resp = MagicMock(status_code=200)
        fetch_resp.json.return_value = {
            "success": True,
            "batch": [{"row_id": 2, "serial": "10", "url": "https://wa.me/201012345678", "type": "delay"}],
            "has_more": False,
            "next_suggested": 2,
            "total_pending": 1,
        }
        mock_session.get.return_value = fetch_resp

        batch, has_more, next_s, total_p = client.fetch_batch("delay", limit=5)
        self.assertEqual(len(batch), 1)
        self.assertFalse(has_more)
        self.assertEqual(next_s, 2)
        self.assertEqual(total_p, 1)

        busy_resp = MagicMock(status_code=200)
        busy_resp.json.return_value = {"success": False, "error": "Server busy, retry later"}
        ok_resp = MagicMock(status_code=200)
        ok_resp.json.return_value = {"success": True, "row_id": 2}
        mock_session.post.side_effect = [busy_resp, ok_resp]

        ok = client.update_status(2, "delay", "Sent", notes="OK", max_attempts=2)
        self.assertTrue(ok)
        self.assertEqual(mock_session.post.call_count, 2)


class TestWebDashboard(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "dash.db")
        self.sheets = GoogleSheetClient("https://example.com/exec")
        self.worker = MagicMock()
        self.worker.get_status.return_value = {
            "state": "IDLE",
            "paused": False,
            "headless": True,
            "browser_connected": True,
            "qr_available": False,
            "qr_updated_at": None,
            "current_task": None,
            "next_action_at": None,
            "next_action_label": "",
            "session_sent": 0,
            "session_target": 12,
            "today_sent": 0,
            "daily_cap": 80,
            "sheet_counts": {
                "delay": {"pending": 3, "sent": 1, "failed": 0, "empty": 0},
                "collection": {"pending": 2, "sent": 0, "failed": 0, "empty": 0},
            },
            "pending_retries": 0,
            "last_poll_at": None,
            "last_error": None,
        }
        self.app = create_app(self.db, self.sheets, self.worker)
        self.client = self.app.test_client()

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_dashboard_endpoints(self):
        r_home = self.client.get("/")
        self.assertEqual(r_home.status_code, 200)
        self.assertIn("منظومة إرسال واتساب المؤتمتة", r_home.get_data(as_text=True))

        r_status = self.client.get("/api/status")
        self.assertEqual(r_status.status_code, 200)
        self.assertTrue(r_status.get_json()["success"])

        r_bad_cfg = self.client.post("/api/settings", json={"daily_cap": 0})
        self.assertEqual(r_bad_cfg.status_code, 400)

        r_good_cfg = self.client.post("/api/settings", json={"daily_cap": 95})
        self.assertEqual(r_good_cfg.status_code, 200)
        self.assertEqual(r_good_cfg.get_json()["settings"]["daily_cap"], 95)

        r_pause = self.client.post("/api/control/pause")
        self.assertEqual(r_pause.status_code, 200)
        self.worker.enqueue_command.assert_any_call("pause")


if __name__ == "__main__":
    unittest.main()
