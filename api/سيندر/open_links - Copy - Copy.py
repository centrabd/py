#!/usr/bin/env python3
"""
WhatsApp Bulk Message Sender v3.3.8 - لدعم تطبيق واتساب للويندوز
-------------------------------------------------------------------
- فتح الروابط في المتصفح ← تحويل إلى تطبيق واتساب.
- التركيز على نافذة التطبيق وإضافة ضغطة (Click) قبل الضغط على Enter.
- إغلاق نافذة المحادثة / إغلاق المتصفح بالكامل بعد قياس السرعة.
- أوقات انتظار عشوائية واقعية.
- إحصائيات دقيقة مع ترقيم الروابط الفاشلة.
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

try:
    import pyautogui
    PY_AUTOGUI_AVAILABLE = True
except ImportError:
    PY_AUTOGUI_AVAILABLE = False
    print("⚠️ PyAutoGUI not installed.")

try:
    from pynput.keyboard import Key, Listener as KeyboardListener
    PYNPUT_AVAILABLE = True
except ImportError:
    PYNPUT_AVAILABLE = False
    print("⚠️ pynput not installed.")

try:
    import pygetwindow as gw
    PYGETWINDOW_AVAILABLE = True
except ImportError:
    PYGETWINDOW_AVAILABLE = False
    print("⚠️ pygetwindow not installed.")

if not (PY_AUTOGUI_AVAILABLE and PYNPUT_AVAILABLE and PYGETWINDOW_AVAILABLE):
    print("❌ Missing required libraries. Exiting.")
    sys.exit(1)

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
        self.last_toggle_time = 0
        self.toggle_cooldown = 0.5
        self.listener = KeyboardListener(
            on_press=self.on_press,
            on_release=self.on_release
        )
        self.listener.start()

    def on_press(self, key):
        if key == Key.esc and self.esc_press_time is None:
            self.esc_press_time = time.time()
        try:
            if key.char == 'p' and not self.kill:
                self.toggle_pause()
            elif key.char == 'r' and not self.kill:
                self.resume()
        except AttributeError:
            pass

    def on_release(self, key):
        if key == Key.esc and self.esc_press_time is not None:
            duration = time.time() - self.esc_press_time
            self.esc_press_time = None
            if duration >= self.esc_hold_threshold:
                self.kill = True
                self.logger.critical(f"🛑 Emergency stop (Esc held {duration:.1f}s). Terminating.")
                return False

    def toggle_pause(self):
        now = time.time()
        if now - self.last_toggle_time < self.toggle_cooldown:
            return
        self.last_toggle_time = now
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
        self.listener.stop()

# ================== محاكاة بشرية ==================
class HumanSimulator:
    def __init__(self, delay_min, delay_max):
        self.delay_min = delay_min
        self.delay_max = delay_max
        pyautogui.FAILSAFE = False
        logger.warning("⚠️ PyAutoGUI FAILSAFE disabled.")

    def random_delay(self):
        delay = random.uniform(self.delay_min, self.delay_max)
        logger.debug(f"Random delay: {delay:.2f}s")
        time.sleep(delay)

    def human_mouse_move(self, margin=200):
        w, h = pyautogui.size()
        margin = min(margin, w//2 - 10, h//2 - 10)
        if margin < 10:
            x = w // 2 + random.randint(-50, 50)
            y = h // 2 + random.randint(-50, 50)
        else:
            x = margin + random.randint(0, w - 2 * margin)
            y = margin + random.randint(0, h - 2 * margin)
        pyautogui.moveTo(x, y, duration=random.uniform(0.2, 0.7))
        logger.debug(f"Mouse moved safely to ({x}, {y})")

    @staticmethod
    def focus_whatsapp_app():
        """البحث عن نافذة تطبيق واتساب وتنشيطها."""
        app_titles = ['whatsapp', 'whatsapp desktop', 'واتساب']
        windows = gw.getWindowsWithTitle('')
        for win in windows:
            title_lower = win.title.lower()
            if any(app in title_lower for app in app_titles):
                if not win.isActive:
                    win.activate()
                    time.sleep(random.uniform(0.3, 0.6))
                logger.debug(f"WhatsApp window activated: {win.title}")
                return True
        logger.warning("⚠️ WhatsApp window not found. Trying Alt+Tab.")
        pyautogui.hotkey('alt', 'tab')
        time.sleep(random.uniform(0.4, 0.8))
        return False

    @staticmethod
    def focus_browser():
        """تنشيط نافذة المتصفح."""
        browser_titles = ['chrome', 'firefox', 'edge', 'opera', 'brave']
        windows = gw.getWindowsWithTitle('')
        for win in windows:
            title_lower = win.title.lower()
            if any(b in title_lower for b in browser_titles):
                if not win.isActive:
                    win.activate()
                    time.sleep(random.uniform(0.3, 0.6))
                return True
        pyautogui.hotkey('alt', 'tab')
        time.sleep(0.5)
        return True

# ================== التحقق من الروابط ==================
class LinkValidator:
    @staticmethod
    def is_valid(link):
        pattern = r"^https://api\.whatsapp\.com/send\?phone=(\d+)(&text=.+)?$"
        match = re.match(pattern, link)
        if not match:
            return False
        phone = match.group(1)
        if not phone.isdigit() or len(phone) < 10 or len(phone) > 15:
            return False
        return True

    @staticmethod
    def validate_and_filter(links):
        valid, invalid = [], []
        for link in links:
            if LinkValidator.is_valid(link):
                valid.append(link)
            else:
                invalid.append(link)
        return valid, invalid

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

# ================== التحقق البصري ==================
class SendVerifier:
    SUCCESS_IMAGE = "images/whatsapp_sent.png"  
    ERROR_IMAGE = "images/whatsapp_error.png"

    @staticmethod
    def is_available():
        try:
            import pyscreeze
            return True
        except ImportError:
            return False

    @staticmethod
    def verify(timeout=5):
        if not SendVerifier.is_available():
            return None
        if not Path(SendVerifier.SUCCESS_IMAGE).exists() or not Path(SendVerifier.ERROR_IMAGE).exists():
            logger.warning("⚠️ Verification images not found. Disabling.")
            return None
        try:
            if pyautogui.locateOnScreen(SendVerifier.SUCCESS_IMAGE, confidence=0.8, timeout=timeout):
                return True
            if pyautogui.locateOnScreen(SendVerifier.ERROR_IMAGE, confidence=0.8, timeout=timeout):
                return False
        except Exception as e:
            logger.debug(f"Image search failed: {e}")
        return None

# ================== دالة اختبار السرعة وإغلاق المتصفح بالكامل ==================
def perform_speed_test(speed_test_url="https://fast.com", wait_time=15):
    logger.info(f"🌐 Opening speed test: {speed_test_url}")
    HumanSimulator.focus_browser()
    webbrowser.open(speed_test_url, new=2)
    time.sleep(2)
    
    # تأكيد التركيز على المتصفح أثناء اختبار السرعة
    HumanSimulator.focus_browser()
    time.sleep(wait_time)
    
    # إغلاق نافذة المتصفح **بالكامل** بأمان باستخدام Alt + F4
    logger.info("🧹 Closing ENTIRE browser window...")
    HumanSimulator.focus_browser()
    time.sleep(0.5)
    pyautogui.hotkey('alt', 'f4')  # إغلاق النافذة بالكامل
    
    # العودة إلى تطبيق واتساب بشكل عشوائي وواقعي
    time.sleep(random.uniform(0.8, 1.5))
    HumanSimulator.focus_whatsapp_app()
    time.sleep(1)

# ================== المُرسِل الأساسي ==================
class WhatsAppSender:
    def __init__(self, pause_manager, human_sim, enable_verification=True,
                 close_tabs=False, max_retries=2, speed_test_interval=10,
                 speed_test_url="https://fast.com", speed_test_wait=15):
        self.pause_manager = pause_manager
        self.human_sim = human_sim
        self.enable_verification = enable_verification and SendVerifier.is_available()
        if enable_verification and not SendVerifier.is_available():
            logger.warning("⚠️ Visual verification disabled (pyscreeze missing).")
        self.close_tabs = close_tabs
        self.max_retries = max_retries
        self.speed_test_interval = speed_test_interval
        self.speed_test_url = speed_test_url
        self.speed_test_wait = speed_test_wait

        self.stats = {"success": 0, "failed": 0, "skipped": 0, "unverified": 0}
        self.failed_indices = []
        self.start_time_run = None
        self.total = 0
        self.completed = 0
        self.successful_sent = 0

    def send_link(self, link, link_index, total):
        self.pause_manager.check_pause()
        if not LinkValidator.is_valid(link):
            logger.warning(f"⛔ Invalid link (index {link_index}): {link[:80]}")
            self.stats["skipped"] += 1
            self.completed += 1
            return

        elapsed = time.time() - self.start_time_run
        avg_time = elapsed / self.successful_sent if self.successful_sent > 0 else 0
        remaining = (total - self.completed) * avg_time
        eta_str = str(timedelta(seconds=int(remaining))) if avg_time > 0 else "calculating..."
        progress_pct = (self.completed / total) * 100 if total > 0 else 0
        logger.info(f"📊 Progress: {self.completed}/{total} ({progress_pct:.1f}%) | ETA: {eta_str}")

        success = False
        error_info = ""
        start_time = datetime.now()

        for attempt in range(self.max_retries + 1):
            if attempt > 0:
                logger.info(f"   🔄 Retry {attempt}/{self.max_retries} after 5s...")
                time.sleep(5)
                self.pause_manager.check_pause()

            try:
                # 1. تنشيط المتصفح لفتح الرابط
                self.human_sim.focus_browser()
                if not webbrowser.open(link, new=2):
                    raise SendError(SendErrorType.BROWSER_ERROR, "Failed to open URL")
                
                time.sleep(random.uniform(2.5, 4.0))

                # 2. الانتظار حتى يفتح تطبيق واتساب والبحث عن النافذة
                if not self.human_sim.focus_whatsapp_app():
                    time.sleep(random.uniform(3.0, 5.0))
                    if not self.human_sim.focus_whatsapp_app():
                        raise SendError(SendErrorType.WHATSAPP_NOT_LOADED, "WhatsApp app window not found")

                # 3. تحريك الماوس، الضغط بالماوس (Click) لتفعيل النافذة، ثم الضغط على Enter
                time.sleep(random.uniform(0.5, 1.2))
                self.human_sim.human_mouse_move()
                pyautogui.click()
                time.sleep(random.uniform(0.3, 0.8))
                pyautogui.press('enter')
                logger.info("   ✅ Clicked & Enter pressed in WhatsApp app.")

                # 4. التحقق البصري (اختياري)
                if self.enable_verification:
                    time.sleep(random.uniform(3.5, 4.5))
                    result = SendVerifier.verify()
                    if result is True:
                        success = True
                        logger.info("   ✅ Delivery confirmed.")
                        break
                    elif result is False:
                        raise SendError(SendErrorType.SEND_VERIFICATION_FAILED, "Error detected")
                    else:
                        logger.warning("   ⚠️  Verification inconclusive.")
                        self.stats["unverified"] += 1
                        success = True
                        break
                else:
                    success = True
                    break

            except SendError as e:
                error_info = f"{e.error_type.value}: {e.message}"
                logger.error(f"   ❌ {error_info}")
                if e.error_type == SendErrorType.INVALID_LINK:
                    break
                if attempt == self.max_retries:
                    self.stats["failed"] += 1
                    self.failed_indices.append((link_index, error_info))
                    break
            except Exception as e:
                err_type = SendErrorType.UNKNOWN
                err_str = str(e).lower()
                if "browser" in err_str or "window" in err_str:
                    err_type = SendErrorType.BROWSER_ERROR
                elif "timeout" in err_str:
                    err_type = SendErrorType.TIMEOUT
                elif "whatsapp" in err_str or "load" in err_str:
                    err_type = SendErrorType.WHATSAPP_NOT_LOADED
                error_info = f"{err_type.value}: {e}"
                logger.error(f"   ❌ {error_info}")
                if attempt == self.max_retries:
                    self.stats["failed"] += 1
                    self.failed_indices.append((link_index, error_info))
                    break

        if success:
            self.stats["success"] += 1
            self.successful_sent += 1
            if self.close_tabs:
                self._close_whatsapp_chat()
        else:
            pass

        self.completed += 1

        end_time = datetime.now()
        duration = (end_time - start_time).total_seconds()
        logger.info(
            f"   📝 Details: start={start_time.strftime('%H:%M:%S')}, "
            f"end={end_time.strftime('%H:%M:%S')}, duration={duration:.1f}s, "
            f"status={'SUCCESS' if success else 'FAILED'}, error={error_info or 'None'}"
        )

        # اختبار السرعة
        if self.speed_test_interval > 0 and self.completed % self.speed_test_interval == 0 and self.completed < total:
            logger.info(f"⏳ Reached {self.completed} messages, performing speed test...")
            perform_speed_test(self.speed_test_url, self.speed_test_wait)
            time.sleep(random.uniform(1.5, 3.0))

    def _close_whatsapp_chat(self):
        """إغلاق نافذة المحادثة في تطبيق واتساب (باستخدام Alt+F4)."""
        try:
            self.human_sim.focus_whatsapp_app()
            time.sleep(random.uniform(0.4, 0.8))
            pyautogui.hotkey('alt', 'f4')
            logger.debug("WhatsApp chat window closed (Alt+F4).")
        except Exception as e:
            logger.warning(f"Could not close chat window: {e}")

    def run(self, links):
        self.total = len(links)
        self.completed = 0
        self.successful_sent = 0
        self.start_time_run = time.time()
        logger.info(f"🚀 Starting to send {self.total} messages.")
        for idx, link in enumerate(links, 1):
            self.send_link(link, idx, self.total)
            if idx < self.total:
                self.human_sim.random_delay()
            self.pause_manager.check_pause()

        logger.info("=" * 50)
        logger.info("📊 Final Statistics:")
        logger.info(f"   ✅ Success:    {self.stats['success']}")
        logger.info(f"   ❌ Failed:     {self.stats['failed']}")
        logger.info(f"   ⛔ Skipped:    {self.stats['skipped']}")
        logger.info(f"   ⚠️  Unverified: {self.stats['unverified']}")
        if self.failed_indices:
            logger.info("   ❌ Failed indices:")
            for idx, err in self.failed_indices:
                logger.info(f"      - Index {idx}: {err}")
        else:
            logger.info("   ✅ No failures.")
        logger.info(f"   📁 Full log:   whatsapp_sender.log")
        logger.info("🏁 All messages processed.")

# ================== دالة الانتظار قبل الإغلاق ==================
def wait_for_exit():
    print("\n" + "=" * 50)
    print("📋 Press Enter twice to exit the program.")
    try:
        input()
        input()
    except KeyboardInterrupt:
        print("\n👋 Exiting.")

# ================== الدالة الرئيسية ==================
def main():
    parser = argparse.ArgumentParser(
        description="WhatsApp Bulk Sender v3.3.8 - لدعم تطبيق واتساب للويندوز"
    )
    parser.add_argument("--delay-min", type=float, default=5.0)
    parser.add_argument("--delay-max", type=float, default=9.0)
    parser.add_argument("--input-file", type=str)
    parser.add_argument("--skip-verify", action="store_true")
    parser.add_argument("--close-tabs", action="store_true", help="Close chat window after each send")
    parser.add_argument("--max-retries", type=int, default=2)
    parser.add_argument("--speed-test-interval", type=int, default=10)
    parser.add_argument("--speed-test-url", type=str, default="https://fast.com")
    parser.add_argument("--speed-test-wait", type=int, default=15)
    args = parser.parse_args()

    if args.delay_min > args.delay_max:
        logger.error("delay-min must be <= delay-max.")
        sys.exit(1)

    raw_links = InputReader.from_file(args.input_file) if args.input_file else InputReader.from_stdin()
    if not raw_links:
        logger.error("No links provided. Exiting.")
        sys.exit(1)

    valid_links, invalid_links = LinkValidator.validate_and_filter(raw_links)
    if invalid_links:
        logger.warning(f"⚠️ {len(invalid_links)} invalid links skipped.")
        for link in invalid_links[:5]:
            logger.warning(f"   - {link[:80]}")
        if len(invalid_links) > 5:
            logger.warning(f"   ... and {len(invalid_links)-5} more.")

    if not valid_links:
        logger.error("No valid links found. Exiting.")
        sys.exit(1)

    print(f"\n✅ {len(valid_links)} valid links loaded (out of {len(raw_links)} total).")
    print(f"⏱️ Delay range: {args.delay_min}-{args.delay_max}s")
    if args.close_tabs:
        print("🧹 Chat window closing ENABLED (Alt+F4 after each send).")
    print(f"🔄 Max retries: {args.max_retries}")
    if args.speed_test_interval > 0:
        print(f"🌐 Speed test every {args.speed_test_interval} messages at {args.speed_test_url}")
    else:
        print("🌐 Speed test DISABLED.")

    pause_mgr = PauseManager(logger)
    human_sim = HumanSimulator(args.delay_min, args.delay_max)
    sender = WhatsAppSender(
        pause_manager=pause_mgr,
        human_sim=human_sim,
        enable_verification=not args.skip_verify,
        close_tabs=args.close_tabs,
        max_retries=args.max_retries,
        speed_test_interval=args.speed_test_interval,
        speed_test_url=args.speed_test_url,
        speed_test_wait=args.speed_test_wait
    )

    try:
        print("⚠️ Make sure WhatsApp Desktop app is installed and logged in.")
        print("⌨️  P = Pause, R = Resume, Hold Esc 2s = Emergency Stop\n")
        time.sleep(2)
        sender.run(valid_links)
    except KeyboardInterrupt:
        logger.info("⏹️ Interrupted by user.")
    finally:
        pause_mgr.cleanup()
        logger.info("Cleanup done.")

    wait_for_exit()

if __name__ == "__main__":
    main()