"""Configuration and logging setup for WhatsApp Automation Sender."""

from __future__ import annotations

import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

APP_NAME = "WhatsApp Automation Sender"
APP_VERSION = "8.0.0"

DEFAULT_WEB_APP_URL = (
    "https://script.google.com/macros/s/"
    "AKfycbyS9uwhOGm_ulpuLr7jjgiUeYC3KZOGY9WAyTvMDQ_AQExvrDFZbK7Ed5_33KloQM8M/exec"
)

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765

BASE_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = BASE_DIR / "templates"

_DEFAULT_LOCAL_APP_DATA = Path(os.environ.get("LOCALAPPDATA") or Path.home())
DATA_DIR = Path(
    os.environ.get("WA_DATA_DIR") or (_DEFAULT_LOCAL_APP_DATA / "WhatsAppAutomation")
)
DB_PATH = DATA_DIR / "sender.db"
PROFILE_DIR = DATA_DIR / "wa_profile"
LOG_PATH = DATA_DIR / "sender.log"
QR_PATH = DATA_DIR / "qr.png"
LOCK_PATH = DATA_DIR / "app.lock"

DEFAULT_SETTINGS: dict[str, object] = {
    "web_app_url": DEFAULT_WEB_APP_URL,
    "enabled_types": "delay,collection",
    "poll_interval_sec": 120,
    "batch_size": 5,
    "delay_min_sec": 25,
    "delay_max_sec": 65,
    "per_minute_max": 2,
    "session_size_min": 10,
    "session_size_max": 20,
    "session_break_min_sec": 180,
    "session_break_max_sec": 360,
    "daily_cap": 80,
    "working_hours_enabled": True,
    "work_start": "09:00",
    "work_end": "22:00",
    "max_retries": 2,
    "load_timeout_sec": 45,
    "verify_timeout_sec": 15,
    "headless": True,
    "auto_start": True,
}


def ensure_data_dirs(data_dir: Path | None = None) -> Path:
    """Create the runtime data directory outside OneDrive."""
    target = Path(data_dir) if data_dir is not None else DATA_DIR
    target.mkdir(parents=True, exist_ok=True)
    return target


def setup_logging(log_path: Path | None = None) -> logging.Logger:
    """Configure rotating UTF-8 file logging and stdout console logging."""
    target_log = Path(log_path) if log_path is not None else LOG_PATH
    ensure_data_dirs(target_log.parent)

    logger = logging.getLogger("WhatsAppAutomation")
    logger.setLevel(logging.DEBUG)
    logger.propagate = False

    if logger.handlers:
        return logger

    formatter = logging.Formatter(
        "[%(asctime)s] %(levelname)-8s | %(threadName)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = RotatingFileHandler(
        target_log,
        maxBytes=5 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    console_stream = sys.stdout
    try:
        if hasattr(console_stream, "reconfigure"):
            console_stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    console_handler = logging.StreamHandler(console_stream)
    console_handler.setLevel(logging.INFO)
    console_handler.setFormatter(
        logging.Formatter("[%(asctime)s] %(levelname)-7s | %(message)s", "%H:%M:%S")
    )
    logger.addHandler(console_handler)

    return logger
