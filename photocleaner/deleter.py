"""Two-step, logged, cancellable mass delete.

Step 1, plan:    pick items -> get a plan id, a summary, and a confirmation
                 phrase such as "DELETE 214".
Step 2, execute: send the plan id plus the exact phrase. Nothing else can
                 trigger a delete.

While "safe mode" (dry run) is on, execute only records what *would* have
been deleted. Safe mode is on every time the app starts.

Deleted items go to iCloud's Recently Deleted album, where Apple keeps them
for about 30 days before removing them for good.
"""

from __future__ import annotations

import csv
import secrets
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .library import Library

PLAN_TTL_SECONDS = 15 * 60
BATCH_SIZE = 25
BATCH_PAUSE_SECONDS = 1.0
MAX_ITEMS_PER_PLAN = 20_000


class DeleteError(Exception):
    pass


class Deleter:
    def __init__(self, library: Library, log_dir: Path,
                 batch_pause: float = BATCH_PAUSE_SECONDS) -> None:
        self.library = library
        self.log_dir = log_dir
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.batch_pause = batch_pause
        self.safe_mode = True
        self._plans: dict[str, dict[str, Any]] = {}
        self._job: dict[str, Any] | None = None
        self._cancel = threading.Event()
        self._lock = threading.Lock()

    # ---- step 1 --------------------------------------------------------
    def plan(self, ids: list[str]) -> dict[str, Any]:
        unique = list(dict.fromkeys(i for i in ids if i in self.library.items))
        if not unique:
            raise DeleteError("Nothing selected.")
        if len(unique) > MAX_ITEMS_PER_PLAN:
            raise DeleteError(
                f"That's {len(unique):,} items. Please delete at most "
                f"{MAX_ITEMS_PER_PLAN:,} at a time."
            )
        plan_id = secrets.token_urlsafe(12)
        phrase = f"DELETE {len(unique)}"
        summary = self.library.summarize(unique)
        summary["missing"] = len(set(ids)) - len(unique)
        self._plans[plan_id] = {
            "ids": unique, "phrase": phrase, "created": time.time(),
        }
        return {
            "plan_id": plan_id,
            "phrase": phrase,
            "summary": summary,
            "sample": [self.library.items[i].as_dict() for i in unique[:60]],
            "dry_run": self.safe_mode,
        }

    # ---- step 2 --------------------------------------------------------
    def execute(self, plan_id: str, phrase: str) -> dict[str, Any]:
        with self._lock:
            if self._job and self._job["state"] == "running":
                raise DeleteError("A delete is already running.")
            plan = self._plans.pop(plan_id, None)
            if plan is None:
                raise DeleteError("This preview has expired. Review it again.")
            if time.time() - plan["created"] > PLAN_TTL_SECONDS:
                raise DeleteError("This preview has expired. Review it again.")
            if phrase.strip() != plan["phrase"]:
                # Put it back so a typo doesn't force a new preview.
                self._plans[plan_id] = plan
                raise DeleteError(f'Type exactly "{plan["phrase"]}" to confirm.')
            dry = self.safe_mode
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            log_path = self.log_dir / f"{'dryrun' if dry else 'delete'}-{stamp}.csv"
            self._cancel.clear()
            self._job = {
                "state": "running", "dry_run": dry, "total": len(plan["ids"]),
                "done": 0, "failed": 0, "log": str(log_path), "error": None,
            }
        threading.Thread(
            target=self._run, args=(plan["ids"], dry, log_path), daemon=True
        ).start()
        return dict(self._job)

    def _run(self, ids: list[str], dry: bool, log_path: Path) -> None:
        job = self._job
        assert job is not None
        try:
            with log_path.open("w", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                w.writerow(["time_utc", "result", "id", "filename", "taken",
                            "size_bytes"])
                for start in range(0, len(ids), BATCH_SIZE):
                    if self._cancel.is_set():
                        job["state"] = "cancelled"
                        return
                    for item_id in ids[start: start + BATCH_SIZE]:
                        item = self.library.items.get(item_id)
                        if item is None:
                            continue
                        if dry:
                            result = "would-delete"
                        else:
                            try:
                                result = ("deleted" if self.library.source.delete(item_id)
                                          else "failed")
                            except Exception as exc:  # noqa: BLE001
                                result = f"failed: {exc}"
                        if result == "deleted":
                            self.library.forget(item_id)
                        if result.startswith("failed"):
                            job["failed"] += 1
                        w.writerow([
                            datetime.now(timezone.utc).isoformat(), result,
                            item.id, item.filename, item.taken.isoformat(),
                            item.size,
                        ])
                        job["done"] += 1
                    fh.flush()
                    if not dry and start + BATCH_SIZE < len(ids):
                        time.sleep(self.batch_pause)  # be gentle with Apple
            job["state"] = "done"
        except Exception as exc:  # noqa: BLE001
            job["state"] = "error"
            job["error"] = str(exc)

    def cancel(self) -> None:
        self._cancel.set()

    def status(self) -> dict[str, Any] | None:
        return dict(self._job) if self._job else None
