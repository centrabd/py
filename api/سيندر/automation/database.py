"""Thread-safe SQLite state, settings, message history, and event log storage."""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from config import DB_PATH, DEFAULT_SETTINGS, ensure_data_dirs
from url_parser import parse_hhmm

VALID_TYPE_ORDERS = {
    "delay,collection",
    "collection,delay",
    "delay",
    "collection",
}


def _now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _today_str() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _cast_setting(key: str, raw_val: Any) -> Any:
    default = DEFAULT_SETTINGS[key]
    if isinstance(default, bool):
        if isinstance(raw_val, bool):
            return raw_val
        s = str(raw_val).strip().lower()
        if s in ("1", "true", "yes", "on"):
            return True
        if s in ("0", "false", "no", "off"):
            return False
        raise ValueError(f"قيمة غير صالحة للحقل {key}")
    if isinstance(default, int):
        try:
            return int(float(raw_val))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"يجب أن يكون الحقل {key} رقماً صحيحاً") from exc
    return str(raw_val).strip()


def _serialize_setting(val: Any) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    return str(val)


class Database:
    """SQLite persistence layer with WAL mode and RLock concurrency safety."""

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path is not None else DB_PATH
        ensure_data_dirs(self.db_path.parent)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            str(self.db_path),
            check_same_thread=False,
            timeout=15.0,
        )
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA busy_timeout=10000;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._init_schema()
            self._seed_defaults()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                date_key TEXT NOT NULL,
                msg_type TEXT NOT NULL,
                row_id INTEGER NOT NULL,
                serial TEXT,
                phone TEXT,
                url TEXT NOT NULL,
                status TEXT NOT NULL,
                error_type TEXT,
                notes TEXT,
                attempts INTEGER DEFAULT 0,
                sheet_synced INTEGER DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(date_key, msg_type, row_id)
            );

            CREATE INDEX IF NOT EXISTS idx_messages_date_status
                ON messages(date_key, status);

            CREATE INDEX IF NOT EXISTS idx_messages_updated
                ON messages(updated_at DESC);

            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                level TEXT NOT NULL,
                message TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            """
        )
        self._conn.commit()

    def _seed_defaults(self) -> None:
        now = _now_str()
        for key, val in DEFAULT_SETTINGS.items():
            self._conn.execute(
                """
                INSERT OR IGNORE INTO settings (key, value, updated_at)
                VALUES (?, ?, ?)
                """,
                (key, _serialize_setting(val), now),
            )
        self._conn.commit()

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass

    def get_settings(self) -> dict[str, Any]:
        with self._lock:
            rows = self._conn.execute("SELECT key, value FROM settings").fetchall()
            raw_map = {r["key"]: r["value"] for r in rows}
            result: dict[str, Any] = {}
            for key, default in DEFAULT_SETTINGS.items():
                if key in raw_map:
                    try:
                        result[key] = _cast_setting(key, raw_map[key])
                    except ValueError:
                        result[key] = default
                else:
                    result[key] = default
            return result

    def update_settings(self, updates: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(updates, dict):
            raise ValueError("بيانات الإعدادات غير صالحة")

        with self._lock:
            current = self.get_settings()
            merged = dict(current)

            for key, value in updates.items():
                if key not in DEFAULT_SETTINGS:
                    continue
                merged[key] = _cast_setting(key, value)

            self._validate_settings(merged)

            now = _now_str()
            for key, value in merged.items():
                self._conn.execute(
                    """
                    INSERT INTO settings (key, value, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET
                        value = excluded.value,
                        updated_at = excluded.updated_at
                    """,
                    (key, _serialize_setting(value), now),
                )
            self._conn.commit()
            return merged

    @staticmethod
    def _validate_settings(cfg: dict[str, Any]) -> None:
        url = str(cfg["web_app_url"]).strip()
        if not (url.startswith("https://") or url.startswith("http://")):
            raise ValueError("رابط Google Apps Script يجب أن يبدأ بـ https://")

        if cfg["enabled_types"] not in VALID_TYPE_ORDERS:
            raise ValueError("ترتيب أنواع الرسائل غير صالح")

        if cfg["poll_interval_sec"] < 15:
            raise ValueError("فترة فحص الشيت يجب أن لا تقل عن 15 ثانية")

        if not (1 <= cfg["batch_size"] <= 50):
            raise ValueError("حجم الدفعة يجب أن يكون بين 1 و 50")

        if cfg["delay_min_sec"] < 5 or cfg["delay_max_sec"] < cfg["delay_min_sec"]:
            raise ValueError("الفاصل الزمني بين الرسائل غير صالح (الحد الأدنى 5 ثوانٍ)")

        if cfg["per_minute_max"] < 1:
            raise ValueError("الحد الأقصى في الدقيقة يجب أن يكون 1 على الأقل")

        if (
            cfg["session_size_min"] < 1
            or cfg["session_size_max"] < cfg["session_size_min"]
        ):
            raise ValueError("حجم الجلسة غير صالح")

        if (
            cfg["session_break_min_sec"] < 10
            or cfg["session_break_max_sec"] < cfg["session_break_min_sec"]
        ):
            raise ValueError("مدة استراحة الجلسة غير صالحة")

        if cfg["daily_cap"] < 1:
            raise ValueError("الحد اليومي يجب أن يكون 1 على الأقل")

        if parse_hhmm(str(cfg["work_start"])) is None:
            raise ValueError("صيغة وقت بداية العمل غير صالحة (HH:MM)")

        if parse_hhmm(str(cfg["work_end"])) is None:
            raise ValueError("صيغة وقت نهاية العمل غير صالحة (HH:MM)")

        if not (0 <= cfg["max_retries"] <= 5):
            raise ValueError("عدد المحاولات يجب أن يكون بين 0 و 5")

        if cfg["load_timeout_sec"] < 10:
            raise ValueError("مهلة تحميل الصفحة يجب أن لا تقل عن 10 ثوانٍ")

        if cfg["verify_timeout_sec"] < 5:
            raise ValueError("مهلة تأكيد الإرسال يجب أن لا تقل عن 5 ثوانٍ")

    def record_message_result(
        self,
        date_key: str,
        msg_type: str,
        row_id: int,
        serial: str,
        phone: str,
        url: str,
        status: str,
        error_type: str | None = None,
        notes: str = "",
        attempts: int = 1,
        sheet_synced: bool = False,
    ) -> int:
        now = _now_str()
        synced_int = 1 if sheet_synced else 0
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO messages (
                    date_key, msg_type, row_id, serial, phone, url,
                    status, error_type, notes, attempts, sheet_synced,
                    created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(date_key, msg_type, row_id) DO UPDATE SET
                    serial = excluded.serial,
                    phone = excluded.phone,
                    url = excluded.url,
                    status = excluded.status,
                    error_type = excluded.error_type,
                    notes = excluded.notes,
                    attempts = excluded.attempts,
                    sheet_synced = excluded.sheet_synced,
                    updated_at = excluded.updated_at
                """,
                (
                    date_key,
                    msg_type,
                    int(row_id),
                    serial or "",
                    phone or "",
                    url,
                    status,
                    error_type,
                    notes or "",
                    int(attempts),
                    synced_int,
                    now,
                    now,
                ),
            )
            self._conn.commit()
            row = self._conn.execute(
                """
                SELECT id FROM messages
                WHERE date_key = ? AND msg_type = ? AND row_id = ?
                """,
                (date_key, msg_type, int(row_id)),
            ).fetchone()
            return int(row["id"]) if row else 0

    def is_sent_today(self, date_key: str, msg_type: str, row_id: int) -> bool:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT status FROM messages
                WHERE date_key = ? AND msg_type = ? AND row_id = ?
                """,
                (date_key, msg_type, int(row_id)),
            ).fetchone()
            return bool(row and row["status"] == "sent")

    def get_today_sent_count(self, date_key: str | None = None) -> int:
        dk = date_key or _today_str()
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS cnt FROM messages WHERE date_key = ? AND status = 'sent'",
                (dk,),
            ).fetchone()
            return int(row["cnt"]) if row else 0

    def get_today_stats(self, date_key: str | None = None) -> dict[str, Any]:
        dk = date_key or _today_str()
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT msg_type, status, COUNT(*) AS cnt
                FROM messages
                WHERE date_key = ?
                GROUP BY msg_type, status
                """,
                (dk,),
            ).fetchall()

            stats: dict[str, Any] = {
                "date": dk,
                "sent": 0,
                "failed": 0,
                "skipped": 0,
                "by_type": {
                    "delay": {"sent": 0, "failed": 0, "skipped": 0},
                    "collection": {"sent": 0, "failed": 0, "skipped": 0},
                },
            }
            for r in rows:
                mtype = r["msg_type"]
                st = r["status"]
                cnt = int(r["cnt"])
                if st in ("sent", "failed", "skipped"):
                    stats[st] += cnt
                    if mtype in stats["by_type"]:
                        stats["by_type"][mtype][st] += cnt
            return stats

    def get_recent_messages(
        self, limit: int = 50, status_filter: str | None = None
    ) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        with self._lock:
            if status_filter in ("sent", "failed", "skipped"):
                rows = self._conn.execute(
                    """
                    SELECT * FROM messages
                    WHERE status = ?
                    ORDER BY updated_at DESC, id DESC
                    LIMIT ?
                    """,
                    (status_filter, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT * FROM messages
                    ORDER BY updated_at DESC, id DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            return [dict(r) for r in rows]

    def get_failed_messages(
        self, date_key: str | None = None, limit: int = 100
    ) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        with self._lock:
            if date_key:
                rows = self._conn.execute(
                    """
                    SELECT * FROM messages
                    WHERE date_key = ? AND status = 'failed'
                    ORDER BY updated_at DESC, id DESC
                    LIMIT ?
                    """,
                    (date_key, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT * FROM messages
                    WHERE status = 'failed'
                    ORDER BY updated_at DESC, id DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            return [dict(r) for r in rows]

    def get_message_by_id(self, msg_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM messages WHERE id = ?",
                (int(msg_id),),
            ).fetchone()
            return dict(row) if row else None

    def add_event(self, level: str, message: str) -> None:
        now = _now_str()
        with self._lock:
            self._conn.execute(
                "INSERT INTO events (level, message, created_at) VALUES (?, ?, ?)",
                (level.upper(), message, now),
            )
            self._conn.execute(
                """
                DELETE FROM events
                WHERE id NOT IN (
                    SELECT id FROM events ORDER BY id DESC LIMIT 1000
                )
                """
            )
            self._conn.commit()

    def get_recent_events(self, limit: int = 80) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id, level, message, created_at
                FROM events
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]
