"""End-to-end tests against the demo library. No network, no real account."""

import csv
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from photocleaner.deleter import Deleter, DeleteError
from photocleaner.library import Filters, Library
from photocleaner.server import create_app
from photocleaner.sources import DemoSource

TOKEN = "test-token"
H = {"X-App-Token": TOKEN}


def wait_scan(lib: Library) -> None:
    for _ in range(200):
        if lib.scan_state == "done":
            return
        time.sleep(0.01)
    raise AssertionError("scan did not finish")


@pytest.fixture
def client(tmp_path: Path):
    app = create_app(token=TOKEN, home=tmp_path)
    c = TestClient(app)
    c.post("/api/demo", headers=H)
    wait_scan(app.state.app_state.library)
    return c, app.state.app_state, tmp_path


def wait_job(c):
    for _ in range(500):
        job = c.get("/api/state", headers=H).json()["job"]
        if job and job["state"] != "running":
            return job
        time.sleep(0.01)
    raise AssertionError("job did not finish")


def test_api_requires_token(tmp_path):
    c = TestClient(create_app(token=TOKEN, home=tmp_path))
    assert c.get("/api/state").status_code == 401
    assert c.get("/api/state", headers={"X-App-Token": "nope"}).status_code == 401
    assert c.get("/api/state", headers=H).status_code == 200


def test_rejects_foreign_host(tmp_path):
    c = TestClient(create_app(token=TOKEN, home=tmp_path))
    r = c.get("/api/state", headers={**H, "host": "evil.example"})
    assert r.status_code == 403


def test_browse_filters_and_sort(client):
    c, st, _ = client
    all_items = c.get("/api/items", headers=H, params={"limit": 500}).json()
    assert all_items["total"] == 630
    vids = c.get("/api/items", headers=H, params={"kind": "movie"}).json()
    assert vids["total"] > 0
    assert all(i["kind"] == "movie" for i in vids["items"])
    big = c.get("/api/items", headers=H, params={"sort": "size_desc", "limit": 10}).json()
    sizes = [i["size"] for i in big["items"]]
    assert sizes == sorted(sizes, reverse=True)
    yr = c.get("/api/items", headers=H, params={"date_from": "2020-01-01",
                                                  "date_to": "2020-12-31"}).json()
    assert all(i["taken"].startswith("2020") for i in yr["items"])
    alb = c.get("/api/items", headers=H, params={"album": "Screenshots"}).json()
    assert all(i["ext"] == "png" for i in alb["items"])


def test_duplicates(client):
    c, st, _ = client
    d = c.get("/api/items", headers=H, params={"duplicates_only": "1", "limit": 500}).json()
    assert d["total"] >= 60
    extras = c.post("/api/select-duplicates", headers=H).json()["ids"]
    assert len(extras) == 30  # one extra copy for each of the 30 originals
    # One copy of every group must survive.
    groups = st.library.duplicate_groups()
    for ids in {tuple(v) for v in groups.values()}:
        assert any(i not in extras for i in ids)


def test_safe_mode_is_default_and_dry_run_changes_nothing(client):
    c, st, home = client
    assert c.get("/api/state", headers=H).json()["safe_mode"] is True
    ids = c.post("/api/select", headers=H, json={"filters": {"kind": "movie"}}).json()["ids"]
    plan = c.post("/api/delete/plan", headers=H, json={"ids": ids}).json()
    assert plan["dry_run"] is True
    assert plan["phrase"] == f"DELETE {len(ids)}"
    r = c.post("/api/delete/execute", headers=H,
               json={"plan_id": plan["plan_id"], "phrase": plan["phrase"]})
    assert r.status_code == 200
    job = wait_job(c)
    assert job["state"] == "done" and job["dry_run"]
    assert st.source.deleted == set()
    rows = list(csv.DictReader(open(job["log"])))
    assert len(rows) == len(ids)
    assert {r["result"] for r in rows} == {"would-delete"}


def test_wrong_phrase_blocks_delete(client):
    c, st, _ = client
    plan = c.post("/api/delete/plan", headers=H, json={"ids": ["demo-00001"]}).json()
    r = c.post("/api/delete/execute", headers=H,
               json={"plan_id": plan["plan_id"], "phrase": "delete 1"})
    assert r.status_code == 400
    # Plan stays valid after a typo.
    r = c.post("/api/delete/execute", headers=H,
               json={"plan_id": plan["plan_id"], "phrase": "DELETE 1"})
    assert r.status_code == 200


def test_plan_cannot_be_reused(client):
    c, st, _ = client
    plan = c.post("/api/delete/plan", headers=H, json={"ids": ["demo-00001"]}).json()
    c.post("/api/delete/execute", headers=H,
           json={"plan_id": plan["plan_id"], "phrase": plan["phrase"]})
    wait_job(c)
    r = c.post("/api/delete/execute", headers=H,
               json={"plan_id": plan["plan_id"], "phrase": plan["phrase"]})
    assert r.status_code == 400


def test_dry_run_switch_turns_off_and_on(client):
    c, st, _ = client
    r = c.post("/api/safe-mode", headers=H, json={"enabled": False})
    assert r.json()["safe_mode"] is False
    r = c.post("/api/safe-mode", headers=H, json={"enabled": True})
    assert r.json()["safe_mode"] is True


def test_not_in_any_album_filter(client):
    c, st, _ = client
    lib = st.library
    mine = set()
    for name in ("Vacation 2023", "Family", "Receipts"):
        mine |= lib.album_ids(name)
    ids = set(c.post("/api/select", headers=H,
                     json={"filters": {"album": "__no_album__"}}).json()["ids"])
    assert ids and not (ids & mine)
    assert len(ids) + len(mine) == len(lib.items)
    # Smart albums such as Favorites don't count as "in an album".
    fav_only = lib.album_ids("Favorites") - mine
    assert fav_only <= ids


def test_remembers_account_and_sign_out_forgets(tmp_path, monkeypatch):
    from photocleaner import server, sources

    class FakeSrc(sources.DemoSource):
        is_demo = False
        def __init__(self, session_dir):
            super().__init__()
        def login(self, a, p):
            return "ok"
        def resume(self, apple_id):
            return apple_id == "me@example.com"

    monkeypatch.setattr(server, "ICloudSource", FakeSrc)
    app = create_app(token=TOKEN, home=tmp_path)
    c = TestClient(app)
    st = app.state.app_state
    c.post("/api/login", headers=H, json={"apple_id": "me@example.com", "password": "pw"})
    assert st.remembered_account() == "me@example.com"
    assert "pw" not in (tmp_path / "account.json").read_text()

    # A new launch signs straight back in with the saved session.
    (tmp_path / "session").mkdir(exist_ok=True)
    app2 = create_app(token=TOKEN, home=tmp_path)
    st2 = app2.state.app_state
    st2.try_resume()
    assert st2.signed_in and st2.apple_id == "me@example.com"

    c2 = TestClient(app2)
    c2.post("/api/logout", headers=H)
    assert st2.remembered_account() is None
    assert not (tmp_path / "session").exists()


def test_real_delete_on_demo_library(client):
    c, st, _ = client
    c.post("/api/safe-mode", headers=H, json={"enabled": False})
    st.deleter.batch_pause = 0
    ids = c.post("/api/select", headers=H, json={"filters": {"kind": "screenshot"}}).json()["ids"]
    plan = c.post("/api/delete/plan", headers=H, json={"ids": ids}).json()
    assert plan["dry_run"] is False
    c.post("/api/delete/execute", headers=H,
           json={"plan_id": plan["plan_id"], "phrase": plan["phrase"]})
    job = wait_job(c)
    assert job["state"] == "done" and job["done"] == len(ids) and job["failed"] == 0
    assert st.source.deleted == set(ids)
    left = c.get("/api/items", headers=H, params={"kind": "screenshot"}).json()
    assert left["total"] == 0


def test_safe_mode_resets_on_new_sign_in(client):
    c, st, _ = client
    c.post("/api/safe-mode", headers=H, json={"enabled": False})
    c.post("/api/logout", headers=H)
    c.post("/api/demo", headers=H)
    assert c.get("/api/state", headers=H).json()["safe_mode"] is True


def test_failures_are_logged_not_fatal(tmp_path):
    class Flaky(DemoSource):
        def delete(self, item_id):
            if item_id.endswith("3"):
                raise RuntimeError("Apple said no")
            return super().delete(item_id)

    lib = Library(Flaky(count=40))
    lib.start_scan()
    wait_scan(lib)
    d = Deleter(lib, tmp_path, batch_pause=0)
    d.safe_mode = False
    ids = list(lib.items)[:20]
    plan = d.plan(ids)
    d.execute(plan["plan_id"], plan["phrase"])
    for _ in range(300):
        if d.status()["state"] != "running":
            break
        time.sleep(0.01)
    s = d.status()
    assert s["state"] == "done"
    assert s["failed"] == sum(1 for i in ids if i.endswith("3"))


def test_empty_plan_rejected(tmp_path):
    lib = Library(DemoSource(count=5))
    lib.start_scan()
    wait_scan(lib)
    with pytest.raises(DeleteError):
        Deleter(lib, tmp_path).plan(["not-a-real-id"])


def test_filters_from_query():
    f = Filters.from_query({"kind": "movie", "min_mb": "5", "ext": ".MOV",
                            "duplicates_only": "1"})
    assert f.kind == "movie" and f.min_mb == 5 and f.ext == "mov" and f.duplicates_only


def test_thumbnail_and_index(client):
    c, st, _ = client
    assert c.get("/").status_code == 200
    r = c.get("/api/thumb/demo-00001", params={"t": TOKEN})
    assert r.status_code == 200 and r.headers["content-type"].startswith("image/")


def test_saved_copy_shows_instantly_then_refreshes(tmp_path):
    cache = tmp_path / "lib.json"
    src = DemoSource(count=50)
    lib = Library(src, cache)
    lib.start_scan()
    wait_scan(lib)
    assert cache.exists()
    n = len(lib.items)

    # Next launch: the saved copy is there before iCloud answers.
    import threading
    gate = threading.Event()

    class Slow(DemoSource):
        def iter_items(self):
            gate.wait(5)
            yield from super().iter_items()

    src2 = Slow(count=50)
    lib2 = Library(src2, cache)
    lib2.start_scan()
    assert len(lib2.items) == n and lib2.status()["from_cache"]
    gone = next(iter(lib2.items))
    lib2.forget(gone)  # deleted while refreshing
    gate.set()
    wait_scan(lib2)
    assert not lib2.from_cache
    assert gone not in lib2.items and len(lib2.items) == n - 1


def test_preview_endpoint_serves_and_caches(client):
    client, _, _ = client
    items = client.get("/api/items", headers=H, params={"limit": 1}).json()["items"]
    r = client.get(f"/api/preview/{items[0]['id']}", headers=H)
    assert r.status_code == 200 and r.content
    again = client.get(f"/api/preview/{items[0]['id']}", headers={**H, "Range": "bytes=0-9"})
    assert again.status_code == 206 and len(again.content) == 10  # videos need byte ranges
    assert client.get("/api/preview/nope", headers=H).status_code == 404
