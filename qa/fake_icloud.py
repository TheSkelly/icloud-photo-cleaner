"""A stand-in for pyicloud that behaves like the real one closely enough to
drive the whole app (sign-in, 2FA, paging, albums, deletes) without Apple.

Used by qa/run_app.py for end-to-end checks. Never talks to the network.
"""

from __future__ import annotations

import json
import os
import random
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

CODE = "123456"
STATE: dict = {"photos": None, "albums": None, "page_calls": 0, "uncertain_once": True}
LOCK = threading.Lock()


class FakeAsset:
    def __init__(self, i: int, rng: random.Random):
        self.id = f"ASSET{i:05d}"
        self.master_id = f"MASTER{i:05d}"
        self.item_type = "movie" if i % 17 == 0 else "image"
        ext = "MOV" if self.item_type == "movie" else ("PNG" if i % 11 == 0 else "HEIC")
        self.filename = f"IMG_{i:04d}.{ext}"
        self.size = rng.randint(200_000, 9_000_000) * (20 if self.item_type == "movie" else 1)
        base = datetime(2019, 1, 1, tzinfo=timezone.utc)
        self.asset_date = base + timedelta(hours=i * 7)
        self.added_date = self.asset_date + timedelta(days=1)
        self.dimensions = (4032, 3024)
        self.is_live_photo = self.item_type == "image" and i % 3 == 0
        self.deleted = False

    def download(self, version):
        time.sleep(float(os.environ.get("QA_THUMB_DELAY", "0")))  # network time
        from PIL import Image
        import io
        img = Image.new("RGB", (64, 64), ((hash(self.id) >> 3) % 255, 120, 160))
        buf = io.BytesIO()
        img.save(buf, "JPEG")
        return buf.getvalue()

    def delete(self):
        self.deleted = True
        save()
        return True


class PhotoAlbum:
    def __init__(self, name, rid, members):
        self.name, self.id, self._members = name, rid, members

    @property
    def photos(self):
        # Real albums are read page by page from iCloud.
        time.sleep(float(os.environ.get("QA_ALBUM_DELAY", "0")) * (1 + len(self._members) // 100))
        for a in list(self._members):
            if not a.deleted:
                yield a

    def rename(self, value):
        STATE.setdefault("renamed", {})[self.id] = value
        self.name = value
        save()

    def add_photo(self, asset):
        if asset not in self._members:
            self._members.append(asset)
        save()
        return True


class SmartPhotoAlbum(PhotoAlbum):
    pass


class PhotoAlbumFolder(PhotoAlbum):
    pass


class AllAlbum(SmartPhotoAlbum):
    """Pages like Apple: up to page_size items from a start position."""

    def __len__(self):
        return sum(1 for a in self._members if not a.deleted)

    def _get_photos_at(self, index, direction, page_size):
        with LOCK:
            STATE["page_calls"] += 1
        time.sleep(float(os.environ.get("QA_PAGE_DELAY", "0.02")))  # network time
        live = [a for a in self._members if not a.deleted]
        return iter(live[index:index + page_size])

    def get(self, item_id):
        for a in self._members:
            if a.id == item_id and not a.deleted:
                return a
        return None


def build(n=2600, seed=7):
    rng = random.Random(seed)
    photos = [FakeAsset(i, rng) for i in range(n)]
    vacation = PhotoAlbum("Vacation 2022", "A1", photos[100:160])
    family = PhotoAlbum("Family", "A2", photos[400:420] + photos[2000:2010])
    nested = PhotoAlbum("Hikes", "A3", photos[700:705])  # inside a folder
    # A Mac "Smart Album" that iCloud reports as holding most of the library.
    smart_user = PhotoAlbum("Recent (smart)", "S1", photos[:])
    # An ordinary-looking album that iCloud reports as holding everything.
    odd = PhotoAlbum("Everything (odd)", "A9", photos[:])
    albums = [
        AllAlbum("Library", "Library", photos),
        SmartPhotoAlbum("Favorites", "Favorites", photos[::50]),
        SmartPhotoAlbum("Screenshots", "Screenshots", [p for p in photos if p.filename.endswith(".PNG")]),
        vacation, family, PhotoAlbumFolder("Trips", "F1", []), nested, smart_user, odd,
    ]
    STATE.update(photos=photos, albums=albums)
    saved = _state_file()
    if saved and saved.exists():
        data = json.loads(saved.read_text())
        by_id = {p.id: p for p in photos}
        for i in data.get("deleted", []):
            by_id[i].deleted = True
        for name, rid, ids in data.get("albums", []):
            albums.append(PhotoAlbum(name, rid, [by_id[i] for i in ids]))
        STATE["renamed"] = data.get("renamed", {})
        for a in albums:
            if a.id in STATE["renamed"]:
                a.name = STATE["renamed"][a.id]
        STATE["uncertain_once"] = False


def _state_file():
    f = os.environ.get("QA_ICLOUD_STATE")
    return Path(f) if f else None


BASE_IDS = {"A1", "A2", "A3", "S1", "A9"}


def save():
    f = _state_file()
    if not f:
        return
    f.write_text(json.dumps({
        "deleted": [p.id for p in STATE["photos"] if p.deleted],
        "albums": [[a.name, a.id, [p.id for p in a._members]] for a in STATE["albums"]
                   if type(a) is PhotoAlbum and a.id not in BASE_IDS],
        "renamed": STATE.get("renamed", {}),
    }))


class Photos:
    @property
    def all(self):
        return STATE["albums"][0]

    @property
    def albums(self):
        return list(STATE["albums"])

    def create_album(self, name):
        album = PhotoAlbum(name, f"N{len(STATE['albums'])}", [])
        STATE["albums"].append(album)
        save()
        if STATE["uncertain_once"]:
            # pyicloud sometimes can't confirm a create that did happen.
            STATE["uncertain_once"] = False
            raise RuntimeError("Album creation outcome is uncertain; refresh before retrying")
        return album

    def _get_root_library(self):
        types = {a.id: (3 if isinstance(a, PhotoAlbumFolder) else 6 if a.id.startswith("S") else 0)
                 for a in STATE["albums"] if not isinstance(a, SmartPhotoAlbum)}

        class Root:
            def _fetch_album_records(self_inner):
                return [{"recordName": k, "fields": {"albumType": {"value": v}}} for k, v in types.items()]

            def refresh_albums(self_inner):
                return None
        return Root()


class PyiCloudService:
    def __init__(self, apple_id, password=None, cookie_directory=None, **kw):
        self.apple_id = apple_id
        self.dir = Path(cookie_directory or ".")
        self.dir.mkdir(parents=True, exist_ok=True)
        marker = self.dir / "trusted.json"
        trusted = marker.exists() and json.loads(marker.read_text()).get("id") == apple_id
        if password is None and not trusted:
            raise RuntimeError("No password set")
        if password is not None and password != "pw":
            raise RuntimeError("Invalid email/password combination.")
        self.is_trusted_session = trusted
        self.requires_2fa = not trusted
        self.requires_2sa = False
        self.two_factor_delivery_method = "trusted_device"
        self._two_factor_code_requested = True
        self.photos = Photos()

    def request_2fa_code(self):
        return True

    def _trusted_phone_number(self):
        return object()

    def _request_sms_2fa_code(self):
        self.two_factor_delivery_method = "sms"
        return True

    def validate_2fa_code(self, code):
        if code != CODE:
            return False
        self.trust_session()
        return True

    def trust_session(self):
        self.is_trusted_session = True
        self.requires_2fa = False
        (self.dir / "trusted.json").write_text(json.dumps({"id": self.apple_id}))
        return True
