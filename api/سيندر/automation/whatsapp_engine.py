"""Playwright WhatsApp Web engine with isolated persistent session and delivery verification."""

from __future__ import annotations

import logging
import os
import random
import time
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from playwright.sync_api import BrowserContext, Page, Playwright, sync_playwright

from config import PROFILE_DIR, QR_PATH, ensure_data_dirs
from url_parser import ParsedWhatsAppLink

logger = logging.getLogger("WhatsAppAutomation")

DESKTOP_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

LOGGED_IN_SELECTORS = (
    "#pane-side",
    "div[aria-label='Chat list']",
    "div[data-testid='chat-list']",
    "div[data-testid='chat-list-search']",
    "button[aria-label='New chat']",
    "button[aria-label='دردشة جديدة']",
)

QR_SELECTORS = (
    "canvas[aria-label*='Scan']",
    "canvas[aria-label*='مسح']",
    "div[data-ref] canvas",
    "canvas",
)

COMPOSE_SELECTORS = (
    "footer div[contenteditable='true'][role='textbox']",
    "div[data-testid='conversation-compose-box-input']",
    "footer div[contenteditable='true']",
)

SEND_BUTTON_SELECTORS = (
    "button[aria-label='Send']",
    "button[aria-label='إرسال']",
    "span[data-icon='send']",
    "span[data-icon='wds-ic-send-filled']",
    "button[data-tab='11']",
)

INVALID_TEXT_MARKERS = (
    "phone number shared via url is invalid",
    "url is invalid",
    "isn't on whatsapp",
    "is not on whatsapp",
    "غير صالح",
    "غير مسجل",
    "الرقم الذي تمت مشاركته",
    "لا يستخدم واتساب",
)


class SendOutcome(str, Enum):
    SENT = "SENT"
    INVALID_PHONE = "INVALID_PHONE"
    NEEDS_QR = "NEEDS_QR"
    TIMEOUT = "TIMEOUT"
    SEND_FAILED = "SEND_FAILED"
    BROWSER_ERROR = "BROWSER_ERROR"


@dataclass(frozen=True)
class SendResult:
    outcome: SendOutcome
    notes: str
    duration_sec: float


class WhatsAppEngine:
    """Single-threaded Playwright controller for WhatsApp Web."""

    def __init__(
        self,
        profile_dir: Path | None = None,
        qr_path: Path | None = None,
    ) -> None:
        self.profile_dir = Path(profile_dir) if profile_dir is not None else PROFILE_DIR
        self.qr_path = Path(qr_path) if qr_path is not None else QR_PATH
        self._pw: Playwright | None = None
        self._context: BrowserContext | None = None
        self._page: Page | None = None
        self._headless: bool = True

    @property
    def is_running(self) -> bool:
        return self._context is not None and self._page is not None

    @property
    def headless(self) -> bool:
        return self._headless

    def start(self, headless: bool = True) -> None:
        """Start Playwright persistent Chromium context on the current thread."""
        self.stop()
        ensure_data_dirs(self.profile_dir.parent)
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        self._headless = bool(headless)

        logger.info("Starting Playwright Chromium (headless=%s)...", self._headless)
        self._pw = sync_playwright().start()
        self._context = self._pw.chromium.launch_persistent_context(
            user_data_dir=str(self.profile_dir),
            headless=self._headless,
            viewport={"width": 1280, "height": 800},
            user_agent=DESKTOP_USER_AGENT,
            locale="en-US",
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--disable-dev-shm-usage",
            ],
        )
        self._page = (
            self._context.pages[0]
            if self._context.pages
            else self._context.new_page()
        )
        self._page.set_default_timeout(30_000)
        self._page.goto("https://web.whatsapp.com/", wait_until="domcontentloaded")
        logger.info("WhatsApp Web opened.")

    def stop(self) -> None:
        if self._context is not None:
            try:
                self._context.close()
            except Exception as exc:
                logger.debug("Context close warning: %s", exc)
            self._context = None
            self._page = None
        if self._pw is not None:
            try:
                self._pw.stop()
            except Exception as exc:
                logger.debug("Playwright stop warning: %s", exc)
            self._pw = None

    def _first_visible(self, selectors: tuple[str, ...]):
        if self._page is None:
            return None
        for sel in selectors:
            try:
                loc = self._page.locator(sel).first
                if loc.is_visible(timeout=250):
                    return loc
            except Exception:
                continue
        return None

    def _remove_stale_qr(self) -> None:
        try:
            if self.qr_path.exists():
                self.qr_path.unlink()
        except Exception:
            pass

    def _capture_qr(self) -> bool:
        if self._page is None:
            return False
        ensure_data_dirs(self.qr_path.parent)
        tmp_path = self.qr_path.with_suffix(".png.tmp")
        try:
            qr_container = self._first_visible(("div[data-ref]",))
            target = qr_container or self._first_visible(QR_SELECTORS)
            if target is not None:
                target.screenshot(path=str(tmp_path))
            else:
                self._page.screenshot(path=str(tmp_path))
            os.replace(tmp_path, self.qr_path)
            return True
        except Exception as exc:
            logger.debug("QR capture failed: %s", exc)
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except Exception:
                pass
            return False

    def check_session_state(self, capture_qr_if_needed: bool = True) -> str:
        """Return LOGGED_IN, NEEDS_QR, LOADING, or ERROR."""
        if self._page is None:
            return "ERROR"
        try:
            if self._first_visible(LOGGED_IN_SELECTORS) is not None:
                self._remove_stale_qr()
                return "LOGGED_IN"

            if self._first_visible(QR_SELECTORS) is not None:
                if capture_qr_if_needed:
                    self._capture_qr()
                return "NEEDS_QR"

            return "LOADING"
        except Exception as exc:
            logger.debug("Session check error: %s", exc)
            return "ERROR"

    def _check_invalid_dialog(self) -> str | None:
        if self._page is None:
            return None
        for sel in ("div[data-animate-modal-popup='true']", "[role='dialog']"):
            try:
                loc = self._page.locator(sel).first
                if loc.is_visible(timeout=200):
                    text = (loc.inner_text(timeout=500) or "").strip()
                    lower = text.lower()
                    if any(marker in lower for marker in INVALID_TEXT_MARKERS):
                        self._dismiss_dialog(loc)
                        return text
            except Exception:
                continue
        return None

    def _dismiss_dialog(self, dialog_loc) -> None:
        for btn_sel in (
            "button:has-text('OK')",
            "button:has-text('موافق')",
            "button[data-testid='popup-controls-ok']",
            "button",
        ):
            try:
                btn = dialog_loc.locator(btn_sel).first
                if btn.is_visible(timeout=300):
                    btn.click(timeout=1000)
                    return
            except Exception:
                continue

    def _get_compose_text(self, compose_loc) -> str:
        try:
            return (compose_loc.inner_text(timeout=500) or "").strip()
        except Exception:
            return ""

    def _count_outgoing_bubbles(self) -> int:
        if self._page is None:
            return 0
        try:
            return int(self._page.locator("div.message-out").count())
        except Exception:
            return 0

    def _last_outgoing_has_ack(self) -> bool:
        if self._page is None:
            return False
        try:
            last_msg = self._page.locator("div.message-out").last
            for sel in (
                "span[data-icon='msg-check']",
                "span[data-icon='msg-dblcheck']",
            ):
                if last_msg.locator(sel).count() > 0:
                    return True
        except Exception:
            pass
        return False

    def _wait_flush_pending_clock(self, timeout_sec: float = 5.0) -> None:
        if self._page is None:
            return
        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline:
            try:
                last_msg = self._page.locator("div.message-out").last
                if last_msg.locator("span[data-icon='msg-time']").count() == 0:
                    return
            except Exception:
                return
            time.sleep(0.3)

    def send_message(
        self,
        parsed: ParsedWhatsAppLink,
        load_timeout: int = 45,
        verify_timeout: int = 15,
    ) -> SendResult:
        """Open a WhatsApp Web direct chat URL, send the prefilled message, and verify delivery."""
        started = time.monotonic()
        if self._page is None:
            return SendResult(
                SendOutcome.BROWSER_ERROR, "المتصفح غير متصل", 0.0
            )

        try:
            self._page.goto(
                parsed.web_url,
                wait_until="domcontentloaded",
                timeout=max(10, int(load_timeout)) * 1000,
            )
        except Exception as exc:
            return SendResult(
                SendOutcome.TIMEOUT,
                f"تعذر فتح رابط المحادثة: {exc}",
                round(time.monotonic() - started, 2),
            )

        compose_loc = None
        deadline = time.monotonic() + max(10, int(load_timeout))
        while time.monotonic() < deadline:
            invalid_msg = self._check_invalid_dialog()
            if invalid_msg is not None:
                return SendResult(
                    SendOutcome.INVALID_PHONE,
                    "الرقم غير مسجل على واتساب أو غير صالح",
                    round(time.monotonic() - started, 2),
                )

            if self._first_visible(QR_SELECTORS) is not None:
                self._capture_qr()
                return SendResult(
                    SendOutcome.NEEDS_QR,
                    "انتهت جلسة واتساب ويب ويلزم مسح QR",
                    round(time.monotonic() - started, 2),
                )

            compose_loc = self._first_visible(COMPOSE_SELECTORS)
            if compose_loc is not None:
                break

            time.sleep(0.5)

        if compose_loc is None:
            return SendResult(
                SendOutcome.TIMEOUT,
                "انتهت مهلة تحميل المحادثة قبل ظهور مربع الإرسال",
                round(time.monotonic() - started, 2),
            )

        time.sleep(random.uniform(1.2, 2.5))
        out_before = self._count_outgoing_bubbles()

        send_btn = self._first_visible(SEND_BUTTON_SELECTORS)
        try:
            if send_btn is not None:
                send_btn.click(timeout=5000)
            else:
                compose_loc.click(timeout=3000)
                self._page.keyboard.press("Enter")
        except Exception as exc:
            return SendResult(
                SendOutcome.SEND_FAILED,
                f"فشل النقر على زر الإرسال: {exc}",
                round(time.monotonic() - started, 2),
            )

        verify_deadline = time.monotonic() + max(5, int(verify_timeout))
        verified = False
        while time.monotonic() < verify_deadline:
            compose_empty = self._get_compose_text(compose_loc) == ""
            out_after = self._count_outgoing_bubbles()
            has_ack = self._last_outgoing_has_ack()
            if compose_empty and (out_after > out_before or has_ack):
                verified = True
                break
            time.sleep(0.4)

        if not verified:
            return SendResult(
                SendOutcome.SEND_FAILED,
                "لم يتم التأكد من خروج الرسالة من مربع الكتابة",
                round(time.monotonic() - started, 2),
            )

        self._wait_flush_pending_clock(timeout_sec=5.0)
        return SendResult(
            SendOutcome.SENT,
            "تم الإرسال والتحقق عبر واتساب ويب",
            round(time.monotonic() - started, 2),
        )
