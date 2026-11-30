"""Start the app: `python -m photocleaner`.

Opens in its own window (via pywebview) when available, otherwise in your
default web browser.
"""

from __future__ import annotations

import argparse
import socket
import threading
import time
import urllib.request
import webbrowser

import uvicorn

from .server import create_app

TITLE = "iCloud Photo Cleaner"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_until_up(port: int, timeout: float = 20.0) -> None:
    end = time.time() + timeout
    while time.time() < end:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=1)
            return
        except Exception:  # noqa: BLE001
            time.sleep(0.1)


def main() -> None:
    parser = argparse.ArgumentParser(description=TITLE)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--browser", action="store_true",
                        help="open in your web browser instead of an app window")
    parser.add_argument("--no-browser", action="store_true",
                        help="just run the server (for testing)")
    args = parser.parse_args()

    port = args.port or free_port()
    app = create_app()
    url = f"http://127.0.0.1:{port}/#t={app.state.token}"
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                           log_level="warning"))

    webview = None
    if not (args.browser or args.no_browser):
        try:
            import webview  # pywebview
        except Exception:  # noqa: BLE001
            webview = None

    if webview is not None:
        # App window mode: closing the window quits the app.
        threading.Thread(target=server.run, daemon=True).start()
        wait_until_up(port)
        webview.create_window(TITLE, url, width=1320, height=880, min_size=(720, 520))
        webview.start()
        server.should_exit = True
        return

    print(f"\n  {TITLE} is running.")
    print(f"  Open this link if your browser didn't open: {url}")
    print("  Close this window to quit.\n", flush=True)
    if not args.no_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    server.run()


if __name__ == "__main__":
    main()
