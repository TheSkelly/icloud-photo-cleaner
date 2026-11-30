"""In-memory index of the library: scanning, filtering, sorting, duplicates."""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Iterable

from .sources import PhotoItem, SourceError, looks_saved_from_app

LOG = logging.getLogger(__name__)

SORTS = {
    "taken_desc": (lambda i: i.taken, True),
    "taken_asc": (lambda i: i.taken, False),
    "added_desc": (lambda i: i.added, True),
    "size_desc": (lambda i: i.size, True),
    "size_asc": (lambda i: i.size, False),
    "name_asc": (lambda i: i.filename.lower(), False),
}


NO_ALBUM = "__no_album__"  # filter value: items that aren't in any of your albums


@dataclass
class Filters:
    kind: str = "all"  # all | image | movie | live | screenshot
    album: str | None = None
    date_from: str | None = None  # YYYY-MM-DD
    date_to: str | None = None
    min_mb: float | None = None
    max_mb: float | None = None
    ext: str | None = None
    text: str | None = None
    duplicates_only: bool = False
    ai: str | None = None  # words to match against AI tags, e.g. "memes"

    @classmethod
    def from_query(cls, q: dict[str, Any]) -> "Filters":
        def num(key: str) -> float | None:
            v = q.get(key)
            return float(v) if v not in (None, "") else None

        return cls(
            kind=q.get("kind") or "all",
            album=q.get("album") or None,
            date_from=q.get("date_from") or None,
            date_to=q.get("date_to") or None,
            min_mb=num("min_mb"),
            max_mb=num("max_mb"),
            ext=(q.get("ext") or "").lower().lstrip(".") or None,
            text=(q.get("text") or "").lower() or None,
            duplicates_only=str(q.get("duplicates_only", "")).lower()
            in ("1", "true", "yes"),
            ai=(q.get("ai") or "").strip() or None,
        )


def looks_like_screenshot(item: PhotoItem) -> bool:
    if item.subtype is not None:
        return item.subtype == 3
    return item.kind == "image" and item.filename.lower().endswith(".png")


MEME_WORDS = {"meme", "memes", "funny", "reaction", "reactions"}


def wants_memes(query: str) -> bool:
    return bool(MEME_WORDS & set(query.lower().replace(",", " ").split()))


def duplicate_key(item: PhotoItem) -> tuple:
    """Two items are likely duplicates if size, dimensions and capture time
    (to the second) all match. This is conservative on purpose: it misses
    edited copies but almost never flags two genuinely different photos."""
    return (item.size, item.width, item.height,
            item.taken.replace(microsecond=0), item.kind)


class Library:
    def __init__(self, source: Any, cache_path: Path | None = None) -> None:
        self.source = source
        self.cache_path = cache_path  # saved copy of the item list (no photos)
        self.from_cache = False  # showing the saved copy while refreshing
        self.fetched = 0  # items fetched so far in the current scan
        self._forgotten: set[str] = set()
        self.items: dict[str, PhotoItem] = {}
        self.scan_state = "idle"  # idle | scanning | done | error
        self.scan_error: str | None = None
        self.scan_total: int | None = None
        self._album_cache: dict[str, set[str]] = {}
        self._any_album_cache: set[str] | None = None
        self._album_report: list[dict[str, Any]] | None = None
        self._album_members: dict[str, set[str]] | None = None
        # Photos this app put into albums (album name -> item ids). Always
        # counted, so an album list fetched from iCloud before (or while) we
        # added them can never make them pop back into "Not in any album".
        self._added_here: dict[str, set[str]] = {}
        self._report_lock = threading.Lock()  # one album check at a time
        self._album_locks: dict[str, threading.Lock] = {}
        self._lock = threading.RLock()
        self._dup_groups: dict[str, list[str]] | None = None
        self.ai: Any = None  # AIIndex, attached by the server

    # ---- scanning ------------------------------------------------------
    def start_scan(self) -> None:
        with self._lock:
            if self.scan_state == "scanning":
                return
            self.scan_state = "scanning"
            self.scan_error = None
            self.fetched = 0
            self._forgotten = set()
            # Show the saved copy right away (if any); the real list replaces
            # it when the refresh finishes.
            cached = self._load_cache() if not self.items else None
            if cached:
                self.items = cached
                self.from_cache = True
            elif not self.items:
                self.from_cache = False
            # Keep what we know about albums while the list refreshes (from
            # the saved copy on launch). It's checked again when the refresh
            # finishes, in the background, so views stay quick.
            if self._album_report is None:
                self._load_album_snapshot()
            self._dup_groups = None
        threading.Thread(target=self._scan, daemon=True).start()

    def _scan(self) -> None:
        # If something is already on screen (a saved copy, or a rescan), fill a
        # fresh list in the background and swap it in at the end. Otherwise
        # show items as they arrive.
        background = bool(self.items)
        fresh: dict[str, PhotoItem] = {} if background else self.items
        try:
            self.scan_total = self.source.count_hint()
            for item in self.source.iter_items():
                with self._lock:
                    fresh[item.id] = item
                    self.fetched += 1
                    if not background:
                        self._dup_groups = None
            with self._lock:
                for gone in self._forgotten:
                    fresh.pop(gone, None)
                self.items = fresh
                self._dup_groups = None
                self.from_cache = False
            self._save_cache()
            self.scan_state = "done"
            threading.Thread(target=self._refresh_albums, daemon=True).start()
        except Exception as exc:  # noqa: BLE001
            self.scan_state = "error"
            self.scan_error = str(exc) or exc.__class__.__name__

    # ---- saved copy ------------------------------------------------------
    def _load_cache(self) -> dict[str, PhotoItem] | None:
        if self.cache_path is None or not self.cache_path.exists():
            return None
        try:
            from .sources import PhotoItem as _P
            rows = json.loads(self.cache_path.read_text())
            out: dict[str, PhotoItem] = {}
            for r in rows.get("items", []):
                out[r["id"]] = _P(
                    id=r["id"], filename=r["filename"], size=r["size"],
                    taken=datetime.fromisoformat(r["taken"]),
                    added=datetime.fromisoformat(r["added"]),
                    width=r.get("width"), height=r.get("height"),
                    kind=r["kind"], live=r.get("live", False),
                    master_id=r.get("master_id"),
                    has_location=r.get("has_location"), subtype=r.get("subtype"),
                )
            return out or None
        except Exception:  # noqa: BLE001 - a bad cache just means a normal scan
            return None

    def _save_cache(self) -> None:
        if self.cache_path is None:
            return
        try:
            with self._lock:
                rows = [{
                    "id": i.id, "filename": i.filename, "size": i.size,
                    "taken": i.taken.isoformat(), "added": i.added.isoformat(),
                    "width": i.width, "height": i.height, "kind": i.kind,
                    "live": i.live, "master_id": i.master_id,
                    "has_location": i.has_location, "subtype": i.subtype,
                } for i in self.items.values()]
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.cache_path.with_suffix(".tmp")
            with self._lock:
                albums = None
                if self._album_report is not None and self._album_members is not None:
                    albums = {"report": self._album_report,
                              "members": {k: sorted(v) for k, v in self._album_members.items()}}
            tmp.write_text(json.dumps({"version": 1, "items": rows, "albums": albums}))
            tmp.replace(self.cache_path)
        except Exception:  # noqa: BLE001
            pass

    def _load_album_snapshot(self) -> None:
        """Album membership from the saved copy, so "Not in any album" and
        albums show at once on launch."""
        if self.cache_path is None or not self.cache_path.exists():
            return
        try:
            data = json.loads(self.cache_path.read_text()).get("albums")
            if not data:
                return
            members = {k: set(v) for k, v in data["members"].items()}
            report = data["report"]
        except Exception:  # noqa: BLE001
            return
        self._apply_albums(report, members)

    def _refresh_albums(self) -> None:
        """Re-check album membership with iCloud in the background and swap
        it in; nothing waits on this."""
        try:
            with self._report_lock:
                self._build_album_report_now()
            with self._lock:
                self._album_cache = {}
            self._save_cache()
        except Exception:  # noqa: BLE001
            LOG.info("Background album check failed", exc_info=True)

    def status(self) -> dict[str, Any]:
        return {
            "state": self.scan_state,
            "loaded": len(self.items),
            "fetched": self.fetched,
            "from_cache": self.from_cache,
            "total": self.scan_total,
            "error": self.scan_error,
        }

    # ---- albums --------------------------------------------------------
    # An "album" that seems to hold nearly the whole library is almost
    # certainly not a hand-made album (a Smart Album, or a view iCloud reports
    # oddly). Counting it would make "Not in any album" empty, so skip it and
    # say so in the album report.
    WHOLE_LIBRARY_SHARE = 0.9
    WHOLE_LIBRARY_MIN = 200

    def ids_in_any_album(self) -> set[str]:
        """Library item ids that are in at least one of your own albums.
        Apple's automatic albums (Favorites, Screenshots, Videos...) don't count."""
        if self._any_album_cache is None:
            with self._report_lock:  # if a check is already running, wait for it
                if self._any_album_cache is None:
                    self._build_album_report_now()
        return self._any_album_cache  # type: ignore[return-value]

    def album_report(self) -> dict[str, Any]:
        self.ids_in_any_album()
        with self._lock:
            return {
                "albums": list(self._album_report or []),
                "in_any": len(self._any_album_cache or ()),
                "library": len(self.items),
            }

    def _build_album_report(self) -> None:  # kept for callers/tests
        with self._report_lock:
            self._build_album_report_now()

    def _build_album_report_now(self) -> None:
        if hasattr(self.source, "album_membership"):
            membership = self.source.album_membership()
        else:
            membership = [("albums", set(self.source.all_album_item_ids()))]
        with self._lock:
            items = list(self.items.values())
        by_any_id: dict[str, str] = {}
        for it in items:
            by_any_id[it.id] = it.id
            if it.master_id:
                by_any_id.setdefault(it.master_id, it.id)
        n = len(items)
        report: list[dict[str, Any]] = []
        members: dict[str, set[str]] = {}
        for name, ids in membership:
            matched = {by_any_id[i] for i in ids if i in by_any_id}
            skipped = (n >= self.WHOLE_LIBRARY_MIN
                       and len(matched) >= self.WHOLE_LIBRARY_SHARE * n)
            report.append({"name": name, "photos": len(matched),
                           "reported": len(ids), "skipped": skipped})
            if not skipped:
                members[name] = members.get(name, set()) | matched
        self._apply_albums(report, members)

    def _apply_albums(self, report: list[dict[str, Any]], members: dict[str, set[str]]) -> None:
        with self._lock:
            # Add back what this app put in albums, in case iCloud's answer
            # was fetched before those adds went through.
            for name, ids in self._added_here.items():
                members[name] = members.get(name, set()) | ids
            for row in report:
                if row["name"] in members and not row["skipped"]:
                    row["photos"] = len(members[row["name"]])
            union: set[str] = set()
            for ids in members.values():
                union |= ids
            report.sort(key=lambda r: -r["photos"])
            self._album_members = members
            self._album_report = report
            self._any_album_cache = union

    def mark_added(self, name: str, ids: list[str]) -> None:
        """Photos were just put in an album: update what we know right away,
        so views like "Not in any album" change without a rescan."""
        with self._lock:
            mine = {i for i in ids if i in self.items}
            self._added_here.setdefault(name, set()).update(mine)
            if self._album_members is not None:
                self._album_members.setdefault(name, set()).update(mine)
            extra = set(ids)
            for i in ids:
                item = self.items.get(i)
                if item is not None and item.master_id:
                    extra.add(item.master_id)
            if name in self._album_cache:
                self._album_cache[name] |= extra
            if self._any_album_cache is not None:
                self._any_album_cache |= mine
            for row in self._album_report or []:
                if row["name"] == name:
                    row["photos"] = len((self._album_members or {}).get(name, mine))
                    break

    def rename_plan(self, fmt: str, use_range: bool = False) -> list[dict[str, Any]]:
        """Old name -> new name for every album, from its photos' dates."""
        from .renamer import new_name, strip_dates
        self.ids_in_any_album()
        rows = []
        for album_id, name in self.source.album_list():
            ids = (self._album_members or {}).get(name)
            if ids is None:
                ids = self.album_ids(name)
            with self._lock:
                dates = [self.items[i].taken for i in ids if i in self.items]
            new = new_name(name, dates, fmt, use_range)
            row = {"id": album_id, "old": name, "new": new, "photos": len(dates),
                   "stripped": strip_dates(name) != name.strip()}
            if new is None:
                row["skip"] = "no photos"
            elif new == name:
                row["skip"] = "already named this way"
            rows.append(row)
        rows.sort(key=lambda r: (bool(r.get("skip")), r["old"].lower()))
        return rows

    def album_renamed(self, old: str, new: str) -> None:
        """Keep what we know about an album under its new name."""
        with self._lock:
            for d in (self._album_cache, self._added_here, self._album_members or {}):
                if old in d:
                    d[new] = d.pop(old) | d.get(new, set())
            for row in self._album_report or []:
                if row["name"] == old:
                    row["name"] = new

    def albums_changed(self, name: str | None = None) -> None:
        if name is not None:
            self._album_cache.pop(name, None)
        self._any_album_cache = None
        self._album_report = None

    def album_ids(self, name: str) -> set[str]:
        cached = self._album_cache.get(name)
        if cached is None:
            with self._lock:
                lock = self._album_locks.setdefault(name, threading.Lock())
            with lock:  # several requests for one album share one fetch
                cached = self._album_cache.get(name)
                if cached is None:
                    cached = set(self.source.album_item_ids(name))
                    with self._lock:
                        self._album_cache[name] = cached
        added = self._added_here.get(name)
        return cached | added if added else cached

    # ---- duplicates ----------------------------------------------------
    def duplicate_groups(self) -> dict[str, list[str]]:
        """Map of item id -> ids of all items in its duplicate group."""
        with self._lock:
            if self._dup_groups is None:
                groups: dict[tuple, list[str]] = defaultdict(list)
                for item in self.items.values():
                    groups[duplicate_key(item)].append(item.id)
                out: dict[str, list[str]] = {}
                for ids in groups.values():
                    if len(ids) > 1:
                        for i in ids:
                            out[i] = ids
                self._dup_groups = out
            return self._dup_groups

    def duplicate_extras(self) -> list[str]:
        """For each duplicate group, every copy except the oldest-added one.
        This is what 'select duplicates' picks, so one copy always survives."""
        seen: set[int] = set()
        extras: list[str] = []
        for ids in self.duplicate_groups().values():
            if id(ids) in seen:
                continue
            seen.add(id(ids))
            ordered = sorted(ids, key=lambda i: (self.items[i].added, i))
            extras.extend(ordered[1:])
        return extras

    # ---- querying ------------------------------------------------------
    def filter(self, f: Filters) -> list[PhotoItem]:
        with self._lock:
            items: Iterable[PhotoItem] = list(self.items.values())
        if f.album == NO_ALBUM:
            ids = self.ids_in_any_album()
            items = [i for i in items if i.id not in ids]
        elif f.album:
            ids = self.album_ids(f.album)
            items = [i for i in items if i.id in ids]
        if f.kind == "image":
            items = [i for i in items if i.kind == "image"]
        elif f.kind == "movie":
            items = [i for i in items if i.kind == "movie"]
        elif f.kind == "live":
            items = [i for i in items if i.live]
        elif f.kind == "screenshot":
            items = [i for i in items if looks_like_screenshot(i)]
        elif f.kind == "saved":
            items = [i for i in items if looks_saved_from_app(i)]
        if f.date_from:
            start = _parse_day(f.date_from)
            items = [i for i in items if i.taken.date() >= start]
        if f.date_to:
            end = _parse_day(f.date_to)
            items = [i for i in items if i.taken.date() <= end]
        if f.min_mb is not None:
            items = [i for i in items if i.size >= f.min_mb * 1_000_000]
        if f.max_mb is not None:
            items = [i for i in items if i.size <= f.max_mb * 1_000_000]
        if f.ext:
            items = [i for i in items if i.filename.lower().endswith("." + f.ext)]
        if f.text:
            items = [i for i in items if f.text in i.filename.lower()]
        if f.duplicates_only:
            dups = self.duplicate_groups()
            items = [i for i in items if i.id in dups]
        if f.ai:
            hits = self.ai.match(f.ai) if self.ai else {}
            if wants_memes(f.ai):
                # Memes also means pictures and videos saved from social media
                # apps, analyzed or not.
                items = [i for i in items if i.id in hits or looks_saved_from_app(i)]
            else:
                items = [i for i in items if i.id in hits]
        return list(items)

    def query(self, f: Filters, sort: str, offset: int, limit: int) -> dict[str, Any]:
        items = self.filter(f)
        key, reverse = SORTS.get(sort, SORTS["taken_desc"])
        if f.duplicates_only:
            # Keep copies next to each other so they're easy to compare.
            items.sort(key=lambda i: (duplicate_key(i), i.added))
        else:
            items.sort(key=key, reverse=reverse)
        dups = self.duplicate_groups()
        page = []
        for i in items[offset: offset + limit]:
            d = i.as_dict()
            d["dup_count"] = len(dups.get(i.id, ())) or None
            if self.ai and i.id in self.ai.tags:
                t = self.ai.tags[i.id]
                d["caption"] = t.get("caption")
                d["tags"] = t.get("tags")
            page.append(d)
        return {
            "total": len(items),
            "total_size": sum(i.size for i in items),
            "items": page,
        }

    def ids_matching(self, f: Filters) -> list[str]:
        return [i.id for i in self.filter(f)]

    def summarize(self, ids: Iterable[str]) -> dict[str, Any]:
        found = [self.items[i] for i in ids if i in self.items]
        dates = [i.taken for i in found]
        return {
            "count": len(found),
            "missing": 0,
            "total_size": sum(i.size for i in found),
            "photos": sum(1 for i in found if i.kind == "image"),
            "videos": sum(1 for i in found if i.kind == "movie"),
            "oldest": min(dates).isoformat() if dates else None,
            "newest": max(dates).isoformat() if dates else None,
        }

    def forget(self, item_id: str) -> None:
        with self._lock:
            self._forgotten.add(item_id)
            self.items.pop(item_id, None)
            for ids in self._album_cache.values():
                ids.discard(item_id)
            self._dup_groups = None


def _parse_day(value: str):
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError as exc:
        raise SourceError(f"Bad date: {value}") from exc
