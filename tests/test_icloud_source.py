"""Checks the iCloud adapter's wiring with a stand-in for pyicloud.

No network: PyiCloudService is replaced with a fake object.
"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pyicloud

from photocleaner.sources import ICloudSource


class FakeAsset:
    def __init__(self, i):
        self.id = f"a{i}"
        self.filename = f"IMG_{i}.HEIC"
        self.size = 1000 * i
        self.asset_date = datetime(2024, 1, 1, tzinfo=timezone.utc) + timedelta(days=i)
        self.added_date = self.asset_date
        self.dimensions = (4032, 3024)
        self.item_type = "image"
        self.is_live_photo = i % 2 == 0
        self.deleted = False

    def download(self, version):
        return b"jpeg" if version == "thumb" else None

    def delete(self):
        self.deleted = True
        return True


class PhotoAlbum:
    def __init__(self, name, id_, photos):
        self.name, self.id, self.photos = name, id_, photos


class SmartPhotoAlbum(PhotoAlbum):
    pass


class PhotoAlbumFolder(PhotoAlbum):
    pass


class FakeService:
    def __init__(self, apple_id, password, cookie_directory=None):
        assets = [FakeAsset(i) for i in range(3)]
        album = SmartPhotoAlbum("Favorites", "Favorites", assets[:1])
        self.album_list = [
            album,
            PhotoAlbum("Trip", "T1", assets[1:2]),
            PhotoAlbumFolder("Old stuff", "F1", []),
            # A Smart Album made in Photos on a Mac: a saved search, not a real album.
            PhotoAlbum("Everything recent", "S1", assets),
        ]
        self.assets = assets
        self.requires_2fa = True
        self.requires_2sa = False
        self.is_trusted_session = False
        self.code_requested = False
        self.photos = SimpleNamespace(
            all=SimpleNamespace(photos=assets),
            albums=self.album_list,
            _get_root_library=lambda: SimpleNamespace(
                _fetch_album_records=lambda: [
                    {"recordName": "T1", "fields": {"albumType": {"value": 0}}},
                    {"recordName": "F1", "fields": {"albumType": {"value": 3}}},
                    {"recordName": "S1", "fields": {"albumType": {"value": 6}}},
                ],
                refresh_albums=lambda: None,
            ),
        )

    def request_2fa_code(self):
        self.code_requested = True
        return True

    def validate_2fa_code(self, code):
        return code == "123456"

    def trust_session(self):
        self.is_trusted_session = True


def test_login_2fa_list_and_delete(monkeypatch, tmp_path):
    monkeypatch.setattr(pyicloud, "PyiCloudService", FakeService)
    src = ICloudSource(tmp_path)
    assert src.login("me@example.com", "pw") == "2fa"
    assert src.api.code_requested
    assert not src.verify_2fa("000000")
    assert src.verify_2fa("123456")
    items = list(src.iter_items())
    assert [i.id for i in items] == ["a0", "a1", "a2"]
    assert items[0].live and not items[1].live
    assert src.album_item_ids("Favorites") == {"a0"}
    assert src.thumbnail("a1") == (b"jpeg", "image/jpeg")
    assert src.delete("a2") is True
    assert src.api.assets[2].deleted and not src.api.assets[1].deleted


def test_2fa_code_with_spaces_and_fresh_code_after_failure(monkeypatch, tmp_path):
    import pyicloud
    monkeypatch.setattr(pyicloud, "PyiCloudService", FakeService)
    src = ICloudSource(tmp_path)
    src.login("me@example.com", "pw")
    src.api.code_requested = False
    assert not src.verify_2fa("000 000")
    assert src.api.code_requested  # a new code is requested after a wrong one
    assert src.verify_2fa(" 123 456 ")
    import pytest
    with pytest.raises(Exception):
        src.verify_2fa("12345")


def test_not_in_any_album_skips_smart_albums_and_folders(monkeypatch, tmp_path):
    monkeypatch.setattr(pyicloud, "PyiCloudService", FakeService)
    src = ICloudSource(tmp_path)
    src.login("me@example.com", "pw")
    src.verify_2fa("123456")
    assert src.all_album_item_ids() == {"a1"}
    names = src.album_names()
    assert "Trip" in names and "Old stuff" not in names and "Everything recent" not in names


def test_parallel_scan_gets_every_item_even_with_short_pages(tmp_path):
    class Album:
        def __init__(self, n):
            self.assets = [FakeAsset(i) for i in range(n)]
            self.calls = 0
        def __len__(self):
            return len(self.assets) - 7  # count is stale: 7 photos added since
        def _get_photos_at(self, index, direction, page_size):
            self.calls += 1
            # Apple sometimes returns a few less than asked for.
            take = page_size - 3 if index % 2 == 0 else page_size
            return iter(self.assets[index:index + take])

    album = Album(1234)
    src = ICloudSource(tmp_path)
    src.api = SimpleNamespace(photos=SimpleNamespace(all=album))
    ids = [i.id for i in src.iter_items()]
    assert len(ids) == len(set(ids)) == 1234
    assert album.calls > 1


def test_scan_falls_back_when_first_page_fails(tmp_path):
    class Album:
        def __init__(self):
            self.photos = [FakeAsset(i) for i in range(5)]
        def __len__(self):
            return 5
        def _get_photos_at(self, *a):
            raise RuntimeError("nope")

    src = ICloudSource(tmp_path)
    src.api = SimpleNamespace(photos=SimpleNamespace(all=Album()))
    assert len(list(src.iter_items())) == 5
