"""Google Apps Script (api.gs v8.4.0) HTTP client with retry and internet checks."""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime
from typing import Any

import requests

logger = logging.getLogger("WhatsAppAutomation")


class GoogleSheetClient:
    """Thread-safe HTTP client matching api.gs v8.4.0 endpoints and lock retries."""

    def __init__(self, url: str, timeout: int = 60) -> None:
        self._url = url.strip()
        self._timeout = timeout
        self._lock = threading.Lock()
        self._session = requests.Session()
        self._session.headers.update({"User-Agent": "WhatsAppAutomation/8.0"})

    @property
    def url(self) -> str:
        with self._lock:
            return self._url

    def set_url(self, url: str) -> None:
        with self._lock:
            self._url = url.strip()

    def ping(self) -> tuple[bool, str]:
        try:
            res = self._session.get(
                self.url, params={"action": "ping"}, timeout=20
            )
            if res.status_code != 200:
                return False, f"HTTP {res.status_code}"
            data = res.json()
            if data.get("success"):
                return True, str(data.get("message", "pong"))
            return False, str(data.get("error", "Unknown error"))
        except Exception as exc:
            return False, str(exc)

    def count(self, msg_type: str) -> dict[str, Any] | None:
        try:
            res = self._session.get(
                self.url,
                params={"action": "count", "type": msg_type},
                timeout=self._timeout,
            )
            if res.status_code != 200:
                logger.warning("Sheet count HTTP %s for %s", res.status_code, msg_type)
                return None
            data = res.json()
            if not isinstance(data, dict) or not data.get("success"):
                logger.warning("Sheet count error for %s: %s", msg_type, data)
                return None
            return data
        except Exception as exc:
            logger.warning("Sheet count failed for %s: %s", msg_type, exc)
            return None

    def fetch_batch(
        self, msg_type: str, limit: int = 5, since_row: int = 0
    ) -> tuple[list[dict[str, Any]] | None, bool, int, int]:
        """Return (batch, has_more, next_suggested, total_pending)."""
        params: dict[str, Any] = {
            "action": "fetch",
            "type": msg_type,
            "limit": limit,
        }
        if since_row > 0:
            params["since_row"] = since_row

        try:
            res = self._session.get(self.url, params=params, timeout=self._timeout)
            if res.status_code != 200:
                logger.error("Sheet fetch HTTP %s: %s", res.status_code, res.text[:200])
                return None, False, 0, 0
            data = res.json()
            if not isinstance(data, dict) or not data.get("success"):
                err = data.get("error") if isinstance(data, dict) else "Invalid JSON"
                logger.error("Sheet fetch server error: %s", err)
                return None, False, 0, 0
            batch = data.get("batch", [])
            has_more = bool(data.get("has_more", False))
            next_suggested = int(data.get("next_suggested", 0) or 0)
            total_pending = int(data.get("total_pending", 0) or 0)
            return batch, has_more, next_suggested, total_pending
        except Exception as exc:
            logger.error("Sheet fetch failed (%s): %s", msg_type, exc)
            return None, False, 0, 0

    def update_status(
        self,
        row_id: int,
        msg_type: str,
        status: str,
        notes: str = "",
        max_attempts: int = 4,
    ) -> bool:
        """Update row status in Google Sheet, retrying on LockService busy responses."""
        payload = {
            "row_id": int(row_id),
            "type": msg_type,
            "status": status,
            "notes": notes,
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }

        for attempt in range(1, max_attempts + 1):
            try:
                res = self._session.post(self.url, json=payload, timeout=35)
                if res.status_code == 200:
                    data = res.json()
                    if data.get("success"):
                        return True
                    err = str(data.get("error", ""))
                    logger.warning(
                        "Sheet update rejected (row=%s, attempt=%s/%s): %s",
                        row_id,
                        attempt,
                        max_attempts,
                        err,
                    )
                else:
                    logger.warning(
                        "Sheet update HTTP %s (row=%s, attempt=%s/%s)",
                        res.status_code,
                        row_id,
                        attempt,
                        max_attempts,
                    )
            except Exception as exc:
                logger.warning(
                    "Sheet update exception (row=%s, attempt=%s/%s): %s",
                    row_id,
                    attempt,
                    max_attempts,
                    exc,
                )

            if attempt < max_attempts:
                time.sleep(attempt * 2)

        logger.error(
            "Sheet update permanently failed for row=%s (%s)", row_id, msg_type
        )
        return False

    def sync_form(self) -> tuple[bool, str]:
        try:
            res = self._session.get(
                self.url, params={"action": "sync_form"}, timeout=self._timeout
            )
            if res.status_code != 200:
                return False, f"HTTP {res.status_code}"
            data = res.json()
            if data.get("success"):
                return True, str(data.get("message", "Synced"))
            return False, str(data.get("error", "Unknown error"))
        except Exception as exc:
            return False, str(exc)

    def check_internet(self) -> bool:
        for url in ("https://www.google.com/generate_204", "https://www.cloudflare.com"):
            try:
                res = self._session.get(url, timeout=6)
                if res.status_code < 500:
                    return True
            except Exception:
                continue
        return False
