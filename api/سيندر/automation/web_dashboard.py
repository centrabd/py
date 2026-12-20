"""Flask web dashboard and REST API for WhatsApp Automation Sender."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from flask import Flask, Response, jsonify, render_template, request, send_file

from config import APP_NAME, APP_VERSION, QR_PATH, TEMPLATES_DIR
from database import Database
from sheets_client import GoogleSheetClient
from worker import AutomationWorker

logger = logging.getLogger("WhatsAppAutomation")


def create_app(
    db: Database,
    sheets: GoogleSheetClient,
    worker: AutomationWorker | None = None,
) -> Flask:
    app = Flask(__name__, template_folder=str(TEMPLATES_DIR))
    app.config["JSON_AS_ASCII"] = False

    def _default_worker_status() -> dict[str, Any]:
        cfg = db.get_settings()
        today_sent = db.get_today_sent_count()
        return {
            "state": "NO_WORKER",
            "paused": False,
            "headless": bool(cfg["headless"]),
            "browser_connected": False,
            "qr_available": QR_PATH.exists(),
            "qr_updated_at": None,
            "current_task": None,
            "next_action_at": None,
            "next_action_label": "وضع واجهة فقط (بدون محرك إرسال)",
            "session_sent": 0,
            "session_target": int(cfg["session_size_min"]),
            "today_sent": today_sent,
            "daily_cap": int(cfg["daily_cap"]),
            "sheet_counts": {
                "delay": {"pending": 0, "sent": 0, "failed": 0, "empty": 0},
                "collection": {"pending": 0, "sent": 0, "failed": 0, "empty": 0},
            },
            "pending_retries": 0,
            "last_poll_at": None,
            "last_error": None,
        }

    @app.get("/")
    def index():
        return render_template(
            "dashboard.html",
            app_name=APP_NAME,
            app_version=APP_VERSION,
        )

    @app.get("/api/status")
    def api_status():
        worker_status = worker.get_status() if worker is not None else _default_worker_status()
        today_stats = db.get_today_stats()
        settings = db.get_settings()
        return jsonify(
            {
                "success": True,
                "server_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "worker": worker_status,
                "today_stats": today_stats,
                "settings": settings,
            }
        )

    @app.get("/api/history")
    def api_history():
        limit = request.args.get("limit", default=50, type=int)
        status_filter = request.args.get("status", default="all", type=str)
        if status_filter == "all":
            status_filter = None
        items = db.get_recent_messages(limit=limit, status_filter=status_filter)
        return jsonify({"success": True, "items": items})

    @app.get("/api/failed")
    def api_failed():
        limit = request.args.get("limit", default=100, type=int)
        items = db.get_failed_messages(limit=limit)
        return jsonify({"success": True, "items": items})

    @app.get("/api/events")
    def api_events():
        limit = request.args.get("limit", default=80, type=int)
        items = db.get_recent_events(limit=limit)
        return jsonify({"success": True, "items": items})

    @app.get("/api/qr.png")
    def api_qr():
        if not QR_PATH.exists():
            return jsonify({"success": False, "error": "QR not available"}), 404
        resp: Response = send_file(str(QR_PATH), mimetype="image/png")
        resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        return resp

    @app.post("/api/control/<action>")
    def api_control(action: str):
        if action == "sync_form":
            ok, msg = sheets.sync_form()
            if ok:
                db.add_event("INFO", f"مزامنة نموذج التحصيل: {msg}")
                return jsonify({"success": True, "message": "تمت مزامنة نموذج التحصيل بنجاح"})
            return jsonify({"success": False, "error": msg}), 502

        if action == "ping_sheet":
            ok, msg = sheets.ping()
            return jsonify({"success": ok, "message": msg}), (200 if ok else 502)

        if worker is None:
            return jsonify({"success": False, "error": "المحرك غير نشط في وضع --no-worker"}), 400

        if action in ("pause", "resume", "poll_now", "restart_browser"):
            worker.enqueue_command(action)
            return jsonify({"success": True, "action": action})
        if action == "open_visible":
            db.update_settings({"headless": False})
            worker.enqueue_command("set_headless", False)
            return jsonify({"success": True, "action": action})
        if action == "switch_headless":
            db.update_settings({"headless": True})
            worker.enqueue_command("set_headless", True)
            return jsonify({"success": True, "action": action})

        return jsonify({"success": False, "error": f"أمر غير معروف: {action}"}), 400

    @app.get("/api/settings")
    def api_get_settings():
        return jsonify({"success": True, "settings": db.get_settings()})

    @app.post("/api/settings")
    def api_save_settings():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"success": False, "error": "بيانات JSON غير صالحة"}), 400

        old_cfg = db.get_settings()
        try:
            new_cfg = db.update_settings(payload)
        except ValueError as exc:
            return jsonify({"success": False, "error": str(exc)}), 400

        sheets.set_url(str(new_cfg["web_app_url"]))
        db.add_event("INFO", "تم تحديث إعدادات المنظومة.")

        if worker is not None and bool(old_cfg["headless"]) != bool(new_cfg["headless"]):
            worker.enqueue_command("set_headless", bool(new_cfg["headless"]))

        return jsonify({"success": True, "settings": new_cfg})

    @app.post("/api/retry/<int:msg_id>")
    def api_retry_single(msg_id: int):
        rec = db.get_message_by_id(msg_id)
        if not rec:
            return jsonify({"success": False, "error": "السجل غير موجود"}), 404
        if worker is None:
            return jsonify({"success": False, "error": "المحرك غير نشط"}), 400
        worker.enqueue_command("retry_message", msg_id)
        return jsonify({"success": True, "message": f"تمت جدولة الصف {rec['row_id']} لإعادة الإرسال"})

    @app.post("/api/retry-all")
    def api_retry_all():
        if worker is None:
            return jsonify({"success": False, "error": "المحرك غير نشط"}), 400
        worker.enqueue_command("retry_all_failed")
        return jsonify({"success": True, "message": "تمت جدولة جميع الرسائل الفاشلة لإعادة الإرسال"})

    return app
