"""Albums and AI search, using the demo library and a stand-in for Claude."""

import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from photocleaner import ai as ai_mod
from photocleaner.server import create_app

TOKEN = "t"
H = {"X-App-Token": TOKEN}


@pytest.fixture
def c(tmp_path):
    app = create_app(token=TOKEN, home=tmp_path)
    client = TestClient(app)
    client.post("/api/demo", headers=H)
    lib = app.state.app_state.library
    for _ in range(200):
        if lib.scan_state == "done":
            break
        time.sleep(0.01)
    return client, app.state.app_state


def wait(fn):
    for _ in range(500):
        v = fn()
        if v and v["state"] != "running":
            return v
        time.sleep(0.01)
    raise AssertionError("timed out")


def test_create_album_and_add(c):
    client, st = c
    r = client.post("/api/albums/create", headers=H, json={"name": "Keepers"})
    assert "Keepers" in r.json()["albums"]
    ids = [f"demo-{i:05d}" for i in range(10)]
    client.post("/api/albums/add", headers=H, json={"album": "Keepers", "ids": ids})
    job = wait(lambda: client.get("/api/albums/job", headers=H).json()["job"])
    assert job["state"] == "done" and job["done"] == 10 and job["failed"] == 0
    got = client.get("/api/items", headers=H, params={"album": "Keepers"}).json()
    assert got["total"] == 10
    # Adding again is harmless and nothing is deleted.
    client.post("/api/albums/add", headers=H, json={"album": "Keepers", "ids": ids})
    wait(lambda: client.get("/api/albums/job", headers=H).json()["job"])
    assert client.get("/api/items", headers=H, params={"album": "Keepers"}).json()["total"] == 10
    assert st.source.deleted == set()


def test_album_needs_name(c):
    client, _ = c
    assert client.post("/api/albums/create", headers=H, json={"name": "  "}).status_code == 400


def test_ai_analyze_and_search_memes(c):
    client, st = c
    est = client.post("/api/ai/estimate", headers=H, json={"filters": {}}).json()
    assert est["count"] > 0
    client.post("/api/ai/analyze", headers=H, json={"filters": {}})
    wait(lambda: client.get("/api/ai", headers=H).json()["job"])
    state = client.get("/api/ai", headers=H).json()
    assert state["analyzed"] == state["images"]
    memes = client.get("/api/items", headers=H, params={"ai": "memes", "limit": 500}).json()
    tagged = {i for i, s in st.source._subjects.items() if s == "meme"}
    from photocleaner.sources import looks_saved_from_app
    saved = {i.id for i in st.library.items.values() if looks_saved_from_app(i)}
    truth = tagged | saved
    assert memes["total"] == len(truth) > len(tagged) > 0
    assert {i["id"] for i in memes["items"]} == truth
    # Memes include videos saved from apps, not just analyzed pictures.
    vids = [i for i in memes["items"] if i["kind"] == "movie"]
    assert vids and all(i["saved"] and i["ext"] == "mp4" for i in vids)
    assert all("meme" in (i.get("tags") or []) or i["saved"] for i in memes["items"])
    # A camera video (MOV with a location) is never counted as a meme.
    assert not any(i["ext"] == "mov" for i in memes["items"])
    # Second estimate: nothing left to analyze.
    assert client.post("/api/ai/estimate", headers=H, json={"filters": {}}).json()["count"] == 0
    # Results persist across sign-in.
    client.post("/api/logout", headers=H)
    client.post("/api/demo", headers=H)
    time.sleep(0.2)
    again = client.get("/api/items", headers=H, params={"ai": "meme"}).json()
    assert again["total"] == len(truth)


def test_ai_combined_with_filters_and_select_all(c):
    client, st = c
    client.post("/api/ai/analyze", headers=H, json={"filters": {}})
    wait(lambda: client.get("/api/ai", headers=H).json()["job"])
    ids = client.post("/api/select", headers=H,
                      json={"filters": {"ai": "dogs", "date_from": "2020-01-01"}}).json()["ids"]
    for i in ids:
        assert st.source._subjects[i] == "dog"
        assert st.library.items[i].taken.year >= 2020


def test_real_account_needs_key(tmp_path, monkeypatch):
    app = create_app(token=TOKEN, home=tmp_path)
    client = TestClient(app)
    client.post("/api/demo", headers=H)
    st = app.state.app_state
    st.source.is_demo = False  # pretend it's a real account
    st.keys.get = lambda: None
    r = client.post("/api/ai/analyze", headers=H, json={"filters": {}})
    assert r.status_code == 400 and "API key" in r.json()["detail"]
    r = client.post("/api/ai/key", headers=H, json={"key": "not-a-key"})
    assert r.status_code == 400


def test_claude_tagger_request_shape(monkeypatch):
    calls = []

    class FakeMessages:
        def parse(self, **kw):
            calls.append(kw)
            return SimpleNamespace(
                stop_reason="end_turn",
                parsed_output=ai_mod.BatchTags(images=[
                    ai_mod.ImageTags(image=2, caption="A funny cat meme", tags=["Meme", "cat"]),
                    ai_mod.ImageTags(image=1, caption="A receipt", tags=["receipt"]),
                ]),
            )

    class FakeClient:
        def __init__(self, **kw):
            self.messages = FakeMessages()

    import anthropic
    monkeypatch.setattr(anthropic, "Anthropic", FakeClient)
    tag = ai_mod.claude_tagger("sk-ant-x", "claude-opus-5-5")
    out = tag([b"\xff\xd8jpeg1", b"\x89PNGpng2"])
    assert out == [{"caption": "A receipt", "tags": ["receipt"]},
                   {"caption": "A funny cat meme", "tags": ["cat", "meme"]}]
    kw = calls[0]
    assert kw["model"] == "claude-opus-5-5"
    assert kw["output_format"] is ai_mod.BatchTags
    imgs = [b for b in kw["messages"][0]["content"] if b["type"] == "image"]
    assert [i["source"]["media_type"] for i in imgs] == ["image/jpeg", "image/png"]


def test_claude_refusal_marks_not_analyzed(monkeypatch):
    class FakeClient:
        def __init__(self, **kw):
            self.messages = SimpleNamespace(
                parse=lambda **k: SimpleNamespace(stop_reason="refusal", parsed_output=None))

    import anthropic
    monkeypatch.setattr(anthropic, "Anthropic", FakeClient)
    out = ai_mod.claude_tagger("k", "claude-haiku-5-5")([b"a", b"b"])
    assert all(o["tags"] == ["not-analyzed"] for o in out)


def test_singular():
    assert ai_mod.singular("memes") == "meme"
    assert ai_mod.singular("puppies") == "puppy"
    assert ai_mod.singular("glass") == "glass"
    assert ai_mod.singular("dogs") == "dog"


def test_added_photos_leave_not_in_any_album_without_rescan(tmp_path):
    from fastapi.testclient import TestClient
    from photocleaner.server import create_app
    import time
    app = create_app(token="t", home=tmp_path)
    c = TestClient(app); H = {"X-App-Token": "t"}
    c.post("/api/demo", headers=H)
    lib = app.state.app_state.library
    for _ in range(200):
        if lib.scan_state == "done":
            break
        time.sleep(0.01)
    q = {"filters": {"album": "__no_album__"}}
    before = c.post("/api/select", headers=H, json=q).json()["ids"]
    pick = before[:5]
    calls = []
    real = app.state.app_state.source.all_album_item_ids
    app.state.app_state.source.all_album_item_ids = lambda: calls.append(1) or real()
    c.post("/api/albums/create", headers=H, json={"name": "Keepers"})
    c.post("/api/albums/add", headers=H, json={"album": "Keepers", "ids": pick})
    for _ in range(200):
        if c.get("/api/albums/job", headers=H).json()["job"]["state"] != "running":
            break
        time.sleep(0.01)
    after = c.post("/api/select", headers=H, json=q).json()["ids"]
    assert len(after) == len(before) - 5 and not set(pick) & set(after)
    assert not calls  # no full album reload needed


def test_album_holding_whole_library_is_ignored_and_reported():
    from photocleaner.library import Library, Filters
    from photocleaner.sources import DemoSource
    import time
    src = DemoSource(count=400)
    lib = Library(src)
    lib.start_scan()
    for _ in range(300):
        if lib.scan_state == "done":
            break
        time.sleep(0.01)
    # e.g. a Smart Album that iCloud reports as holding everything
    src._albums["Everything"] = set(lib.items)
    lib.albums_changed()  # (the background album check may have run already)
    rep = lib.album_report()
    row = next(r for r in rep["albums"] if r["name"] == "Everything")
    assert row["skipped"]
    shown = lib.filter(Filters(album="__no_album__"))
    assert 0 < len(shown) < len(lib.items)
    assert rep["in_any"] + len(shown) == len(lib.items)


def until(cond, timeout=30.0):
    import threading
    pause = threading.Event()
    end = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < end, "timed out"
        pause.wait(0.01)


def _demo_index(tmp_path):
    from photocleaner.library import Library
    from photocleaner.sources import DemoSource
    lib = Library(DemoSource())
    lib.start_scan()
    until(lambda: lib.status()["state"] == "done")
    return lib, ai_mod.AIIndex(lib, tmp_path / "ai.json")


def test_analysis_runs_batches_side_by_side_and_retries_slowdowns(tmp_path, monkeypatch):
    import threading
    monkeypatch.setattr(ai_mod.time, "sleep", lambda s: None)  # skip backoff waits
    lib, index = _demo_index(tmp_path)

    class RateLimitError(Exception):
        status_code = 429

    lock, now, peak, calls = threading.Lock(), [0], [0], [0]

    def tagger(images):
        with lock:
            calls[0] += 1
            first = calls[0] == 1
            now[0] += 1
            peak[0] = max(peak[0], now[0])
        try:
            if first:
                raise RateLimitError("slow down")
            threading.Event().wait(0.05)
            return ai_mod.demo_tagger(images)
        finally:
            with lock:
                now[0] -= 1

    ids = list(lib.items)
    index.start(ids, tagger, "claude-haiku-5-5")
    until(lambda: index.job["state"] != "running")
    job = index.status()["job"]
    assert job["state"] == "done", job
    assert job["done"] == job["total"] > 0
    assert peak[0] > 1  # more than one request at a time
    assert len(index.tags) == job["total"] - job["failed"]
    # Saved to disk, so a new run (or relaunch) skips everything already done.
    again = ai_mod.AIIndex(lib, tmp_path / "ai.json")
    assert again.pending(ids) == index.pending(ids) == []


def test_bad_key_stops_analysis_right_away(tmp_path, monkeypatch):
    monkeypatch.setattr(ai_mod.time, "sleep", lambda s: None)  # skip backoff waits
    lib, index = _demo_index(tmp_path)

    class AuthenticationError(Exception):
        pass

    calls = []

    def tagger(images):
        calls.append(1)
        raise AuthenticationError("invalid x-api-key")

    index.start(list(lib.items), tagger, "claude-opus-5-5")
    until(lambda: index.job["state"] != "running")
    assert index.job["state"] == "error"
    assert len(calls) <= ai_mod.WORKERS + 1


def test_api_key_kept_in_private_file_and_keychain_read_at_most_once(tmp_path, monkeypatch):
    import sys
    import types
    reads = []
    fake = types.ModuleType("keyring")
    fake.get_password = lambda svc, user: reads.append(user) or "sk-ant-old"
    monkeypatch.setitem(sys.modules, "keyring", fake)

    ks = ai_mod.KeyStore(tmp_path)
    for _ in range(20):  # the app checks the key on every status poll
        assert ks.get() == "sk-ant-old"
    assert reads == ["anthropic_api_key"]  # moved over once
    assert (tmp_path / "anthropic_key").read_text() == "sk-ant-old"
    assert oct((tmp_path / "anthropic_key").stat().st_mode & 0o777) == "0o600"

    again = ai_mod.KeyStore(tmp_path)  # next launch
    assert again.get() == "sk-ant-old" and reads == ["anthropic_api_key"]
    again.set(None)
    assert ai_mod.KeyStore(tmp_path).get() is None and reads == ["anthropic_api_key"]
    ai_mod.KeyStore(tmp_path).set("sk-ant-new")
    assert ai_mod.KeyStore(tmp_path).get() == "sk-ant-new"


def test_resume_never_reads_the_keychain(monkeypatch):
    import pyicloud.base as base
    from photocleaner import sources
    monkeypatch.setattr(base, "get_password_from_keyring", lambda u: (_ for _ in ()).throw(AssertionError("keychain read")))
    sources._no_keychain()
    assert base.get_password_from_keyring("someone@example.com") is None


def test_saved_from_app_guess():
    from datetime import datetime, timezone
    from photocleaner.sources import PhotoItem, looks_saved_from_app as saved
    t = datetime(2024, 1, 1, tzinfo=timezone.utc)

    def it(name, w, h, kind="image", loc=None, sub=None):
        return PhotoItem(id=name, filename=name, size=1, taken=t, added=t, width=w, height=h,
                         kind=kind, has_location=loc, subtype=sub)
    assert saved(it("IMG_1.MP4", 720, 1280, "movie"))            # TikTok/Instagram video
    assert saved(it("IMG_2.JPG", 1080, 1350, loc=False))        # Instagram picture
    assert saved(it("IMG_3.PNG", 1080, 1080, loc=False, sub=0))  # saved PNG, not a screenshot
    assert saved(it("FB_IMG_123.jpg", 4000, 3000, loc=True))    # named by the app
    assert saved(it("IMG_4.GIF", 480, 270))
    assert not saved(it("IMG_5.HEIC", 4032, 3024, loc=False))   # camera photo
    assert not saved(it("IMG_6.JPG", 4032, 3024, loc=False))    # big camera JPG
    assert not saved(it("IMG_7.JPG", 1080, 1350, loc=None))     # unknown: don't guess
    assert not saved(it("IMG_8.MOV", 1920, 1080, "movie", loc=False))  # camera video
    assert not saved(it("IMG_9.PNG", 1179, 2556, loc=False, sub=3))    # screenshot
    assert not saved(it("IMG_10.JPG", 1080, 1350, loc=True))     # has a location


def test_local_tags_from_labels_and_text():
    out = ai_mod._local_tags([("canine", 0.9), ("grass", 0.5)], ["SUBTOTAL 12.00", "TAX 1.00", "TOTAL 13.00"])
    assert {"dog", "canine", "grass", "text", "receipt"} <= set(out["tags"])
    assert "SUBTOTAL" in out["text"] and out["caption"].startswith("canine, grass")
    idx = ai_mod.AIIndex.__new__(ai_mod.AIIndex)
    idx.tags = {"a": out, "b": ai_mod._local_tags([("sky", 0.8)], [])}
    assert set(idx.match("dog")) == {"a"} and set(idx.match("subtotal")) == {"a"}
    assert ai_mod.AIIndex.estimate(5000, ai_mod.LOCAL_MODEL) == 0.0
