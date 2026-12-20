"""Background automation worker orchestrating Sheet polling, safety limits, and Playwright sending."""

from __future__ import annotations

import logging
import queue
import random
import threading
import time
from collections import deque
from datetime import datetime, timedelta
from typing import Any

from config import QR_PATH
from database import Database
from sheets_client import GoogleSheetClient
from url_parser import is_within_working_hours, parse_whatsapp_url
from whatsapp_engine import SendOutcome, WhatsAppEngine

logger = logging.getLogger("WhatsAppAutomation")


class AutomationWorker:
    """Single-owner background loop coordinating DB, Google Sheets, and Playwright."""

    def __init__(
        self,
        db: Database,
        sheets: GoogleSheetClient,
        engine: WhatsAppEngine | None = None,
        forced_headless: bool | None = None,
    ) -> None:
        self.db = db
        self.sheets = sheets
        self.engine = engine or WhatsAppEngine()
        self._forced_headless = forced_headless

        self._cmd_queue: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._manual_retries: deque[dict[str, Any]] = deque()
        self._rate_window: deque[float] = deque()

        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._thread: threading.Thread | None = None

        self._state_lock = threading.RLock()
        self._paused = False
        self._state = "STOPPED"
        self._headless = True
        self._browser_connected = False
        self._current_task: dict[str, Any] | None = None
        self._next_action_at: str | None = None
        self._next_action_label: str = ""
        self._session_sent = 0
        self._session_target = 10
        self._sheet_counts: dict[str, dict[str, Any]] = {
            "delay": {"pending": 0, "sent": 0, "failed": 0, "empty": 0},
            "collection": {"pending": 0, "sent": 0, "failed": 0, "empty": 0},
        }
        self._last_poll_at: str | None = None
        self._last_error: str | None = None
        self._qr_notified = False
        self._desired_headless: bool | None = forced_headless

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._wake_event.clear()
        cfg = self.db.get_settings()
        if self._desired_headless is None:
            self._desired_headless = bool(cfg["headless"])
        self._headless = bool(self._desired_headless)
        self._session_target = random.randint(
            int(cfg["session_size_min"]), int(cfg["session_size_max"])
        )
        self._set_state("STARTING")
        self._thread = threading.Thread(
            target=self._run_loop, name="AutomationWorker", daemon=True
        )
        self._thread.start()

    def stop(self, timeout: float = 10.0) -> None:
        self._stop_event.set()
        self._wake_event.set()
        self._cmd_queue.put(("stop", None))
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout)
        self._set_state("STOPPED")

    def enqueue_command(self, cmd: str, payload: Any = None) -> None:
        self._cmd_queue.put((cmd, payload))
        self._wake_event.set()

    def get_status(self) -> dict[str, Any]:
        cfg = self.db.get_settings()
        today_key = datetime.now().strftime("%Y-%m-%d")
        today_sent = self.db.get_today_sent_count(today_key)
        qr_exists = QR_PATH.exists()
        qr_mtime = None
        if qr_exists:
            try:
                qr_mtime = datetime.fromtimestamp(
                    QR_PATH.stat().st_mtime
                ).strftime("%Y-%m-%d %H:%M:%S")
            except Exception:
                qr_mtime = None

        with self._state_lock:
            return {
                "state": self._state,
                "paused": self._paused,
                "headless": self._headless,
                "browser_connected": self._browser_connected,
                "qr_available": qr_exists,
                "qr_updated_at": qr_mtime,
                "current_task": dict(self._current_task) if self._current_task else None,
                "next_action_at": self._next_action_at,
                "next_action_label": self._next_action_label,
                "session_sent": self._session_sent,
                "session_target": self._session_target,
                "today_sent": today_sent,
                "daily_cap": int(cfg["daily_cap"]),
                "sheet_counts": {
                    k: dict(v) for k, v in self._sheet_counts.items()
                },
                "pending_retries": len(self._manual_retries),
                "last_poll_at": self._last_poll_at,
                "last_error": self._last_error,
            }

    def _set_state(
        self,
        state: str,
        next_label: str = "",
        next_delay_sec: float | None = None,
    ) -> None:
        with self._state_lock:
            self._state = state
            self._next_action_label = next_label
            if next_delay_sec is not None and next_delay_sec > 0:
                dt = datetime.now() + timedelta(seconds=next_delay_sec)
                self._next_action_at = dt.strftime("%Y-%m-%d %H:%M:%S")
            else:
                self._next_action_at = None

    def _log_event(self, level: str, msg: str) -> None:
        log_fn = getattr(logger, level.lower(), logger.info)
        log_fn(msg)
        try:
            self.db.add_event(level.upper(), msg)
        except Exception:
            pass

    def _drain_commands(self) -> bool:
        """Process queued commands. Returns True if immediate poll was requested."""
        poll_requested = False
        while True:
            try:
                cmd, payload = self._cmd_queue.get_nowait()
            except queue.Empty:
                break

            if cmd == "stop":
                self._stop_event.set()
            elif cmd == "pause":
                with self._state_lock:
                    self._paused = True
                self._set_state("PAUSED", "متوقف مؤقتاً بأمر المستخدم")
                self._log_event("INFO", "تم إيقاف الأتمتة مؤقتاً.")
            elif cmd == "resume":
                with self._state_lock:
                    self._paused = False
                self._log_event("INFO", "تم استئناف الأتمتة.")
                poll_requested = True
            elif cmd == "poll_now":
                self._log_event("INFO", "تم طلب فحص فوري لجدول البيانات.")
                poll_requested = True
            elif cmd == "restart_browser":
                self._log_event("INFO", "إعادة تشغيل متصفح واتساب ويب...")
                self._restart_browser(self._headless)
            elif cmd == "set_headless":
                target_headless = bool(payload)
                self._desired_headless = target_headless
                self._log_event(
                    "INFO",
                    "تبديل وضع المتصفح إلى: "
                    + ("خفي (Background)" if target_headless else "مرئي (Visible)"),
                )
                self._restart_browser(target_headless)
            elif cmd == "retry_message":
                self._queue_retry_by_id(int(payload))
                poll_requested = True
            elif cmd == "retry_all_failed":
                self._queue_all_failed()
                poll_requested = True

        return poll_requested

    def _queue_retry_by_id(self, msg_id: int) -> None:
        rec = self.db.get_message_by_id(msg_id)
        if not rec:
            return
        task = {
            "row_id": rec["row_id"],
            "serial": rec["serial"] or str(rec["row_id"]),
            "url": rec["url"],
            "type": rec["msg_type"],
            "is_retry": True,
        }
        self._manual_retries.append(task)
        self._log_event(
            "INFO",
            f"تمت إضافة الصف {rec['row_id']} ({rec['msg_type']}) لقائمة إعادة المحاولة.",
        )

    def _queue_all_failed(self) -> None:
        failed_rows = self.db.get_failed_messages(limit=200)
        count = 0
        for rec in failed_rows:
            self._manual_retries.append(
                {
                    "row_id": rec["row_id"],
                    "serial": rec["serial"] or str(rec["row_id"]),
                    "url": rec["url"],
                    "type": rec["msg_type"],
                    "is_retry": True,
                }
            )
            count += 1
        self._log_event(
            "INFO", f"تمت جدولة {count} رسالة فاشلة لإعادة المحاولة."
        )

    def _restart_browser(self, headless: bool) -> None:
        with self._state_lock:
            self._browser_connected = False
            self._headless = bool(headless)
        try:
            self.engine.start(headless=headless)
            with self._state_lock:
                self._browser_connected = True
                self._last_error = None
            self._qr_notified = False
        except Exception as exc:
            with self._state_lock:
                self._browser_connected = False
                self._last_error = str(exc)
            self._log_event("ERROR", f"فشل تشغيل المتصفح: {exc}")

    def _ensure_browser_ready(self) -> bool:
        """Ensure Playwright browser is running and WhatsApp Web is logged in."""
        if not self.engine.is_running:
            headless = (
                self._desired_headless
                if self._desired_headless is not None
                else bool(self.db.get_settings()["headless"])
            )
            self._restart_browser(headless)
            if not self.engine.is_running:
                self._set_state("ERROR", "فشل تشغيل متصفح Chromium", 15)
                self._interruptible_sleep(15)
                return False

        for _ in range(12):
            if self._stop_event.is_set():
                return False
            self._drain_commands()
            if self._paused:
                return False

            sess = self.engine.check_session_state(capture_qr_if_needed=True)
            if sess == "LOGGED_IN":
                with self._state_lock:
                    self._browser_connected = True
                    self._last_error = None
                if self._qr_notified:
                    self._log_event("INFO", "تم تسجيل الدخول إلى واتساب ويب بنجاح.")
                    self._qr_notified = False
                return True
            if sess == "NEEDS_QR":
                with self._state_lock:
                    self._browser_connected = True
                self._set_state("NEEDS_QR", "في انتظار مسح رمز QR من لوحة التحكم")
                if not self._qr_notified:
                    self._log_event(
                        "WARNING",
                        "جلسة واتساب غير مسجلة — يرجى مسح رمز QR من لوحة التحكم.",
                    )
                    self._qr_notified = True
                self._interruptible_sleep(3)
                return False
            if sess == "ERROR":
                with self._state_lock:
                    self._browser_connected = False
                self._set_state("ERROR", "تعذر الاتصال بنافذة واتساب ويب", 10)
                self._restart_browser(self._headless)
                return False

            self._interruptible_sleep(2)

        return False

    def _interruptible_sleep(self, seconds: float) -> bool:
        """Sleep up to `seconds`, waking early on stop or command. Returns True if interrupted by command."""
        deadline = time.monotonic() + max(0.0, seconds)
        while not self._stop_event.is_set():
            if not self._cmd_queue.empty():
                return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            self._wake_event.wait(timeout=min(1.0, remaining))
            if self._wake_event.is_set():
                self._wake_event.clear()
                if not self._cmd_queue.empty() or self._stop_event.is_set():
                    return True
        return True

    def _enforce_rate_limit(self, per_minute_max: int) -> None:
        now = time.monotonic()
        while self._rate_window and (now - self._rate_window[0]) >= 60.0:
            self._rate_window.popleft()

        if len(self._rate_window) >= max(1, per_minute_max):
            wait_sec = 60.5 - (now - self._rate_window[0])
            if wait_sec > 0:
                self._set_state(
                    "RUNNING",
                    f"تطبيق حد الإرسال بالدقيقة ({per_minute_max}/دقيقة)",
                    wait_sec,
                )
                self._interruptible_sleep(wait_sec)

    def _refresh_counts(self) -> None:
        new_counts: dict[str, dict[str, Any]] = {}
        for msg_type in ("delay", "collection"):
            res = self.sheets.count(msg_type)
            if res:
                new_counts[msg_type] = {
                    "pending": int(res.get("pending", 0)),
                    "sent": int(res.get("sent", 0)),
                    "failed": int(res.get("failed", 0)),
                    "empty": int(res.get("empty", 0)),
                }
        if new_counts:
            with self._state_lock:
                self._sheet_counts.update(new_counts)
                self._last_poll_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def _process_single_task(self, task: dict[str, Any], cfg: dict[str, Any]) -> str:
        """Process one task. Returns 'SENT', 'FAILED', 'SKIPPED', or 'NEEDS_QR'."""
        row_id = int(task.get("row_id", 0))
        msg_type = str(task.get("type", "delay"))
        serial = str(task.get("serial") or row_id)
        url = str(task.get("url") or "").strip()
        is_retry = bool(task.get("is_retry"))
        today_key = datetime.now().strftime("%Y-%m-%d")

        if not is_retry and self.db.is_sent_today(today_key, msg_type, row_id):
            logger.debug("Skipping row=%s (%s): already sent today", row_id, msg_type)
            return "SKIPPED"

        parsed = parse_whatsapp_url(url)
        if parsed is None:
            notes = "رابط واتساب أو رقم هاتف غير صالح"
            synced = self.sheets.update_status(
                row_id, msg_type, "FAILED: Invalid link", notes=notes
            )
            self.db.record_message_result(
                today_key,
                msg_type,
                row_id,
                serial,
                "",
                url,
                "failed",
                error_type="INVALID_LINK",
                notes=notes,
                attempts=1,
                sheet_synced=synced,
            )
            self._log_event(
                "WARNING", f"صف {row_id} ({msg_type}): رابط غير صالح — تم التخطي."
            )
            return "FAILED"

        with self._state_lock:
            self._current_task = {
                "row_id": row_id,
                "type": msg_type,
                "serial": serial,
                "phone": parsed.phone,
            }

        self._enforce_rate_limit(int(cfg["per_minute_max"]))
        if self._stop_event.is_set() or self._paused:
            return "ABORTED"

        max_retries = int(cfg["max_retries"])
        load_timeout = int(cfg["load_timeout_sec"])
        verify_timeout = int(cfg["verify_timeout_sec"])

        last_result = None
        attempts = 0
        for attempt in range(max_retries + 1):
            if self._stop_event.is_set() or self._paused:
                return "ABORTED"
            attempts = attempt + 1
            if attempt > 0:
                self._log_event(
                    "INFO",
                    f"إعادة محاولة صف {row_id} ({parsed.phone}) [{attempt}/{max_retries}]",
                )
                self._interruptible_sleep(4)

            self._set_state(
                "RUNNING",
                f"إرسال إلى {parsed.phone} (صف {row_id})",
            )
            result = self.engine.send_message(
                parsed,
                load_timeout=load_timeout,
                verify_timeout=verify_timeout,
            )
            last_result = result

            if result.outcome in (SendOutcome.SENT, SendOutcome.INVALID_PHONE, SendOutcome.NEEDS_QR):
                break

        with self._state_lock:
            self._current_task = None

        if last_result is None:
            return "FAILED"

        if last_result.outcome == SendOutcome.NEEDS_QR:
            if is_retry:
                self._manual_retries.appendleft(task)
            self._log_event("WARNING", "انتهت الجلسة أثناء الإرسال — بانتظار مسح QR.")
            return "NEEDS_QR"

        if last_result.outcome == SendOutcome.SENT:
            self._rate_window.append(time.monotonic())
            synced = self.sheets.update_status(
                row_id,
                msg_type,
                "Sent",
                notes=f"Sent via Web ({last_result.duration_sec:.1f}s)",
            )
            self.db.record_message_result(
                today_key,
                msg_type,
                row_id,
                serial,
                parsed.phone,
                url,
                "sent",
                error_type=None,
                notes=last_result.notes,
                attempts=attempts,
                sheet_synced=synced,
            )
            with self._state_lock:
                self._session_sent += 1
            self._log_event(
                "INFO",
                f"✅ تم الإرسال: صف {row_id} | {parsed.phone} | {msg_type} ({last_result.duration_sec:.1f}ث)",
            )
            return "SENT"

        sheet_status = (
            "FAILED: Invalid Phone"
            if last_result.outcome == SendOutcome.INVALID_PHONE
            else f"FAILED: {last_result.outcome.value}"
        )
        synced = self.sheets.update_status(
            row_id, msg_type, sheet_status, notes=last_result.notes
        )
        self.db.record_message_result(
            today_key,
            msg_type,
            row_id,
            serial,
            parsed.phone,
            url,
            "failed",
            error_type=last_result.outcome.value,
            notes=last_result.notes,
            attempts=attempts,
            sheet_synced=synced,
        )
        self._log_event(
            "ERROR",
            f"❌ فشل صف {row_id} ({parsed.phone}): {last_result.notes}",
        )
        return "FAILED"

    def _run_loop(self) -> None:
        self._log_event("INFO", "بدء تشغيل محرك الأتمتة.")
        try:
            while not self._stop_event.is_set():
                self._drain_commands()
                if self._stop_event.is_set():
                    break

                if self._paused:
                    self._set_state("PAUSED", "متوقف مؤقتاً بأمر المستخدم")
                    self._interruptible_sleep(1.5)
                    continue

                cfg = self.db.get_settings()
                self.sheets.set_url(str(cfg["web_app_url"]))

                if cfg["working_hours_enabled"] and not is_within_working_hours(
                    datetime.now(), str(cfg["work_start"]), str(cfg["work_end"])
                ):
                    self._set_state(
                        "OUTSIDE_HOURS",
                        f"خارج ساعات العمل ({cfg['work_start']} - {cfg['work_end']})",
                        20,
                    )
                    self._interruptible_sleep(20)
                    continue

                today_key = datetime.now().strftime("%Y-%m-%d")
                today_sent = self.db.get_today_sent_count(today_key)
                if today_sent >= int(cfg["daily_cap"]):
                    self._set_state(
                        "DAILY_CAP_REACHED",
                        f"اكتمل الحد اليومي ({today_sent}/{cfg['daily_cap']})",
                        30,
                    )
                    self._interruptible_sleep(30)
                    continue

                if not self._ensure_browser_ready():
                    continue

                if not self.sheets.check_internet():
                    self._set_state("NO_INTERNET", "انقطع الاتصال بالإنترنت — إعادة الفحص خلال 15ث", 15)
                    self._log_event("WARNING", "لا يوجد اتصال بالإنترنت حالياً.")
                    self._interruptible_sleep(15)
                    continue

                self._refresh_counts()
                sent_or_processed_any = False

                # 1. Process manually queued retries first
                while self._manual_retries and not self._stop_event.is_set():
                    self._drain_commands()
                    if self._paused or self._stop_event.is_set():
                        break
                    if self.db.get_today_sent_count() >= int(cfg["daily_cap"]):
                        break
                    task = self._manual_retries.popleft()
                    outcome = self._process_single_task(task, cfg)
                    if outcome == "NEEDS_QR":
                        break
                    if outcome in ("SENT", "FAILED"):
                        sent_or_processed_any = True
                        delay = random.uniform(
                            int(cfg["delay_min_sec"]), int(cfg["delay_max_sec"])
                        )
                        self._set_state("RUNNING", "انتظار عشوائي قبل الرسالة التالية", delay)
                        self._interruptible_sleep(delay)

                # 2. Drain enabled sheet types in priority order
                enabled_types = [
                    t.strip()
                    for t in str(cfg["enabled_types"]).split(",")
                    if t.strip() in ("delay", "collection")
                ]
                for msg_type in enabled_types:
                    if self._stop_event.is_set() or self._paused:
                        break
                    since_row = 0
                    while not self._stop_event.is_set() and not self._paused:
                        cfg = self.db.get_settings()
                        if cfg["working_hours_enabled"] and not is_within_working_hours(
                            datetime.now(), str(cfg["work_start"]), str(cfg["work_end"])
                        ):
                            break
                        if self.db.get_today_sent_count() >= int(cfg["daily_cap"]):
                            break

                        batch, has_more, next_suggested, _ = self.sheets.fetch_batch(
                            msg_type,
                            limit=int(cfg["batch_size"]),
                            since_row=since_row,
                        )
                        if batch is None:
                            with self._state_lock:
                                self._last_error = "تعذر جلب الدفعة من Google Sheet"
                            break
                        if not batch:
                            break

                        with self._state_lock:
                            self._last_error = None

                        for task in batch:
                            self._drain_commands()
                            if self._stop_event.is_set() or self._paused:
                                break
                            if self.db.get_today_sent_count() >= int(cfg["daily_cap"]):
                                break

                            outcome = self._process_single_task(task, cfg)
                            if outcome == "NEEDS_QR":
                                break
                            if outcome in ("SENT", "FAILED"):
                                sent_or_processed_any = True

                            if outcome == "SENT":
                                with self._state_lock:
                                    session_done = self._session_sent >= self._session_target
                                if session_done:
                                    break_sec = random.uniform(
                                        int(cfg["session_break_min_sec"]),
                                        int(cfg["session_break_max_sec"]),
                                    )
                                    with self._state_lock:
                                        self._session_sent = 0
                                        self._session_target = random.randint(
                                            int(cfg["session_size_min"]),
                                            int(cfg["session_size_max"]),
                                        )
                                    self._log_event(
                                        "INFO",
                                        f"استراحة أمان بين الجلسات لمدة {int(break_sec)} ثانية.",
                                    )
                                    self._set_state("SESSION_BREAK", "استراحة أمان بين الجلسات", break_sec)
                                    self._interruptible_sleep(break_sec)
                                    continue

                            if outcome in ("SENT", "FAILED"):
                                delay = random.uniform(
                                    int(cfg["delay_min_sec"]), int(cfg["delay_max_sec"])
                                )
                                self._set_state("RUNNING", "انتظار عشوائي قبل الرسالة التالية", delay)
                                self._interruptible_sleep(delay)

                        if self._state == "NEEDS_QR" or not has_more:
                            break
                        max_row = max(
                            (int(t.get("row_id", 0)) for t in batch),
                            default=next_suggested,
                        )
                        if max_row <= since_row:
                            break
                        since_row = max_row

                if self._stop_event.is_set() or self._paused or self._state == "NEEDS_QR":
                    continue

                if sent_or_processed_any:
                    self._refresh_counts()

                poll_sec = int(cfg["poll_interval_sec"])
                self._set_state("IDLE", "بانتظار رسائل جديدة في الشيت", poll_sec)
                self._interruptible_sleep(poll_sec)
        except Exception as exc:
            logger.exception("Worker loop crashed: %s", exc)
            with self._state_lock:
                self._last_error = str(exc)
            self._set_state("ERROR", f"خطأ غير متوقع: {exc}")
        finally:
            with self._state_lock:
                self._browser_connected = False
                self._current_task = None
            self.engine.stop()
            self._log_event("INFO", "تم إيقاف محرك الأتمتة وإغلاق المتصفح.")
