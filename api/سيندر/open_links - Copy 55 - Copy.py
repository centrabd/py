#!/usr/bin/env python3
"""
WhatsApp Bulk Message Sender - إرسال رسائل واتساب ويب آلياً مع:
- نسبة الإنجاز والوقت المتوقع (ETA).
- تنظيف التبويبات بعد كل رسالة.
- إعادة محاولة تلقائية عند الفشل المؤقت.
- تحقق بصري، سجل تفصيلي، تصنيف أخطاء، وزر طوارئ مطول.
- عرض فهارس الفشل في التقرير النهائي.
- الانتظار بعد الانتهاء حتى يضغط المستخدم Enter لإغلاق النافذة.
- تحسين الإرسال عبر تكرار الضغط على Enter لضمان الوصول حتى مع بطء النت.
"""

import argparse
import logging
import random
import re
import sys
import time
import webbrowser
from datetime import datetime, timedelta
from pathlib import Path
from enum import Enum

import pyautogui
import keyboard
from pynput.keyboard import Key, Listener as KeyboardListener

# ================== تصنيف الأخطاء ==================
class SendErrorType(Enum):
    BROWSER_ERROR = "Browser Error"
    TIMEOUT = "Timeout"
    WHATSAPP_NOT_LOADED = "WhatsApp Not Loaded"
    INVALID_LINK = "Invalid Link"
    SEND_VERIFICATION_FAILED = "Send Verification Failed"
    UNKNOWN = "Unknown Error"

class SendError(Exception):
    def __init__(self, error_type: SendErrorType, message=""):
        self.error_type = error_type
        self.message = message
        super().__init__(f"{error_type.value}: {message}")

# ================== إعداد التسجيل ==================
class CustomFormatter(logging.Formatter):
    def format(self, record):
        record.time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        return super().format(record)

def setup_logging(log_file="whatsapp_sender.log"):
    logger = logging.getLogger("WhatsAppSender")
    logger.setLevel(logging.DEBUG)
    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setLevel(logging.DEBUG)
    file_format = CustomFormatter("[%(time)s] %(levelname)-8s | %(message)s")
    file_handler.setFormatter(file_format)
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setLevel(logging.INFO)
    console_handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(file_handler)
    logger.addHandler(console_handler)
    return logger

logger = setup_logging()

# ================== إدارة الإيقاف المؤقت وزر الطوارئ ==================
class PauseManager:
    def __init__(self, logger):
        self.paused = False
        self.kill = False
        self.logger = logger
        self.esc_hold_threshold = 2.0
        self.esc_press_time = None
        keyboard.add_hotkey('p', self.toggle_pause)
        keyboard.add_hotkey('r', self.resume)
        self.listener = KeyboardListener(on_press=self.on_press, on_release=self.on_release)
        self.listener.start()

    def on_press(self, key):
        if key == Key.esc and self.esc_press_time is None:
            self.esc_press_time = time.time()

    def on_release(self, key):
        if key == Key.esc and self.esc_press_time is not None:
            duration = time.time() - self.esc_press_time
            self.esc_press_time = None
            if duration >= self.esc_hold_threshold:
                self.kill = True
                self.logger.critical(f"🛑 Emergency stop (Esc held {duration:.1f}s). Terminating.")
                return False

    def toggle_pause(self):
        self.paused = not self.paused
        state = "Paused. Press 'R' to resume." if self.paused else "Resumed."
        self.logger.info(f"⏸️  {state}" if self.paused else f"▶️  {state}")

    def resume(self):
        if self.paused:
            self.paused = False
            self.logger.info("▶️  Resumed.")

    def check_pause(self):
        while self.paused and not self.kill:
            time.sleep(0.5)
        if self.kill:
            sys.exit(0)

    def cleanup(self):
        keyboard.unhook_all()
        self.listener.stop()

# ================== محاكاة بشرية ==================
class HumanSimulator:
    def __init__(self, delay_min, delay_max):
        self.delay_min = delay_min
        self.delay_max = delay_max

    def random_delay(self):
        delay = random.uniform(self.delay_min, self.delay_max)
        logger.debug(f"Random delay: {delay:.2f}s")
        time.sleep(delay)

    def human_mouse_move(self):
        w, h = pyautogui.size()
        x, y = pyautogui.position()
        nx = max(0, min(w-1, x + random.randint(-100, 100)))
        ny = max(0, min(h-1, y + random.randint(-100, 100)))
        pyautogui.moveTo(nx, ny, duration=random.uniform(0.2, 0.8))
        logger.debug("Mouse moved randomly")

# ================== التحقق من الروابط ==================
class LinkValidator:
    @staticmethod
    def is_valid(link):
        pattern = r"^https://api\.whatsapp\.com/send\?phone=\d+(&text=.+)?$"
        return bool(re.match(pattern, link))

# ================== معالج الإدخال ==================
class InputReader:
    @staticmethod
    def from_stdin():
        print("📋 Paste the links (space/comma/newline). Press Enter twice to finish:\n")
        lines = []
        while True:
            line = input()
            if line.strip() == "":
                break
            lines.append(line)
        links = re.split(r'[,\s;]+', "\n".join(lines))
        return [l.strip() for l in links if l.strip()]

    @staticmethod
    def from_file(file_path):
        path = Path(file_path)
        if not path.exists():
            logger.error(f"File not found: {file_path}")
            return []
        with open(path, "r", encoding="utf-8") as f:
            return [line.strip() for line in f if line.strip()]

# ================== التحقق البصري (اختياري) ==================
class SendVerifier:
    SUCCESS_IMAGE = "images/success_check.png"
    ERROR_IMAGE = "images/error_icon.png"

    @staticmethod
    def verify(timeout=3):
        try:
            if pyautogui.locateOnScreen(SendVerifier.SUCCESS_IMAGE, confidence=0.8):
                return True
            if pyautogui.locateOnScreen(SendVerifier.ERROR_IMAGE, confidence=0.8):
                return False
        except Exception as e:
            logger.debug(f"Image search failed: {e}")
        return None

# ================== المُرسِل الأساسي ==================
class WhatsAppSender:
    def __init__(self, pause_manager, human_sim, enable_verification=True,
                 close_tabs=False, max_retries=2):
        self.pause_manager = pause_manager
        self.human_sim = human_sim
        self.enable_verification = enable_verification
        self.close_tabs = close_tabs
        self.max_retries = max_retries
        self.stats = {"success": 0, "failed": 0, "skipped": 0, "unverified": 0}
        self.failed_indices = []  # لتخزين (index, error_message)
        self.start_time_run = None
        self.total = 0
        self.completed = 0

    def send_link(self, link, link_index, total):
        self.pause_manager.check_pause()
        if not LinkValidator.is_valid(link):
            logger.warning(f"⛔ Invalid link (index {link_index}): {link[:80]}")
            self.stats["skipped"] += 1
            self.completed += 1
            return

        # معلومات التقدم
        elapsed = time.time() - self.start_time_run
        avg_time = elapsed / self.completed if self.completed > 0 else 0
        remaining = (total - self.completed) * avg_time
        eta_str = str(timedelta(seconds=int(remaining))) if avg_time > 0 else "calculating..."
        progress_pct = (self.completed / total) * 100
        logger.info(f"📊 Progress: {self.completed}/{total} ({progress_pct:.1f}%) | ETA: {eta_str}")

        success = False
        error_info = ""
        start_time = datetime.now()

        # حلقة إعادة المحاولة
        for attempt in range(self.max_retries + 1):
            if attempt > 0:
                logger.info(f"   🔄 Retry {attempt}/{self.max_retries} after 5s...")
                time.sleep(5)
                self.pause_manager.check_pause()

            try:
                # 1. فتح الرابط في المتصفح
                self.human_sim.human_mouse_move()
                webbrowser.open(link, new=2)
                logger.debug("Browser opened.")
                
                # 2. انتظار أولي لتحميل الصفحة (12 ثانية بدلاً من 8-12 لتحسين الموثوقية)
                load_delay = random.uniform(12, 15)  # زيادة الوقت قليلاً
                time.sleep(load_delay)

                # 3. تكرار الضغط على Enter عدة مرات لضمان الإرسال حتى مع بطء النت
                press_count = 3  # عدد مرات الضغط
                for press_round in range(press_count):
                    self.human_sim.human_mouse_move()
                    pyautogui.press('enter')
                    logger.info(f"   ✅ Enter pressed (round {press_round+1}/{press_count}).")
                    if press_round < press_count - 1:
                        time.sleep(3)  # انتظر 3 ثوانٍ بين كل ضغطة

                # 4. التحقق البصري (اختياري)
                if self.enable_verification:
                    time.sleep(4)  # انتظر قليلاً بعد آخر ضغطة
                    result = SendVerifier.verify()
                    if result is True:
                        success = True
                        logger.info("   ✅ Delivery confirmed.")
                        break
                    elif result is False:
                        raise SendError(SendErrorType.SEND_VERIFICATION_FAILED, "Error icon detected")
                    else:
                        logger.warning("   ⚠️  Verification inconclusive.")
                        self.stats["unverified"] += 1
                        success = True  # اعتبره ناجحاً لكن غير مؤكد
                        break
                else:
                    # إذا تم تعطيل التحقق، اعتبر الإرسال ناجحاً بعد الضغطات المتكررة
                    success = True
                    break

            except SendError as e:
                error_info = f"{e.error_type.value}: {e.message}"
                logger.error(f"   ❌ {error_info}")
                if e.error_type in [SendErrorType.INVALID_LINK]:
                    break  # لا نعيد المحاولة
                if attempt == self.max_retries:
                    self.stats["failed"] += 1
                    self.failed_indices.append((link_index, error_info))
                    break
            except Exception as e:
                err_type = SendErrorType.UNKNOWN
                if "browser" in str(e).lower():
                    err_type = SendErrorType.BROWSER_ERROR
                elif "timeout" in str(e).lower():
                    err_type = SendErrorType.TIMEOUT
                elif "whatsapp" in str(e).lower() or "load" in str(e).lower():
                    err_type = SendErrorType.WHATSAPP_NOT_LOADED
                error_info = f"{err_type.value}: {e}"
                logger.error(f"   ❌ {error_info}")
                if attempt == self.max_retries:
                    self.stats["failed"] += 1
                    self.failed_indices.append((link_index, error_info))
                    break

        if success:
            self.stats["success"] += 1
            # تنظيف التبويب إذا مطلوب
            if self.close_tabs:
                logger.debug("Closing current tab (Ctrl+W)...")
                pyautogui.hotkey('ctrl', 'w')
                time.sleep(0.5)

        end_time = datetime.now()
        duration = (end_time - start_time).total_seconds()
        logger.info(
            f"   📝 Details: index={link_index}, start={start_time.strftime('%H:%M:%S')}, "
            f"end={end_time.strftime('%H:%M:%S')}, duration={duration:.1f}s, "
            f"status={'SUCCESS' if success else 'FAILED'}, error={error_info or 'None'}"
        )

        self.completed += 1

    def run(self, links, between_delay_min, between_delay_max):
        self.total = len(links)
        self.completed = 0
        self.start_time_run = time.time()
        logger.info(f"🚀 Starting to send {self.total} messages.")
        for idx, link in enumerate(links, 1):
            self.send_link(link, idx, self.total)
            if idx < self.total:
                self.human_sim.random_delay()
            self.pause_manager.check_pause()

        # ====== عرض التقرير النهائي ======
        logger.info("=" * 50)
        logger.info("📊 Final Statistics:")
        logger.info(f"   ✅ Success:    {self.stats['success']}")
        logger.info(f"   ❌ Failed:     {self.stats['failed']}")
        logger.info(f"   ⛔ Skipped:    {self.stats['skipped']}")
        logger.info(f"   ⚠️  Unverified: {self.stats['unverified']}")

        # عرض فهارس الفشل إن وجدت
        if self.failed_indices:
            logger.info("   ❌ Failed indices:")
            for idx, err in self.failed_indices:
                logger.info(f"      - Index {idx}: {err}")
        else:
            logger.info("   ✅ No failures.")

        logger.info(f"   📁 Full log:   whatsapp_sender.log")
        logger.info("🏁 All messages processed.")

        # ====== الانتظار حتى يضغط المستخدم Enter لإغلاق النافذة ======
        # نعطي رسالة واضحة، مع إمكانية الخروج الفوري عبر Ctrl+C أو Esc المطول (الذي سيعمل عبر PauseManager)
        try:
            input("\n📋 Press Enter to exit the program...")
        except KeyboardInterrupt:
            logger.info("⏹️  Exited by user (Ctrl+C).")
            sys.exit(0)
        # إذا تم الضغط على Esc مطولاً، PauseManager سينهي البرنامج تلقائياً عبر sys.exit(0) في check_pause
        # لكننا هنا نضمن أن الانتظار لا يعطل الإيقاف الطارئ.

# ================== الدالة الرئيسية ==================
def main():
    parser = argparse.ArgumentParser(description="WhatsApp Bulk Sender with ETA, Tab Cleanup, Retry, and failure tracking")
    parser.add_argument("--delay-min", type=float, default=5.0)
    parser.add_argument("--delay-max", type=float, default=9.0)
    parser.add_argument("--input-file", type=str)
    parser.add_argument("--skip-verify", action="store_true")
    parser.add_argument("--close-tabs", action="store_true", help="Close tab after each send")
    parser.add_argument("--max-retries", type=int, default=2, help="Max retries on temporary errors")
    parser.add_argument("--headless", action="store_true")
    args = parser.parse_args()

    if args.delay_min > args.delay_max:
        logger.error("delay-min must be <= delay-max.")
        sys.exit(1)

    links = InputReader.from_file(args.input_file) if args.input_file else InputReader.from_stdin()
    if not links:
        logger.error("No links. Exiting.")
        sys.exit(1)

    print(f"\n✅ {len(links)} links loaded.")
    print(f"⏱️ Delay range: {args.delay_min}-{args.delay_max}s")
    if args.close_tabs:
        print("🧹 Tab cleanup ENABLED (Ctrl+W after each send).")
    print(f"🔄 Max retries: {args.max_retries}")

    pause_mgr = PauseManager(logger)
    human_sim = HumanSimulator(args.delay_min, args.delay_max)
    sender = WhatsAppSender(
        pause_mgr, human_sim,
        enable_verification=not args.skip_verify,
        close_tabs=args.close_tabs,
        max_retries=args.max_retries
    )

    try:
        print("⚠️ Keep WhatsApp Web active and in focus.")
        print("⌨️  P = Pause, R = Resume, Hold Esc 2s = Emergency Stop\n")
        time.sleep(2)
        sender.run(links, args.delay_min, args.delay_max)
    except KeyboardInterrupt:
        logger.info("⏹️ Interrupted by user.")
    finally:
        pause_mgr.cleanup()
        logger.info("Cleanup done.")

if __name__ == "__main__":
    main()