"""Start the app: `python -m photocleaner`.

Opens in its own window (via pywebview) when available, otherwise in your
default web browser.
"""

from __future__ import annotations

import argparse
import os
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


def self_test() -> None:
    """Exercise the bundled dependencies that load data files at runtime."""
    import anthropic  # noqa: F401
    import fido2.rpid
    import keyring  # noqa: F401
    import pyicloud  # noqa: F401
    from pyicloud import PyiCloudService  # noqa: F401

    assert fido2.rpid.verify_rp_id("apple.com", "https://idmsa.apple.com")
    import certifi
    from pathlib import Path
    assert Path(certifi.where()).exists()
    from .server import STATIC
    assert (STATIC / "index.html").exists()
    # Real TLS handshakes the way pyicloud makes them (plain ssl, and requests).
    import socket
    import ssl
    ctx = ssl.create_default_context()
    with socket.create_connection(("idmsa.apple.com", 443), timeout=15) as raw:
        with ctx.wrap_socket(raw, server_hostname="idmsa.apple.com"):
            pass
    import requests
    requests.get("https://www.icloud.com/", timeout=15)
    import sys
    if sys.platform == "darwin":
        # The free on-device analysis must work in the built app.
        from .ai import vision_available, vision_tagger
        assert vision_available(), "Apple Vision framework not bundled"
        sample = os.environ.get("PHOTOCLEANER_VISION_IMAGE")
        if sample:
            out = vision_tagger()([Path(sample).read_bytes()])[0]
            print("vision:", out, flush=True)
            assert "hello" in out["text"].lower(), out
    print("self-test ok", flush=True)


def main() -> None:
    import sys
    # A windowed app (no console) has no stdout/stderr; some libraries call
    # sys.stdout.isatty() on import, so give them a harmless stand-in.
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    parser = argparse.ArgumentParser(description=TITLE)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--browser", action="store_true",
                        help="open in your web browser instead of an app window")
    parser.add_argument("--no-browser", action="store_true",
                        help="just run the server (for testing)")
    parser.add_argument("--self-test", action="store_true",
                        help="check the packaged app has everything it needs, then exit")
    args = parser.parse_args()
    if args.self_test:
        try:
            self_test()
        except Exception as exc:  # noqa: BLE001
            import sys
            import traceback
            if sys.stderr:
                traceback.print_exc()
            from pathlib import Path
            (Path.home() / "photocleaner-self-test-failed.txt").write_text(repr(exc))
            os._exit(1)
        os._exit(0)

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
