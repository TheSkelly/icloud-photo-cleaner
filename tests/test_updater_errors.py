from pyicloud.exceptions import (
    PyiCloudConnectionException,
    PyiCloudFailedLoginException,
)

from photocleaner import updater as up
from photocleaner.sources import explain_icloud_error


def release(tag, names):
    return {"tag_name": tag, "html_url": "https://github.com/TheSkelly/icloud-photo-cleaner/releases/tag/" + tag,
            "assets": [{"name": n, "browser_download_url": "https://example/" + n} for n in names]}


def test_version_compare():
    assert up.parse_version("v0.10.0") > up.parse_version("0.9.9")
    assert up.parse_version("0.3.0") == up.parse_version("v0.3.0")


def test_check_newer(monkeypatch):
    monkeypatch.setattr(up, "__version__", "0.3.0")
    monkeypatch.setattr(up, "asset_name", lambda: "iCloud-Photo-Cleaner-mac-apple-silicon.dmg")
    monkeypatch.setattr(up, "can_self_update", lambda: True)
    u = up.Updater()
    st = u.check(fetch=lambda url: release("v0.4.0", ["iCloud-Photo-Cleaner-mac-apple-silicon.dmg"]))
    assert st["available"] and st["can_install"] and st["latest"] == "0.4.0"


def test_check_same_or_offline(monkeypatch):
    monkeypatch.setattr(up, "__version__", "0.3.0")
    u = up.Updater()
    assert not u.check(fetch=lambda url: release("v0.3.0", []))["available"]

    def boom(url):
        raise OSError("offline")
    assert not up.Updater().check(fetch=boom)["available"]


def test_install_refused_without_update():
    import pytest
    with pytest.raises(RuntimeError):
        up.Updater().install()


def test_error_messages():
    assert "rejected" in explain_icloud_error(PyiCloudFailedLoginException("bad"))
    assert "reach Apple" in explain_icloud_error(PyiCloudConnectionException("Request failed"))
    msg = explain_icloud_error(KeyError("salt"))
    assert "unexpected" in msg and "KeyError" in msg


def test_check_now_reports_newer_and_offline(monkeypatch):
    u = up.Updater()
    calls = []

    def fetch(url):
        calls.append(url)
        return {"tag_name": "v99.0.0", "html_url": "https://github.com/x", "assets": []}

    s = u.check_now(fetch)
    assert s["available"] and s["latest"] == "99.0.0" and s["checked_at"] and not s["check_error"]
    u.check_now(fetch)  # a second click right away shares the first answer
    assert len(calls) == 1

    def offline(url):
        raise OSError("no network")

    u2 = up.Updater()
    s2 = u2.check_now(offline)
    assert s2["check_error"] and not s2["available"]


def test_check_endpoint(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from photocleaner.server import create_app
    monkeypatch.setattr(up, "_fetch_json", lambda url: {"tag_name": "v0.0.1", "assets": []})
    client = TestClient(create_app(token="t", home=tmp_path))
    r = client.post("/api/update/check", headers={"X-App-Token": "t"}).json()
    assert r["available"] is False and r["latest"] == "0.0.1"
