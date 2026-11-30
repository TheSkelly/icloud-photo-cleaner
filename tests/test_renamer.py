import time
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from photocleaner.renamer import date_label, new_name, strip_dates
from photocleaner.server import create_app

H = {"X-App-Token": "t"}


@pytest.mark.parametrize("old,base", [
    ("Vacation 2022", "Vacation"),
    ("Dec 2021 Ski Trip", "Ski Trip"),
    ("Beach 03/2022", "Beach"),
    ("2019-2020 School Year", "School Year"),
    ("Summer '22", "Summer"),
    ("Christmas (2021)", "Christmas"),
    ("Wedding - June 14, 2019", "Wedding"),
    ("Trip 2022-03-14", "Trip"),
    ("Dec 2021 - Jan 2022 Europe", "Europe"),
    ("Photos_2020_06", "Photos"),
    ("Jun-Jul 2023 road trip", "road trip"),
    ("Grad 5/2018", "Grad"),
    ("Family", "Family"),
    ("March Madness", "March Madness"),   # a month on its own is left alone
    ("Mayday Parade", "Mayday Parade"),
    ("Room 1203", "Room 1203"),            # not a year
])
def test_strip_dates(old, base):
    assert strip_dates(old) == base


def d(y, m, day=15):
    return datetime(y, m, day, 12, tzinfo=timezone.utc)


def test_labels():
    assert date_label([d(2022, 3), d(2022, 3, 20)]) == "MARCH 2022"
    # The earliest photo wins, no ranges, and stray early photos still count.
    assert date_label([d(2022, 5), d(2022, 3), d(2023, 1)]) == "MARCH 2022"
    assert date_label([d(2019, 1)] + [d(2023, 7)] * 30) == "JANUARY 2019"
    assert date_label([d(2022, 3), d(2022, 5)], "mm/yyyy") == "03/2022"
    assert date_label([d(2022, 3), d(2022, 5)], use_range=True) == "MARCH-MAY 2022"
    assert date_label([d(2022, 3), d(2022, 5)], "month yyyy", use_range=True) == "March-May 2022"
    assert date_label([d(2021, 12), d(2022, 1)], "mon yyyy", use_range=True) == "Dec 2021-Jan 2022"
    assert date_label([d(2022, 3)], "yyyy-mm") == "2022-03"
    assert date_label([]) is None
    assert new_name("Vacation 2019", [d(2022, 3)]) == "Vacation MARCH 2022"
    assert new_name("2021", [d(2021, 6)]) == "JUNE 2021"
    assert new_name("Trip MARCH 2026", [d(2026, 2)]) == "Trip FEBRUARY 2026"
    assert new_name("Trip 02\\2026", [d(2026, 2)]) == "Trip FEBRUARY 2026"


def test_rename_preview_rename_and_undo(tmp_path):
    client = TestClient(create_app(token="t", home=tmp_path))
    client.post("/api/demo", headers=H)
    for _ in range(300):
        if client.get("/api/state", headers=H).json()["scan"]["state"] == "done":
            break
        time.sleep(0.01)
    before = set(client.get("/api/albums", headers=H).json()["albums"])
    plan = client.get("/api/albums/rename/plan", headers=H, ).json()
    rows = {r["old"]: r for r in plan["rows"]}
    assert "Favorites" not in rows and "Screenshots" not in rows  # Apple's own albums aren't touched
    vac = rows["Vacation 2023"]
    assert vac["new"] in ("Vacation JULY 2023", "Vacation AUGUST 2023") and vac["stripped"]
    pick = [r["id"] for r in plan["rows"] if not r.get("skip")]
    job = client.post("/api/albums/rename", headers=H, json={"ids": pick}).json()
    for _ in range(300):
        job = client.get("/api/albums/rename/job", headers=H).json()["job"]
        if job["state"] != "running":
            break
        time.sleep(0.01)
    assert job["state"] == "done" and job["done"] == len(pick) and not job["failed"]
    after = set(client.get("/api/albums", headers=H).json()["albums"])
    assert vac["new"] in after and "Vacation 2023" not in after
    # The renamed album still shows its photos.
    n = client.get("/api/items", headers=H, params={"album": vac["new"]}).json()["total"]
    assert n == vac["photos"] > 0
    # Undo puts every old name back.
    client.post("/api/albums/rename/undo", headers=H)
    for _ in range(300):
        job = client.get("/api/albums/rename/job", headers=H).json()["job"]
        if job["state"] != "running":
            break
        time.sleep(0.01)
    assert set(client.get("/api/albums", headers=H).json()["albums"]) == before
    # Names are always worked out on the computer, never taken from the page.
    bad = client.post("/api/albums/rename", headers=H, json={"ids": ["nope"]})
    assert bad.status_code == 400
