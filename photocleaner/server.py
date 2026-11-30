"""Local web server. Only listens on 127.0.0.1 and requires a per-launch token."""

from __future__ import annotations

import hashlib
import os
import secrets
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from .deleter import Deleter, DeleteError
from .library import Filters, Library
from .sources import DemoSource, ICloudSource, SourceError, thumb_cache_key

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

    def attach(self, source: Any) -> None:
        self.source = source
        self.library = Library(source)
        self.deleter = Deleter(self.library, self.home / "logs")

    def reset(self) -> None:
        self.__init__(self.home)


def create_app(token: str | None = None, home: Path | None = None) -> FastAPI:
    token = token or secrets.token_urlsafe(24)
    st = AppState(home or data_dir())
    app = FastAPI(title="iCloud Photo Cleaner", docs_url=None, redoc_url=None)
    app.state.token = token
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
            "safe_mode": st.deleter.safe_mode if st.deleter else True,
            "scan": st.library.status() if st.library else None,
            "job": st.deleter.status() if st.deleter else None,
            "log_dir": str(st.home / "logs"),
        }

    @app.post("/api/demo")
    def demo():
        st.reset()
        st.attach(DemoSource())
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
        st.attach(src)
        st.apple_id = apple_id
        st.needs_2fa = result == "2fa"
        st.signed_in = result == "ok"
        if st.signed_in:
            st.library.start_scan()
        return state()

    @app.post("/api/2fa")
    def two_factor(body: dict = Body(...)):
        if st.source is None:
            raise HTTPException(400, "Sign in first.")
        if not st.source.verify_2fa(str(body.get("code", ""))):
            raise HTTPException(400, "That code didn't work. Try again.")
        st.needs_2fa = False
        st.signed_in = True
        st.library.start_scan()
        return state()

    @app.post("/api/logout")
    def logout():
        if st.deleter:
            st.deleter.cancel()
        st.reset()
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

    # ---- deleting ------------------------------------------------------
    @app.post("/api/safe-mode")
    def safe_mode(body: dict = Body(...)):
        d = dele()
        enabled = bool(body.get("enabled", True))
        if not enabled and (body.get("confirm") or "").strip() != SAFE_MODE_OFF_PHRASE:
            raise HTTPException(400, f'Type "{SAFE_MODE_OFF_PHRASE}" to turn off safe mode.')
        d.safe_mode = enabled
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

    return app
