"""Local web server. Only listens on 127.0.0.1 and requires a per-launch token."""

from __future__ import annotations

import hashlib
import json
import logging
import logging.handlers
import os
import secrets
import shutil
import time
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

import threading

from .ai import (LOCAL_MODEL, AIIndex, KeyStore, available_models, claude_tagger,
                 default_model, demo_tagger, vision_tagger)
from .deleter import Deleter, DeleteError
from .updater import Updater, cleanup_previous
from .library import Filters, Library
from .sources import DemoSource, ICloudSource, SourceError, thumb_cache_key

LOG = logging.getLogger("photocleaner")

MEDIA_TYPES = {"jpg": "image/jpeg", "png": "image/png", "gif": "image/gif", "heic": "image/heic",
               "svg": "image/svg+xml", "mp4": "video/mp4", "mov": "video/quicktime", "bin": "application/octet-stream"}


def _sniff_ext(data: bytes) -> str:
    """File type from the first bytes (iCloud doesn't always say)."""
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:4] == b"GIF8":
        return "gif"
    if data.lstrip()[:4] in (b"<svg", b"<?xm"):
        return "svg"
    if data[4:8] == b"ftyp":
        brand = data[8:12]
        if brand in (b"heic", b"heix", b"mif1", b"msf1"):
            return "heic"
        if brand == b"qt  ":
            return "mov"
        return "mp4"
    return "bin"

STATIC = Path(__file__).parent / "static"
SAFE_MODE_OFF_PHRASE = "REAL DELETES"


def data_dir() -> Path:
    base = os.environ.get("PHOTO_CLEANER_HOME")
    path = Path(base) if base else Path.home() / ".icloud-photo-cleaner"
    path.mkdir(parents=True, exist_ok=True)
    return path


class AppState:
    def __init__(self, home: Path) -> None:
        self.home = home
        self.source: Any = None
        self.library: Library | None = None
        self.deleter: Deleter | None = None
        self.needs_2fa = False
        self.signed_in = False
        self.apple_id: str | None = None
        self.ai: AIIndex | None = None
        self.album_job: dict[str, Any] | None = None
        self.rename_job: dict[str, Any] | None = None
        self.resuming = False

    # The Apple ID of the last account that signed in, so the app can sign
    # back in with Apple's saved session. The password is never stored.
    @property
    def _account_file(self) -> Path:
        return self.home / "account.json"

    def remembered_account(self) -> str | None:
        try:
            return json.loads(self._account_file.read_text()).get("apple_id") or None
        except (OSError, ValueError):
            return None

    def remember_account(self, apple_id: str) -> None:
        try:
            self._account_file.write_text(json.dumps({"apple_id": apple_id}))
            os.chmod(self._account_file, 0o600)
        except OSError:
            logging.getLogger("photocleaner").warning("Couldn't save account", exc_info=True)

    def forget_account(self) -> None:
        self._account_file.unlink(missing_ok=True)
        shutil.rmtree(self.home / "library", ignore_errors=True)
        shutil.rmtree(self.home / "session", ignore_errors=True)

    def attach(self, source: Any, account: str) -> None:
        self.source = source
        key = hashlib.sha1(account.encode()).hexdigest()[:12]
        cache = None if getattr(source, "is_demo", False) else self.home / "library" / f"{key}.json"
        self.library = Library(source, cache)
        self.deleter = Deleter(self.library, self.home / "logs")
        key = hashlib.sha1(account.encode()).hexdigest()[:12]
        def load_image(item_id: str) -> bytes | None:
            # Thumbnails already shown in the grid are on disk; only fetch the rest.
            # Same folder as the /api/thumb endpoint uses.
            if getattr(source, "is_demo", False):
                return source.image_bytes(item_id)
            thumbs = self.home / "thumbs" / hashlib.sha1(
                (self.apple_id or "").encode()).hexdigest()[:10]
            path = thumbs / thumb_cache_key(item_id)
            if path.exists():
                return path.read_bytes()
            data = source.image_bytes(item_id)
            if data:
                try:
                    thumbs.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(data)
                except OSError:
                    pass
            return data

        self.ai = AIIndex(self.library, self.home / "ai" / f"{key}.json", load_image)
        self.library.ai = self.ai

    def reset(self) -> None:
        keys, model = self.keys, self.model
        self.__init__(self.home)
        self.keys, self.model = keys, model

    def try_resume(self) -> None:
        """Runs once at launch: reuse Apple's saved session if it's still valid."""
        apple_id = self.remembered_account()
        session_dir = self.home / "session"
        if not apple_id or not session_dir.exists():
            return
        self.resuming = True
        try:
            src = ICloudSource(session_dir)
            if src.resume(apple_id):
                self.attach(src, apple_id.lower())
                self.apple_id = apple_id
                self.signed_in = True
                self.library.start_scan()
                logging.getLogger("photocleaner").info("Signed back in with the saved session")
        except Exception:  # noqa: BLE001
            logging.getLogger("photocleaner").warning("Resume failed", exc_info=True)
        finally:
            self.resuming = False


def setup_logging(home: Path) -> None:
    log = logging.getLogger()
    if any(getattr(h, "_photocleaner", False) for h in log.handlers):
        return
    handler = logging.handlers.RotatingFileHandler(
        home / "app.log", maxBytes=2_000_000, backupCount=2, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    handler._photocleaner = True  # type: ignore[attr-defined]
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    logging.getLogger("pyicloud").setLevel(logging.DEBUG)


def create_app(token: str | None = None, home: Path | None = None) -> FastAPI:
    token = token or secrets.token_urlsafe(24)
    st = AppState(home or data_dir())
    if home is None:
        setup_logging(st.home)
        threading.Thread(target=st.try_resume, daemon=True).start()
    st.keys = KeyStore(st.home)
    st.model = default_model()
    app = FastAPI(title="iCloud Photo Cleaner", docs_url=None, redoc_url=None)
    app.state.token = token
    updater = Updater()
    app.state.updater = updater
    if home is None:  # real launch, not tests
        cleanup_previous()
        threading.Thread(target=updater.check, daemon=True).start()
        threading.Thread(target=updater.check_every, args=(3 * 3600,), daemon=True).start()
    app.state.app_state = st

    @app.middleware("http")
    async def guard(request: Request, call_next):
        host = (request.headers.get("host") or "").split(":")[0]
        if host not in ("127.0.0.1", "localhost", "testserver"):
            return JSONResponse({"detail": "Forbidden host"}, status_code=403)
        if request.url.path.startswith("/api/"):
            sent = request.headers.get("x-app-token") or request.query_params.get("t")
            if not sent or not secrets.compare_digest(sent, token):
                return JSONResponse({"detail": "Bad token"}, status_code=401)
        return await call_next(request)

    def lib() -> Library:
        if not st.signed_in or st.library is None:
            raise HTTPException(401, "Sign in first.")
        return st.library

    def dele() -> Deleter:
        lib()
        assert st.deleter is not None
        return st.deleter

    @app.exception_handler(SourceError)
    async def _source_err(_: Request, exc: SourceError):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.exception_handler(DeleteError)
    async def _delete_err(_: Request, exc: DeleteError):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.exception_handler(Exception)
    async def _any_err(request: Request, exc: Exception):
        logging.getLogger("photocleaner").exception("Unhandled error on %s", request.url.path)
        return JSONResponse(
            {"detail": f"Something went wrong: {exc.__class__.__name__}: {exc}. "
                       f"Details are in {st.home / 'app.log'}"},
            status_code=500,
        )

    # ---- pages ---------------------------------------------------------
    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    # ---- session -------------------------------------------------------
    @app.get("/api/state")
    def state():
        return {
            "mode": None if st.source is None else ("demo" if st.source.is_demo else "icloud"),
            "signed_in": st.signed_in,
            "needs_2fa": st.needs_2fa,
            "apple_id": st.apple_id,
            "resuming": st.resuming,
            "remembered_id": st.remembered_account(),
            "safe_mode": st.deleter.safe_mode if st.deleter else True,
            "scan": st.library.status() if st.library else None,
            "job": st.deleter.status() if st.deleter else None,
            "log_dir": str(st.home / "logs"),
        }

    @app.post("/api/demo")
    def demo():
        st.reset()
        st.attach(DemoSource(), "demo")
        st.signed_in = True
        st.apple_id = "demo library"
        st.library.start_scan()
        return state()

    @app.post("/api/login")
    def login(body: dict = Body(...)):
        apple_id = (body.get("apple_id") or "").strip()
        password = body.get("password") or ""
        if not apple_id or not password:
            raise HTTPException(400, "Enter your Apple ID and password.")
        st.reset()
        src = ICloudSource(st.home / "session")
        result = src.login(apple_id, password)
        st.attach(src, apple_id.lower())
        st.apple_id = apple_id
        st.needs_2fa = result == "2fa"
        st.signed_in = result == "ok"
        if st.signed_in:
            st.remember_account(apple_id)
            st.library.start_scan()
        return state()

    @app.post("/api/2fa")
    def two_factor(body: dict = Body(...)):
        if st.source is None:
            raise HTTPException(400, "Sign in first.")
        if not st.source.verify_2fa(str(body.get("code", ""))):
            raise HTTPException(400, "Apple said that code didn't work. Codes only work once, "
                                "so Apple is sending you a new one now. Wait for it and enter "
                                "the newest code, or click \"Text me a code instead\".")
        st.needs_2fa = False
        st.signed_in = True
        if st.apple_id and not st.source.is_demo:
            st.remember_account(st.apple_id)
        st.library.start_scan()
        return state()

    @app.post("/api/2fa/resend")
    def two_factor_resend(body: dict = Body(default={})):
        if st.source is None or not st.needs_2fa:
            raise HTTPException(400, "Sign in first.")
        how = st.source.resend_2fa(sms=bool(body.get("sms")))
        return {"sent": how}

    @app.post("/api/logout")
    def logout():
        if st.deleter:
            st.deleter.cancel()
        was_icloud = st.source is not None and not st.source.is_demo
        st.reset()
        if was_icloud:
            st.forget_account()  # Sign out really signs out: next launch asks again
        return state()

    # ---- browsing ------------------------------------------------------
    @app.post("/api/scan")
    def scan():
        lib().start_scan()
        return state()

    @app.get("/api/albums")
    def albums():
        lib()
        return {"albums": st.source.album_names()}

    @app.get("/api/items")
    def items(request: Request):
        q = dict(request.query_params)
        f = Filters.from_query(q)
        offset = max(0, int(q.get("offset", 0)))
        limit = min(500, max(1, int(q.get("limit", 200))))
        return lib().query(f, q.get("sort", "taken_desc"), offset, limit)

    @app.post("/api/select")
    def select(body: dict = Body(...)):
        return {"ids": lib().ids_matching(Filters.from_query(body.get("filters") or {}))}

    @app.post("/api/select-duplicates")
    def select_dups():
        return {"ids": lib().duplicate_extras()}

    @app.get("/api/thumb/{item_id}")
    def thumb(item_id: str):
        lib()
        cache = st.home / "thumbs" / hashlib.sha1(
            (st.apple_id or "").encode()).hexdigest()[:10]
        cache.mkdir(parents=True, exist_ok=True)
        path = cache / thumb_cache_key(item_id)
        if path.exists() and not st.source.is_demo:
            return Response(path.read_bytes(), media_type="image/jpeg",
                            headers={"Cache-Control": "private, max-age=86400"})
        got = st.source.thumbnail(item_id)
        if got is None:
            raise HTTPException(404, "No thumbnail")
        data, ctype = got
        if not st.source.is_demo:
            path.write_bytes(data)
        return Response(data, media_type=ctype,
                        headers={"Cache-Control": "private, max-age=86400"})

    # ---- preview (bigger photo, playable video) --------------------------
    previews = st.home / "previews"
    shutil.rmtree(previews, ignore_errors=True)  # only kept while the app runs
    preview_locks: dict[str, threading.Lock] = {}

    @app.get("/api/preview/{item_id}")
    def preview(item_id: str):
        lib()
        key = hashlib.sha1(f"{st.apple_id}:{item_id}".encode()).hexdigest()[:20]
        lock = preview_locks.setdefault(key, threading.Lock())
        with lock:  # a video asks several times (byte ranges); download once
            found = list(previews.glob(key + ".*")) if previews.exists() else []
            if found:
                path = found[0]
            else:
                data = st.source.preview(item_id)
                if not data:
                    raise HTTPException(404, "No preview")
                previews.mkdir(parents=True, exist_ok=True)
                path = previews / f"{key}.{_sniff_ext(data)}"
                tmp = path.with_suffix(".part")
                tmp.write_bytes(data)
                tmp.replace(path)
        return FileResponse(path, media_type=MEDIA_TYPES.get(path.suffix[1:], "application/octet-stream"),
                            headers={"Cache-Control": "private, max-age=3600"})

    # ---- deleting ------------------------------------------------------
    @app.post("/api/safe-mode")
    def safe_mode(body: dict = Body(...)):
        d = dele()
        # The switch in the app asks "are you sure?" before turning dry run off;
        # every real delete still has its own review screen and typed phrase.
        d.safe_mode = bool(body.get("enabled", True))
        return state()

    @app.post("/api/delete/plan")
    def delete_plan(body: dict = Body(...)):
        ids = body.get("ids") or []
        if not isinstance(ids, list):
            raise HTTPException(400, "ids must be a list")
        return dele().plan([str(i) for i in ids])

    @app.post("/api/delete/execute")
    def delete_execute(body: dict = Body(...)):
        return dele().execute(str(body.get("plan_id", "")), str(body.get("phrase", "")))

    @app.post("/api/delete/cancel")
    def delete_cancel():
        dele().cancel()
        return state()

    # ---- updates -------------------------------------------------------
    @app.get("/api/update")
    def update_state():
        return updater.state

    @app.post("/api/update/check")
    def update_check():
        return updater.check_now()

    @app.post("/api/update/install")
    def update_install():
        try:
            return updater.install()
        except RuntimeError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/api/open-release")
    def open_release():
        import webbrowser
        url = updater.state.get("url") or ""
        if url.startswith("https://github.com/TheSkelly/icloud-photo-cleaner/"):
            webbrowser.open(url)
        return {"ok": True}

    # ---- albums --------------------------------------------------------
    @app.get("/api/albums/report")
    def album_report():
        return lib().album_report()

    @app.post("/api/albums/create")
    def album_create(body: dict = Body(...)):
        lib()
        name = (body.get("name") or "").strip()
        if not name or len(name) > 100:
            raise HTTPException(400, "Give the album a name (up to 100 characters).")
        st.source.create_album(name)
        st.library._album_cache.pop(name, None)  # new and empty: nothing else changes
        return {"albums": st.source.album_names(), "created": name}

    @app.post("/api/albums/add")
    def album_add(body: dict = Body(...)):
        library = lib()
        name = (body.get("album") or "").strip()
        ids = [str(i) for i in (body.get("ids") or []) if str(i) in library.items]
        if not name or not ids:
            raise HTTPException(400, "Pick an album and some photos.")
        if st.album_job and st.album_job["state"] == "running":
            raise HTTPException(400, "Already adding photos to an album.")
        job = {"state": "running", "album": name, "total": len(ids), "done": 0,
               "failed": 0, "error": None}
        st.album_job = job

        def run():
            try:
                existing = library.album_ids(name) if name in st.source.album_names() else set()
                added: list[str] = []
                for item_id in ids:
                    if item_id in existing:
                        added.append(item_id)
                    else:
                        try:
                            if st.source.add_to_album(name, item_id):
                                added.append(item_id)
                            else:
                                job["failed"] += 1
                        except Exception:  # noqa: BLE001
                            job["failed"] += 1
                    job["done"] += 1
                    if len(added) % 25 == 0:
                        library.mark_added(name, added)
                library.mark_added(name, added)
                job["state"] = "done"
            except Exception as exc:  # noqa: BLE001
                job["state"] = "error"
                job["error"] = str(exc)

        threading.Thread(target=run, daemon=True).start()
        return job

    @app.get("/api/albums/job")
    def album_job():
        return {"job": st.album_job}

    # ---- rename albums by date ------------------------------------------
    from .renamer import DEFAULT_FORMAT, FORMATS

    def rename_log_dir() -> Path:
        return st.home / "logs" / "renames"

    @app.get("/api/albums/rename/plan")
    def rename_plan(fmt: str = DEFAULT_FORMAT, range: int = 0):  # noqa: A002
        library = lib()
        if fmt not in FORMATS:
            raise HTTPException(400, "Unknown date style")
        last = sorted(rename_log_dir().glob("*.json")) if not st.source.is_demo else []
        return {"rows": library.rename_plan(fmt, bool(range)), "formats": FORMATS,
                "can_undo": bool(last) or bool(getattr(st, "demo_rename_log", None))}

    def start_rename(changes: list[dict[str, str]], undo: bool) -> dict[str, Any]:
        library = lib()
        if st.rename_job and st.rename_job["state"] == "running":
            raise HTTPException(400, "Already renaming albums.")
        job = {"state": "running", "total": len(changes), "done": 0, "failed": 0,
               "error": None, "undo": undo, "errors": []}
        st.rename_job = job
        log_path = None
        if not undo and not st.source.is_demo:
            rename_log_dir().mkdir(parents=True, exist_ok=True)
            log_path = rename_log_dir() / f"{time.strftime('%Y%m%d-%H%M%S')}.json"

        def run():
            done: list[dict[str, str]] = []
            try:
                for ch in changes:
                    try:
                        st.source.rename_album(ch["id"], ch["new"])
                        library.album_renamed(ch["old"], ch["new"])
                        done.append(ch)
                        if log_path:  # written as we go, so Undo works even after a crash
                            log_path.write_text(json.dumps(done, indent=1))
                    except Exception as exc:  # noqa: BLE001
                        LOG.warning("Rename %r failed", ch.get("old"), exc_info=True)
                        job["failed"] += 1
                        job["errors"].append(f"{ch.get('old')}: {exc}")
                    job["done"] += 1
                if st.source.is_demo and not undo:
                    st.demo_rename_log = done
                job["state"] = "done"
            except Exception as exc:  # noqa: BLE001
                job["state"] = "error"
                job["error"] = str(exc)

        threading.Thread(target=run, daemon=True).start()
        return job

    @app.post("/api/albums/rename")
    def rename_albums(body: dict = Body(...)):
        library = lib()
        fmt = body.get("fmt") or DEFAULT_FORMAT
        if fmt not in FORMATS:
            raise HTTPException(400, "Unknown date style")
        wanted = set(body.get("ids") or [])
        # Names are worked out again here, not taken from the page.
        rows = library.rename_plan(fmt, bool(body.get("range", False)))
        changes = [{"id": r["id"], "old": r["old"], "new": r["new"]}
                   for r in rows if r["id"] in wanted and not r.get("skip")]
        if not changes:
            raise HTTPException(400, "Nothing to rename.")
        return start_rename(changes, undo=False)

    @app.post("/api/albums/rename/undo")
    def rename_undo():
        lib()
        if st.source.is_demo:
            last = getattr(st, "demo_rename_log", None) or []
            st.demo_rename_log = None
        else:
            logs = sorted(rename_log_dir().glob("*.json"))
            if not logs:
                raise HTTPException(400, "Nothing to undo.")
            last = json.loads(logs[-1].read_text())
            logs[-1].rename(logs[-1].with_suffix(".undone"))
        if not last:
            raise HTTPException(400, "Nothing to undo.")
        back = [{"id": c["id"], "old": c["new"], "new": c["old"]} for c in reversed(last)]
        return start_rename(back, undo=True)

    @app.get("/api/albums/rename/job")
    def rename_job():
        return {"job": st.rename_job}

    # ---- AI search -----------------------------------------------------
    def ai_state():
        lib()
        return {
            "has_key": st.source.is_demo or bool(st.keys.get()),
            "local": st.model == LOCAL_MODEL,
            "demo": st.source.is_demo,
            "model": st.model,
            "models": [{"id": k, "label": v[0]} for k, v in available_models().items()],
            **st.ai.status(),
        }

    @app.get("/api/ai")
    def ai_get():
        return ai_state()

    @app.post("/api/ai/key")
    def ai_key(body: dict = Body(...)):
        key = (body.get("key") or "").strip()
        if key and not key.startswith("sk-ant-"):
            raise HTTPException(400, "That doesn't look like an Anthropic API key (it starts with sk-ant-).")
        st.keys.set(key or None)
        return ai_state()

    @app.post("/api/ai/model")
    def ai_model(body: dict = Body(...)):
        model = body.get("model")
        if model not in available_models():
            raise HTTPException(400, "Unknown model")
        st.model = model
        return ai_state()

    @app.post("/api/ai/estimate")
    def ai_estimate(body: dict = Body(...)):
        library = lib()
        f = Filters.from_query({**(body.get("filters") or {}), "ai": ""})
        todo = st.ai.pending(library.ids_matching(f), videos=st.model == LOCAL_MODEL)
        return {"count": len(todo), "cost": round(st.ai.estimate(len(todo), st.model), 2),
                "model": st.model, "label": available_models()[st.model][0],
                "local": st.model == LOCAL_MODEL}

    @app.post("/api/ai/analyze")
    def ai_analyze(body: dict = Body(...)):
        library = lib()
        f = Filters.from_query({**(body.get("filters") or {}), "ai": ""})
        ids = library.ids_matching(f)
        if st.source.is_demo:
            tagger = demo_tagger
        elif st.model == LOCAL_MODEL:
            tagger = vision_tagger()
        else:
            key = st.keys.get()
            if not key:
                raise HTTPException(400, "Add your Anthropic API key first.")
            tagger = claude_tagger(key, st.model)
        try:
            st.ai.start(ids, tagger, st.model)
        except RuntimeError as exc:
            raise HTTPException(400, str(exc)) from exc
        return ai_state()

    @app.post("/api/ai/cancel")
    def ai_cancel():
        lib()
        st.ai.cancel()
        return ai_state()

    return app
