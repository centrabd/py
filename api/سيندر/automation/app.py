"""Main entry point for WhatsApp Automation Sender & Web Dashboard."""

from __future__ import annotations

import argparse
import atexit
import signal
import sys
import threading
import webbrowser

import requests

from config import (
    APP_NAME,
    APP_VERSION,
    DATA_DIR,
    DEFAULT_HOST,
    DEFAULT_PORT,
    setup_logging,
)
from database import Database
from sheets_client import GoogleSheetClient
from web_dashboard import create_app
from worker import AutomationWorker


def is_already_running(host: str, port: int) -> bool:
    try:
        res = requests.get(f"http://{host}:{port}/api/status", timeout=1.5)
        return res.status_code == 200
    except Exception:
        return False


def main() -> None:
    parser = argparse.ArgumentParser(description=f"{APP_NAME} v{APP_VERSION}")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument(
        "--visible",
        action="store_true",
        help="Force visible Chromium window on startup (useful for QR scan)",
    )
    parser.add_argument(
        "--open-browser",
        action="store_true",
        help="Open the local web dashboard automatically",
    )
    parser.add_argument(
        "--no-worker",
        action="store_true",
        help="Start web dashboard without Playwright worker",
    )
    args = parser.parse_args()

    logger = setup_logging()
    dashboard_url = f"http://{args.host}:{args.port}/"

    if is_already_running(args.host, args.port):
        logger.info("Service is already running at %s", dashboard_url)
        if args.open_browser:
            webbrowser.open(dashboard_url)
        sys.exit(0)

    logger.info("Starting %s v%s (data_dir=%s)", APP_NAME, APP_VERSION, DATA_DIR)

    db = Database()
    cfg = db.get_settings()
    sheets = GoogleSheetClient(url=str(cfg["web_app_url"]))

    worker: AutomationWorker | None = None
    if not args.no_worker:
        forced_headless = False if args.visible else None
        worker = AutomationWorker(db=db, sheets=sheets, forced_headless=forced_headless)
        worker.start()

    def _shutdown() -> None:
        if worker is not None:
            worker.stop(timeout=8.0)
        db.close()

    atexit.register(_shutdown)

    def _handle_signal(signum, frame) -> None:
        logger.info("Received signal %s, shutting down...", signum)
        _shutdown()
        sys.exit(0)

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _handle_signal)
        except Exception:
            pass

    app = create_app(db=db, sheets=sheets, worker=worker)

    if args.open_browser:
        threading.Timer(1.2, lambda: webbrowser.open(dashboard_url)).start()

    logger.info("Dashboard ready at %s", dashboard_url)
    app.run(
        host=args.host,
        port=args.port,
        debug=False,
        use_reloader=False,
        threaded=True,
    )


if __name__ == "__main__":
    main()
