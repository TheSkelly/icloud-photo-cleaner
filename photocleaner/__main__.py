"""Start the app: `python -m photocleaner`."""

from __future__ import annotations

import argparse
import socket
import threading
import webbrowser

import uvicorn

from .server import create_app


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main() -> None:
    parser = argparse.ArgumentParser(description="iCloud Photo Cleaner")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()

    port = args.port or free_port()
    app = create_app()
    url = f"http://127.0.0.1:{port}/#t={app.state.token}"
    print("\n  iCloud Photo Cleaner is running.")
    print(f"  Open this link if your browser didn't open: {url}")
    print("  Close this window to quit.\n", flush=True)
    if not args.no_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
