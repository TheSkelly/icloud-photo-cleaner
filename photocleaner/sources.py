"""Photo sources: the real iCloud account and a fake demo library for testing.

Every source exposes the same small surface so the rest of the app never
needs to know whether it is talking to Apple or to the demo data:

    login(apple_id, password) -> "ok" | "2fa"
    verify_2fa(code) -> bool
    iter_items() -> yields PhotoItem
    album_names() -> list[str]
    album_item_ids(name) -> set[str]
    thumbnail(item_id) -> (bytes, content_type) | None
    delete(item_id) -> bool   (moves the item to Recently Deleted)
"""

from __future__ import annotations

import logging
import random
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

LOG = logging.getLogger(__name__)

# Smart albums offered as quick filters. "Recently Deleted" and "Hidden" are
# deliberately left out: we never want to show or act on those here.
SMART_ALBUMS = [
    "Favorites",
    "Screenshots",
    "Videos",
    "Live",
    "Panoramas",
    "Bursts",
    "Slo-mo",
    "Time-lapse",
]


@dataclass
class PhotoItem:
    id: str
    filename: str
    size: int
    taken: datetime
    added: datetime
    width: int | None
    height: int | None
    kind: str  # "image" or "movie"
    live: bool = False
    raw: Any = field(default=None, repr=False, compare=False)
    master_id: str | None = field(default=None, repr=False, compare=False)
    # From iCloud's record: whether it has a location, and Apple's subtype
    # (3 = screenshot). None when unknown (older saved copy, demo).
    has_location: bool | None = field(default=None, compare=False)
    subtype: int | None = field(default=None, compare=False)

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "filename": self.filename,
            "size": self.size,
            "taken": self.taken.isoformat(),
            "added": self.added.isoformat(),
            "width": self.width,
            "height": self.height,
            "kind": self.kind,
            "live": self.live,
            "ext": Path(self.filename).suffix.lower().lstrip("."),
            "saved": looks_saved_from_app(self),
        }


class _FallBack(Exception):
    """The fast scan can't run here; use the plain one."""


class SourceError(Exception):
    """A problem the user should see in plain words."""


def explain_icloud_error(exc: Exception) -> str:
    """Turn a pyicloud exception into something a person can act on."""
    name = exc.__class__.__name__
    detail = str(exc).strip()
    messages = {
        "PyiCloudAccountLockedException":
            "Apple says this Apple ID is locked. Unlock it at iforgot.apple.com, then try again.",
        "PyiCloudFailedLoginException":
            "Apple rejected the sign-in. Check your Apple ID and password. "
            "Use your normal Apple ID password, not an app-specific password.",
        "PyiCloudServiceNotActivatedException":
            "iCloud web access is off for this account. If Advanced Data Protection is on, "
            "turn on 'Access iCloud Data on the Web' on your iPhone (Settings > your name > iCloud).",
        "PyiCloudPCSTimeoutException":
            "Apple is waiting for you to approve iCloud web access. Check your iPhone for a "
            "prompt, approve it, then sign in again.",
        "PyiCloudConnectionException":
            "Couldn't reach Apple's servers. Check your internet connection, VPN or firewall, then try again.",
        "PyiCloudServiceUnavailable":
            "Apple's iCloud service is temporarily unavailable. Try again in a few minutes.",
        "PyiCloudAcceptTermsException":
            "Apple needs you to accept new iCloud terms. Sign in at icloud.com once, accept them, then try again.",
        "PyiCloudNoTrustedNumberAvailable":
            "Apple couldn't find a trusted phone number to send a code to.",
        "PyiCloudSecurityKeyException":
            "This Apple ID uses a physical security key for two-factor sign-in, which this app doesn't support yet.",
        "PyiCloudTrustedDeviceVerificationException":
            "That code didn't work. Request a new one and try again.",
    }
    for cls in type(exc).__mro__:
        if cls.__name__ in messages:
            msg = messages[cls.__name__]
            break
    else:
        msg = "Sign-in failed with an unexpected error."
    return f"{msg} (Details: {name}: {detail})" if detail else f"{msg} ({name})"


def _record_hints(asset: Any) -> tuple[bool | None, int | None]:
    """Location present? and Apple's subtype, read from the iCloud record."""
    try:
        from pyicloud.services.photos.mappers import record_field_value
        rec = asset.asset_record
        loc = record_field_value(rec, "locationEnc")
        sub = record_field_value(rec, "assetSubtypeV2")
        return bool(loc), (int(sub) if sub is not None else None)
    except Exception:  # noqa: BLE001
        return None, None


# Sizes iPhone and most phone cameras record at (long side, in pixels).
CAMERA_PHOTO_LONG = 2400   # camera photos are bigger than this
CAMERA_VIDEO_LONG = {1280, 1920, 3840, 4096}
SAVED_NAME_HINTS = ("fb_img", "received_", "snapchat", "tiktok",
                    "instagram", "insta", "reddit", "twitter", "whatsapp", "telegram",
                    "pinterest", "download", "imgur", "giphy", "meme")


def looks_saved_from_app(item: "PhotoItem") -> bool:
    """A best guess at "saved from an app or the web" (social media, Safari,
    Messages) rather than taken with the camera. Camera shots are HEIC/MOV or
    large JPGs, usually with a location; saved ones are JPG/PNG/GIF/MP4 at
    web sizes, with no location."""
    name = item.filename.lower()
    if any(h in name for h in SAVED_NAME_HINTS):
        return True
    ext = Path(name).suffix.lstrip(".")
    if item.subtype == 3:  # Apple says it's a screenshot
        return False
    if item.has_location:
        return False
    long_side = max(item.width or 0, item.height or 0)
    if item.kind == "movie":
        if ext in ("mp4", "m4v", "webm", "gif"):
            return True
        return item.has_location is False and ext == "mov" and 0 < long_side and long_side not in CAMERA_VIDEO_LONG
    if ext in ("gif", "webp"):
        return True
    if ext == "png":
        # Without Apple's subtype we can't tell a PNG screenshot from a saved
        # image, so only count it when we know it isn't a screenshot.
        return item.subtype is not None
    if ext in ("jpg", "jpeg"):
        return 0 < long_side <= CAMERA_PHOTO_LONG and item.has_location is False
    return False


def _no_keychain() -> None:
    """With no password, pyicloud looks one up in the Mac Keychain, and macOS
    asks for your login password to allow it. This app never stores your
    Apple password there, so skip the lookup (and the prompt)."""
    try:
        import pyicloud.base as base
        base.get_password_from_keyring = lambda _user: None
    except Exception:  # noqa: BLE001
        pass


class ICloudSource:
    """Talks to iCloud Photos through the unofficial web API (pyicloud)."""

    is_demo = False

    def __init__(self, session_dir: Path) -> None:
        self.session_dir = session_dir
        self.session_dir.mkdir(parents=True, exist_ok=True)
        self.api: Any = None
        self._assets: dict[str, Any] = {}
        self._lock = threading.Lock()

    # ---- sign in -------------------------------------------------------
    def login(self, apple_id: str, password: str) -> str:
        from pyicloud import PyiCloudService

        try:
            # The password is only held in memory for this call. pyicloud keeps
            # a session token in session_dir so you don't need 2FA every time.
            self.api = PyiCloudService(
                apple_id, password, cookie_directory=str(self.session_dir)
            )
        except Exception as exc:  # noqa: BLE001
            LOG.exception("Sign-in failed")
            raise SourceError(explain_icloud_error(exc)) from exc

        try:
            needs_code = self.api.requires_2fa or self.api.requires_2sa
        except Exception as exc:  # noqa: BLE001
            LOG.exception("Checking 2FA state failed")
            raise SourceError(explain_icloud_error(exc)) from exc
        if needs_code:
            try:
                self.api.request_2fa_code()
            except Exception:  # noqa: BLE001 - a code may already be on its way
                LOG.warning("request_2fa_code failed", exc_info=True)
            return "2fa"
        return "ok"

    def resume(self, apple_id: str) -> bool:
        """Sign back in with the saved Apple session, without a password.
        Returns False if Apple wants a fresh sign-in."""
        from pyicloud import PyiCloudService

        _no_keychain()
        try:
            api = PyiCloudService(apple_id, None, cookie_directory=str(self.session_dir))
            if api.requires_2fa or api.requires_2sa or not api.is_trusted_session:
                return False
        except Exception:  # noqa: BLE001 - expired or missing session
            LOG.info("Saved session couldn't be reused; a normal sign-in is needed.", exc_info=True)
            return False
        self.api = api
        return True

    def verify_2fa(self, code: str) -> bool:
        if self.api is None:
            raise SourceError("Sign in first.")
        # iPhones show the code as "123 456"; Apple only wants the digits.
        code = "".join(ch for ch in str(code) if ch.isdigit())
        if len(code) != 6:
            raise SourceError("Enter the 6 digit code (numbers only).")
        method = getattr(self.api, "two_factor_delivery_method", "unknown")
        LOG.info("Checking 2FA code (delivery: %s)", method)
        try:
            ok = bool(self.api.validate_2fa_code(code))
        except Exception as exc:  # noqa: BLE001
            LOG.exception("2FA verification failed")
            self._fresh_code_after_failure()
            raise SourceError(
                explain_icloud_error(exc)
                + " Apple is sending you a new code; enter the newest one."
            ) from exc
        if not ok and self._session_is_trusted():
            # Apple accepted the code but pyicloud's final check disagreed.
            LOG.info("Code was reported wrong, but the session is trusted; continuing.")
            ok = True
        if ok:
            if not getattr(self.api, "is_trusted_session", True):
                try:
                    self.api.trust_session()
                except Exception:  # noqa: BLE001
                    LOG.warning("trust_session failed", exc_info=True)
            return True
        LOG.warning("Apple rejected the 2FA code (delivery: %s)", method)
        # A code only works once, and with Apple's newer iPhone prompt the
        # verification session ends after any attempt. Start a fresh one so the
        # next code the person gets can actually be checked.
        self._fresh_code_after_failure()
        return False

    def _session_is_trusted(self) -> bool:
        try:
            return bool(self.api.is_trusted_session) and not bool(self.api.requires_2fa)
        except Exception:  # noqa: BLE001
            return False

    def _fresh_code_after_failure(self) -> None:
        try:
            self.api.request_2fa_code()
        except Exception:  # noqa: BLE001
            LOG.warning("Requesting a fresh 2FA code failed", exc_info=True)

    def resend_2fa(self, sms: bool = False) -> str:
        """Ask Apple for a new code. Returns how it was sent: 'sms' or 'device'."""
        if self.api is None:
            raise SourceError("Sign in first.")
        try:
            if sms:
                send_sms = getattr(self.api, "_request_sms_2fa_code", None)
                if send_sms is None or self.api._trusted_phone_number() is None:
                    raise SourceError("Apple didn't give a phone number to text a code to.")
                send_sms()
                LOG.info("Requested 2FA code by text message")
                return "sms"
            self.api._two_factor_code_requested = False
            self.api.request_2fa_code()
            LOG.info("Requested a new 2FA code (delivery: %s)",
                     getattr(self.api, "two_factor_delivery_method", "unknown"))
            return "device"
        except SourceError:
            raise
        except Exception as exc:  # noqa: BLE001
            LOG.exception("Requesting a 2FA code failed")
            raise SourceError(explain_icloud_error(exc)) from exc

    # ---- reading -------------------------------------------------------
    PAGE = 100     # Apple's largest page
    WORKERS = 6    # pages fetched at the same time

    def iter_items(self) -> Iterator[PhotoItem]:
        try:
            yield from self._iter_items_parallel()
        except _FallBack:
            LOG.warning("Fast scan unavailable; loading one page at a time", exc_info=True)
            yield from self._iter_items_sequential()

    def _iter_items_sequential(self) -> Iterator[PhotoItem]:
        for asset in self.api.photos.all.photos:
            yield self._keep(asset)

    def _keep(self, asset: Any) -> PhotoItem:
        item = self._to_item(asset)
        with self._lock:
            self._assets[item.id] = asset
        return item

    def _iter_items_parallel(self) -> Iterator[PhotoItem]:
        """Fetch many pages at once instead of one after another.

        Each worker owns a window of PAGE positions. If Apple returns a short
        page, the worker keeps asking from where it stopped until its window is
        covered, so nothing is skipped. Duplicates are dropped by id."""
        from concurrent.futures import ThreadPoolExecutor, as_completed
        from pyicloud.services.photos.constants import DirectionEnum

        album = self.api.photos.all
        fetch = getattr(album, "_get_photos_at", None)
        if fetch is None:
            raise _FallBack("no page fetcher")
        total = len(album)
        if not total:
            return
        page = self.PAGE

        last_start = ((total - 1) // page) * page

        def window(start: int) -> list[Any]:
            # The last window keeps going until Apple runs out, in case photos
            # were added after the count was taken.
            last = start == last_start
            got: list[Any] = []
            pos = start
            for _ in range(100000 if last else 10):
                batch = list(fetch(pos, DirectionEnum.ASCENDING, page))
                got.extend(batch)
                pos += len(batch)
                if not batch or (not last and pos >= start + page):
                    break
            return got

        seen: set[str] = set()
        starts = list(range(0, total, page))
        t0 = time.monotonic()
        with ThreadPoolExecutor(max_workers=self.WORKERS) as pool:
            futures = [pool.submit(window, s) for s in starts[:1]]
            # Make sure the first page works before fanning out.
            try:
                first = futures[0].result()
            except Exception as exc:  # noqa: BLE001
                raise _FallBack(str(exc)) from exc
            for asset in first:
                if asset.id not in seen:
                    seen.add(asset.id)
                    yield self._keep(asset)
            futures = [pool.submit(window, s) for s in starts[1:]]
            for fut in as_completed(futures):
                for asset in fut.result():
                    if asset.id not in seen:
                        seen.add(asset.id)
                        yield self._keep(asset)
        LOG.info("Scanned %d of %d items in %.1fs", len(seen), total, time.monotonic() - t0)

    def count_hint(self) -> int | None:
        try:
            return len(self.api.photos.all)
        except Exception:  # noqa: BLE001
            return None

    @staticmethod
    def _to_item(asset: Any) -> PhotoItem:
        w, h = asset.dimensions
        has_location, subtype = _record_hints(asset)
        return PhotoItem(
            id=asset.id,
            filename=asset.filename,
            size=int(asset.size or 0),
            taken=asset.asset_date,
            added=asset.added_date,
            width=w,
            height=h,
            kind=asset.item_type,
            live=bool(asset.is_live_photo),
            master_id=getattr(asset, "master_id", None),
            has_location=has_location, subtype=subtype,
        )

    @staticmethod
    def _is_folder(album: Any) -> bool:
        return any(c.__name__ == "PhotoAlbumFolder" for c in type(album).__mro__)

    @staticmethod
    def _is_smart(album: Any) -> bool:
        return any(c.__name__ == "SmartPhotoAlbum" for c in type(album).__mro__)

    def _root_library(self) -> Any:
        photos = self.api.photos
        get = getattr(photos, "_get_root_library", None)
        return get() if get else photos

    def _album_types(self) -> dict[str, int]:
        """Apple's type for each album record: 0 album, 3 folder, 6 smart album."""
        cached = getattr(self, "_types_cache", None)
        if cached is not None and all(getattr(a, "id", "") in cached for a in self.api.photos.albums
                                      if not self._is_smart(a)):
            return cached
        self._types_cache = self._read_album_types()
        return self._types_cache

    def _read_album_types(self) -> dict[str, int]:
        try:
            from pyicloud.services.photos.mappers import record_field_value, record_name
            fetch = getattr(self._root_library(), "_fetch_album_records", None)
            if fetch is None:
                return {}
            out = {}
            for rec in fetch():
                try:
                    out[record_name(rec)] = int(record_field_value(rec, "albumType") or 0)
                except Exception:  # noqa: BLE001
                    continue
            return out
        except Exception:  # noqa: BLE001
            LOG.warning("Couldn't read album types", exc_info=True)
            return {}

    def _my_albums(self) -> list[Any]:
        """Albums you made, including ones inside folders. Not folders, not
        Apple's automatic albums, and not Smart Albums (those are saved
        searches, so they can match most of a library)."""
        types = self._album_types()
        out = []
        for a in self.api.photos.albums:
            if self._is_folder(a) or self._is_smart(a):
                continue
            kind = types.get(getattr(a, "id", ""), 0)
            if kind != 0:
                LOG.info("Skipping album %r (type %s)", a.name, kind)
                continue
            out.append(a)
        return out

    def album_list(self) -> list[tuple[str, str]]:
        """(album id, name) for every album you made. Quick: no photos read."""
        return [(a.id, a.name) for a in self._my_albums()]

    def rename_album(self, album_id: str, new_name: str) -> None:
        album = next((a for a in self._my_albums() if a.id == album_id), None)
        if album is None:
            raise SourceError("That album is gone. Refresh and try again.")
        rename = getattr(album, "rename", None)
        if rename is None:
            raise SourceError(f"iCloud doesn't allow renaming “{album.name}”.")
        rename(new_name)

    def album_names(self) -> list[str]:
        all_albums = list(self.api.photos.albums)
        names = {a.name for a in all_albums if self._is_smart(a)}
        smart = [n for n in SMART_ALBUMS if n in names]
        mine = sorted({a.name for a in self._my_albums()}, key=str.lower)
        return smart + mine

    @staticmethod
    def _ids_of(album: Any) -> set[str]:
        out: set[str] = set()
        for p in album.photos:
            out.add(p.id)
            master = getattr(p, "master_id", None)
            if master:
                out.add(master)
        return out

    def album_item_ids(self, name: str) -> set[str]:
        # Several albums can share a name (for example in different folders).
        matches = [a for a in self.api.photos.albums
                   if a.name == name and not self._is_folder(a)]
        if not matches:
            raise SourceError(f"Album not found: {name}")
        out: set[str] = set()
        for album in matches:
            out |= self._ids_of(album)
        return out

    def album_membership(self) -> list[tuple[str, set[str]]]:
        """(name, ids) for every album you made, including ones in folders."""
        from concurrent.futures import ThreadPoolExecutor
        albums = self._my_albums()

        def one(album: Any) -> tuple[str, set[str]]:
            ids = self._ids_of(album)
            LOG.info("Album %r: %d ids", album.name, len(ids))
            return album.name, ids
        # A few albums at a time; much quicker with many albums.
        with ThreadPoolExecutor(max_workers=4) as pool:
            return list(pool.map(one, albums))

    def all_album_item_ids(self) -> set[str]:
        out: set[str] = set()
        for _, ids in self.album_membership():
            out |= ids
        return out

    def _find_album(self, name: str, refresh: bool = False) -> Any:
        if refresh:
            try:
                self._root_library().refresh_albums()
            except Exception:  # noqa: BLE001
                LOG.warning("Refreshing albums failed", exc_info=True)
        for a in self.api.photos.albums:
            if a.name == name and not self._is_folder(a) and not self._is_smart(a):
                return a
        return None

    def create_album(self, name: str) -> str:
        if self._find_album(name) is not None:
            return name
        try:
            album = self.api.photos.create_album(name)
        except Exception as exc:  # noqa: BLE001
            # pyicloud sometimes can't confirm the album was made even though
            # Apple made it. Look again before calling it a failure.
            LOG.warning("create_album raised; checking whether it exists", exc_info=True)
            if self._find_album(name, refresh=True) is not None:
                return name
            raise SourceError(f"iCloud didn't create the album {name!r}. "
                              f"({exc.__class__.__name__}: {exc})") from exc
        if album is None and self._find_album(name, refresh=True) is None:
            raise SourceError(f"iCloud didn't create the album {name!r}.")
        return name

    def add_to_album(self, name: str, item_id: str) -> bool:
        album = self._find_album(name) or self._find_album(name, refresh=True)
        if album is None:
            raise SourceError(f"Album not found: {name}")
        asset = self._asset(item_id)
        if asset is None:
            raise SourceError("That item is no longer loaded. Rescan and retry.")
        return bool(album.add_photo(asset))

    def image_bytes(self, item_id: str) -> bytes | None:
        """A small JPEG for AI analysis (the thumbnail, or medium size)."""
        got = self.thumbnail(item_id)
        return got[0] if got else None

    def _asset(self, item_id: str) -> Any:
        asset = self._assets.get(item_id)
        if asset is None and self.api is not None:
            try:
                asset = self.api.photos.all.get(item_id)
            except Exception:  # noqa: BLE001
                LOG.info("Lookup of one item failed", exc_info=True)
                asset = None
            if asset is not None:
                with self._lock:
                    self._assets[item_id] = asset
        return asset

    def thumbnail(self, item_id: str) -> tuple[bytes, str] | None:
        asset = self._asset(item_id)
        if asset is None:
            return None
        version = "thumb_image" if asset.item_type == "movie" else "thumb"
        data = asset.download(version)
        if not data and asset.item_type != "movie":
            data = asset.download("medium")
        return (data, "image/jpeg") if data else None

    def preview(self, item_id: str) -> bytes | None:
        """A bigger version to look at: a large JPEG for photos, a playable
        smaller copy for videos."""
        asset = self._asset(item_id)
        if asset is None:
            return None
        order = ("medium", "thumb", "original") if asset.item_type == "movie" else ("medium", "thumb")
        for version in order:
            try:
                data = asset.download(version)
            except Exception:  # noqa: BLE001
                LOG.info("Preview %s of %s failed", version, item_id, exc_info=True)
                data = None
            if data:
                return data
        return None

    # ---- the only destructive call ------------------------------------
    def delete(self, item_id: str) -> bool:
        asset = self._asset(item_id)
        if asset is None:
            raise SourceError("That item is no longer loaded. Rescan and retry.")
        return bool(asset.delete())


class DemoSource:
    """A fake library of generated pictures. Nothing leaves your computer.

    Use it to try every feature, including delete, with zero risk.
    """

    is_demo = True

    def __init__(self, count: int = 600, seed: int = 7) -> None:
        self.count = count
        self.rng = random.Random(seed)
        self.deleted: set[str] = set()
        self._items: dict[str, PhotoItem] = {}
        self._albums: dict[str, set[str]] = {}
        self._subjects: dict[str, str] = {}
        self._build()

    def login(self, apple_id: str, password: str) -> str:
        return "ok"

    def verify_2fa(self, code: str) -> bool:
        return True

    def resend_2fa(self, sms: bool = False) -> str:
        return "sms" if sms else "device"

    def resume(self, apple_id: str) -> bool:
        return False

    def _build(self) -> None:
        start = datetime(2015, 1, 1, tzinfo=timezone.utc)
        span = (datetime(2026, 11, 1, tzinfo=timezone.utc) - start).days
        albums: dict[str, set[str]] = {
            n: set() for n in ["Favorites", "Screenshots", "Videos", "Live",
                               "Vacation 2023", "Family", "Receipts"]
        }
        for i in range(self.count):
            r = self.rng.random()
            taken = start + timedelta(days=self.rng.randint(0, span),
                                      seconds=self.rng.randint(0, 86399))
            if r < 0.15:
                kind, ext, w, h = "movie", "MOV", 1920, 1080
                size = self.rng.randint(5_000_000, 400_000_000)
            elif r < 0.35:
                kind, ext, w, h = "image", "PNG", 1179, 2556
                size = self.rng.randint(200_000, 3_000_000)
            else:
                kind, ext = "image", self.rng.choice(["HEIC", "HEIC", "JPG"])
                w, h = self.rng.choice([(4032, 3024), (3024, 4032)])
                size = self.rng.randint(1_000_000, 8_000_000)
            item = PhotoItem(
                id=f"demo-{i:05d}",
                filename=f"IMG_{1000 + i}.{ext}",
                size=size, taken=taken, added=taken + timedelta(minutes=3),
                width=w, height=h, kind=kind,
                live=(kind == "image" and ext == "HEIC" and self.rng.random() < .5),
            )
            self._items[item.id] = item
            if kind == "image":
                self._subjects[item.id] = (
                    self.rng.choice(["meme", "meme", "screenshot", "text"])
                    if ext == "PNG" else
                    self.rng.choice(["people", "dog", "beach", "food",
                                     "receipt", "sunset", "cat", "city"])
                )
            if kind == "movie":
                albums["Videos"].add(item.id)
            if ext == "PNG":
                albums["Screenshots"].add(item.id)
            if item.live:
                albums["Live"].add(item.id)
            if self.rng.random() < 0.05:
                albums["Favorites"].add(item.id)
            if taken.year == 2023 and taken.month in (7, 8):
                albums["Vacation 2023"].add(item.id)
            # Where iCloud would know: camera shots have a location; saved
            # pictures and videos (memes, TikToks) don't.
            item.subtype = 3 if self._subjects.get(item.id) == "screenshot" else 0
            item.has_location = ext in ("HEIC", "JPG", "MOV")
            if kind == "movie" and i % 4 == 0:  # a video saved from an app
                item.filename = f"IMG_{1000 + i}.MP4"
                item.width, item.height, item.has_location = 720, 1280, False
            if self.rng.random() < 0.08:
                albums["Family"].add(item.id)
            if ext == "JPG" and self.rng.random() < 0.1:
                albums["Receipts"].add(item.id)
        # Some exact duplicates (same size, dimensions and time) to exercise
        # the duplicate finder.
        originals = list(self._items.values())[: self.count // 20]
        for j, src in enumerate(originals):
            dup = PhotoItem(
                id=f"demo-dup-{j:04d}", filename=src.filename, size=src.size,
                taken=src.taken, added=src.added + timedelta(days=30),
                width=src.width, height=src.height, kind=src.kind, live=src.live,
            )
            self._items[dup.id] = dup
            if src.id in self._subjects:
                self._subjects[dup.id] = self._subjects[src.id]
        self._albums = albums

    def iter_items(self) -> Iterator[PhotoItem]:
        for item in self._items.values():
            if item.id not in self.deleted:
                yield item

    def count_hint(self) -> int | None:
        return len(self._items) - len(self.deleted)

    def album_names(self) -> list[str]:
        return list(self._albums)

    def album_list(self) -> list[tuple[str, str]]:
        # An album keeps its id (its first name) when renamed, like in iCloud.
        names = getattr(self, "_names", {})
        ids = {v: k for k, v in names.items()}
        return [(ids.get(n, n), n) for n in self._albums if n not in SMART_ALBUMS]

    def rename_album(self, album_id: str, new_name: str) -> None:
        self._names = getattr(self, "_names", {})
        current = self._names.get(album_id, album_id)
        if current not in self._albums:
            raise SourceError("That album is gone.")
        self._albums[new_name] = self._albums.pop(current)
        self._names[album_id] = new_name

    def album_item_ids(self, name: str) -> set[str]:
        return set(self._albums.get(name, set()))

    def album_membership(self) -> list[tuple[str, set[str]]]:
        return [(n, set(ids)) for n, ids in self._albums.items() if n not in SMART_ALBUMS]

    def all_album_item_ids(self) -> set[str]:
        out: set[str] = set()
        for _, ids in self.album_membership():
            out |= ids
        return out

    def create_album(self, name: str) -> str:
        self._albums.setdefault(name, set())
        return name

    def add_to_album(self, name: str, item_id: str) -> bool:
        if name not in self._albums:
            raise SourceError(f"Album not found: {name}")
        self._albums[name].add(item_id)
        return True

    def image_bytes(self, item_id: str) -> bytes | None:
        # Demo "pictures" carry their hidden subject so the fake AI can tag them.
        tag = self._subjects.get(item_id)
        return f"tag:{tag}".encode() if tag else None

    def preview(self, item_id: str) -> bytes | None:
        got = self.thumbnail(item_id)
        return got[0] if got else None

    def thumbnail(self, item_id: str) -> tuple[bytes, str] | None:
        item = self._items.get(item_id)
        if item is None:
            return None
        hue = int(item_id.split("-")[-1]) * 37 % 360
        label = item.filename.split(".")[0][-4:]
        icon = "▶" if item.kind == "movie" else ""
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" width="240" height="240">'
            f'<rect width="240" height="240" fill="hsl({hue},45%,55%)"/>'
            f'<text x="120" y="135" font-size="40" text-anchor="middle" '
            f'fill="white" font-family="sans-serif">{icon}{label}</text></svg>'
        )
        return svg.encode(), "image/svg+xml"

    def delete(self, item_id: str) -> bool:
        if item_id not in self._items:
            raise SourceError("Unknown item")
        self.deleted.add(item_id)
        return True


def thumb_cache_key(item_id: str) -> str:
    return "".join(c if c.isalnum() or c in "-_" else "_" for c in item_id)


__all__ = [
    "PhotoItem", "SourceError", "ICloudSource", "DemoSource",
    "SMART_ALBUMS", "thumb_cache_key",
]
