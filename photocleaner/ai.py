"""AI search: Claude looks at thumbnails once, tags them, and searches run on
those saved tags.

Only small thumbnails are sent, and only when you start "Analyze photos".
Results are cached on disk so each photo is analyzed once.
"""

from __future__ import annotations

import base64
import json
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

from pydantic import BaseModel

from .library import Library

MODELS = {
    # id: (label, input $/1M tokens, output $/1M tokens)
    "claude-opus-5-5": ("Claude Opus 5.5 (most accurate)", 4.00, 20.00),
    "claude-sonnet-5-5": ("Claude Sonnet 5.5 (balanced)", 2.00, 10.00),
    "claude-haiku-5-5": ("Claude Haiku 5.5 (cheapest)", 0.10, 0.50),
}
# Free option: Apple's own image recognition and text reading (the same
# engine the Photos app uses), run on this Mac. Nothing is sent anywhere.
LOCAL_MODEL = "on-device"
LOCAL_LABEL = "On this Mac, free (Apple's built-in recognition)"


def vision_available() -> bool:
    if sys.platform != "darwin":
        return False
    try:
        import Vision  # noqa: F401
        return hasattr(Vision, "VNRecognizeTextRequest") and hasattr(Vision, "VNClassifyImageRequest")
    except Exception:  # noqa: BLE001
        return False


def available_models() -> dict[str, tuple[str, float, float]]:
    out = {LOCAL_MODEL: (LOCAL_LABEL, 0.0, 0.0)} if vision_available() else {}
    out.update(MODELS)
    return out


def default_model() -> str:
    # Free when we can; otherwise the cheapest Claude model.
    return LOCAL_MODEL if vision_available() else "claude-haiku-5-5"


DEFAULT_MODEL = "claude-haiku-5-5"
BATCH = 12  # thumbnails per request
WORKERS = 4  # requests to Claude at the same time
FETCHERS = 8  # thumbnails downloaded from iCloud at the same time
EST_IN_TOKENS_PER_PHOTO = 260  # thumbnail + share of the prompt
EST_OUT_TOKENS_PER_PHOTO = 45
KEYRING_SERVICE = "icloud-photo-cleaner"

TAGS = [
    "meme", "screenshot", "text", "document", "receipt", "whiteboard",
    "selfie", "people", "group", "baby", "pet", "dog", "cat", "food", "drink",
    "landscape", "beach", "mountain", "city", "building", "car", "sky",
    "sunset", "nature", "flowers", "art", "drawing", "map", "chart",
    "qr-code", "duplicate-looking", "blurry", "dark", "accidental",
    "nsfw", "id-card", "ticket", "event", "sports", "holiday", "sign",
]

PROMPT = f"""You are helping someone tidy up their personal photo library.
You'll get {{n}} small thumbnails, labelled Image 1 to Image {{n}}.

For each image return:
- caption: under 15 words, plain description of what it shows
- tags: every tag from this list that clearly applies: {", ".join(TAGS)}.
  Use "meme" for internet memes, reaction images, joke images with captions,
  or screenshots of funny posts. Use "accidental" for pocket shots, floor or
  ceiling shots and similar mistakes. Use "blurry" for badly out of focus
  shots. You may add up to 3 extra short lowercase tags of your own.

Return one entry per image, in order, with its image number."""


class ImageTags(BaseModel):
    image: int
    caption: str
    tags: list[str]


class BatchTags(BaseModel):
    images: list[ImageTags]


def singular(word: str) -> str:
    w = word.lower().strip()
    for suf, rep in (("ies", "y"), ("ses", "s"), ("es", "e"), ("s", "")):
        if len(w) > 3 and w.endswith(suf) and not w.endswith("ss"):
            return w[: -len(suf)] + rep
    return w


def _words(text: str) -> list[str]:
    return [singular(w) for w in re.findall(r"[a-z0-9][a-z0-9-]*", text.lower())]


class KeyStore:
    """Keeps the Anthropic API key in a private file in the app's folder
    (readable only by you).

    Earlier versions used the Mac Keychain. An app that isn't signed by an
    Apple developer account makes macOS ask for your login password every
    time it reads the Keychain, and the app read it on every status check,
    so people got asked again and again. Now the Keychain is read at most
    once, to move an existing key into the file, and never again."""

    def __init__(self, home: Path | None = None) -> None:
        self._mem: str | None = None
        self._loaded = False
        self.file = home / "anthropic_key" if home else None
        self.marker = home / ".keychain_checked" if home else None

    def get(self) -> str | None:
        if self._loaded:
            return self._mem
        self._loaded = True
        if self.file is None:
            return self._mem
        try:
            self._mem = self.file.read_text("utf-8").strip() or None
        except OSError:
            self._mem = None
        if self._mem is None and self.marker is not None and not self.marker.exists():
            # One-time move from the Keychain. Mark first, so even if this
            # is cancelled or fails we never ask again.
            try:
                self.marker.parent.mkdir(parents=True, exist_ok=True)
                self.marker.write_text("1")
                import keyring
                old = keyring.get_password(KEYRING_SERVICE, "anthropic_api_key")
                if old:
                    self._write(old)
                    self._mem = old
            except Exception:  # noqa: BLE001
                pass
        return self._mem

    def set(self, key: str | None) -> bool:
        self._mem = key or None
        self._loaded = True
        if self.file is None:
            return True
        try:
            if key:
                self._write(key)
            else:
                self.file.unlink(missing_ok=True)
            return True
        except OSError:
            return False

    def _write(self, key: str) -> None:
        assert self.file is not None
        self.file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(key, "utf-8")
        try:
            tmp.chmod(0o600)
        except OSError:
            pass
        tmp.replace(self.file)


def claude_tagger(api_key: str, model: str) -> Callable[[list[bytes]], list[dict]]:
    """Returns a function: list of JPEG bytes -> list of {caption, tags}."""
    import anthropic

    client = anthropic.Anthropic(api_key=api_key, max_retries=4)

    def tag(images: list[bytes]) -> list[dict]:
        content: list[dict[str, Any]] = []
        for n, data in enumerate(images, 1):
            content.append({"type": "text", "text": f"Image {n}:"})
            content.append({
                "type": "image",
                "source": {"type": "base64", "media_type": _mime(data),
                           "data": base64.standard_b64encode(data).decode()},
            })
        content.append({"type": "text", "text": PROMPT.format(n=len(images))})
        response = client.messages.parse(
            model=model,
            max_tokens=4000,
            output_config={"effort": "low"},
            messages=[{"role": "user", "content": content}],
            output_format=BatchTags,
        )
        if response.stop_reason == "refusal" or response.parsed_output is None:
            return [{"caption": "", "tags": ["not-analyzed"]} for _ in images]
        out = [{"caption": "", "tags": ["not-analyzed"]} for _ in images]
        for it in response.parsed_output.images:
            if 1 <= it.image <= len(images):
                out[it.image - 1] = {
                    "caption": it.caption.strip(),
                    "tags": sorted({t.strip().lower() for t in it.tags if t.strip()}),
                }
        return out

    return tag


def _mime(data: bytes) -> str:
    if data[:8].startswith(b"\x89PNG"):
        return "image/png"
    if data[:4] == b"RIFF":
        return "image/webp"
    if data[:3] == b"GIF":
        return "image/gif"
    return "image/jpeg"


class _Stop(Exception):
    """A problem that more requests won't fix (bad key, no access)."""


class AIIndex:
    def __init__(self, library: Library, path: Path,
                 image_loader: Callable[[str], bytes | None] | None = None) -> None:
        self.library = library
        self.path = path
        # Gets a small JPEG for an item; the server passes one that reuses the
        # thumbnails already saved on disk.
        self.image_loader = image_loader or library.source.image_bytes
        self.tags: dict[str, dict] = {}
        self.job: dict[str, Any] | None = None
        self._cancel = threading.Event()
        self._lock = threading.Lock()
        self._load()

    # ---- persistence ---------------------------------------------------
    def _load(self) -> None:
        try:
            self.tags = json.loads(self.path.read_text("utf-8"))
        except Exception:  # noqa: BLE001
            self.tags = {}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.tags), "utf-8")
        tmp.replace(self.path)

    # ---- cost ----------------------------------------------------------
    def pending(self, ids: list[str], videos: bool = False) -> list[str]:
        """Items not analyzed yet. Videos are included (using their preview
        frame) only for the free on-device engine, to keep Claude costs down."""
        kinds = ("image", "movie") if videos else ("image",)
        return [i for i in ids if i not in self.tags
                and i in self.library.items and self.library.items[i].kind in kinds]

    @staticmethod
    def estimate(count: int, model: str) -> float:
        if model == LOCAL_MODEL:
            return 0.0
        _, cin, cout = MODELS[model]
        return count * (EST_IN_TOKENS_PER_PHOTO * cin + EST_OUT_TOKENS_PER_PHOTO * cout) / 1e6

    # ---- analysis ------------------------------------------------------
    def start(self, ids: list[str], tagger: Callable[[list[bytes]], list[dict]],
              model: str) -> dict[str, Any]:
        with self._lock:
            if self.job and self.job["state"] == "running":
                raise RuntimeError("Analysis is already running.")
            todo = self.pending(ids, videos=model == LOCAL_MODEL)
            self._cancel.clear()
            self.job = {"state": "running", "total": len(todo), "done": 0,
                        "failed": 0, "error": None, "model": model,
                        "started": time.time(), "notice": None}
        threading.Thread(target=self._run, args=(todo, tagger), daemon=True).start()
        return dict(self.job)

    def _run(self, todo: list[str], tagger) -> None:
        """Several batches at once: thumbnails are fetched in parallel, and a
        few requests to Claude run side by side. Tags are usable (and saved)
        as each batch finishes, so stopping and starting again loses nothing."""
        from concurrent.futures import ThreadPoolExecutor, as_completed

        job = self.job
        assert job is not None
        fetch_pool = ThreadPoolExecutor(max_workers=FETCHERS)
        last_save = time.monotonic()
        consecutive_failures = 0

        def fetch(item_id: str) -> bytes | None:
            try:
                return self.image_loader(item_id)
            except Exception:  # noqa: BLE001
                return None

        def do_batch(chunk: list[str]) -> tuple[int, int]:
            if self._cancel.is_set():
                return 0, 0
            datas = list(fetch_pool.map(fetch, chunk))
            pairs = [(i, d) for i, d in zip(chunk, datas) if d]
            missing = len(chunk) - len(pairs)
            if not pairs:
                return len(chunk), missing
            for attempt in range(6):
                if self._cancel.is_set():
                    return 0, 0
                try:
                    results = tagger([d for _, d in pairs])
                    break
                except Exception as exc:  # noqa: BLE001
                    name = exc.__class__.__name__
                    if name in ("AuthenticationError", "PermissionDeniedError", "NotFoundError"):
                        raise _Stop(_friendly(exc)) from exc
                    if name == "RateLimitError" or name == "OverloadedError" or \
                            getattr(exc, "status_code", 0) in (429, 529):
                        job["notice"] = "Anthropic asked us to slow down; continuing in a moment."
                        time.sleep(min(60, 10 * (attempt + 1)))
                        continue
                    if attempt >= 1:
                        raise
                    time.sleep(3)
            else:
                raise RuntimeError("Anthropic kept asking us to slow down.")
            job["notice"] = None
            with self._lock:
                # Swap in a new dict so searches reading the old one never see
                # it change size mid-loop.
                tags = dict(self.tags)
                for (item_id, _), res in zip(pairs, results):
                    tags[item_id] = res
                self.tags = tags
            return len(chunk), missing

        try:
            chunks = [todo[i:i + BATCH] for i in range(0, len(todo), BATCH)]
            with ThreadPoolExecutor(max_workers=WORKERS) as pool:
                futures = [pool.submit(do_batch, c) for c in chunks]
                for fut in as_completed(futures):
                    try:
                        done, missing = fut.result()
                        consecutive_failures = 0
                    except _Stop:
                        self._cancel.set()
                        raise
                    except Exception as exc:  # noqa: BLE001
                        consecutive_failures += 1
                        done, missing = BATCH, BATCH
                        if consecutive_failures >= 5:
                            self._cancel.set()
                            raise RuntimeError(_friendly(exc)) from exc
                    job["done"] += done
                    job["failed"] += missing
                    if time.monotonic() - last_save > 15:
                        with self._lock:
                            self._save()
                        last_save = time.monotonic()
            with self._lock:
                self._save()
            job["state"] = "cancelled" if self._cancel.is_set() else "done"
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                self._save()
            job["state"] = "error"
            job["error"] = str(exc) if isinstance(exc, (_Stop, RuntimeError)) else _friendly(exc)
        finally:
            fetch_pool.shutdown(wait=False, cancel_futures=True)

    def cancel(self) -> None:
        self._cancel.set()

    def status(self) -> dict[str, Any]:
        analyzed = sum(1 for i, it in self.library.items.items()
                       if i in self.tags and it.kind == "image")
        images = sum(1 for i in self.library.items.values() if i.kind == "image")
        job = dict(self.job) if self.job else None
        if job and job["state"] == "running" and job["done"]:
            elapsed = time.time() - job["started"]
            rate = job["done"] / max(elapsed, 1)
            job["per_minute"] = round(rate * 60)
            job["eta_seconds"] = round((job["total"] - job["done"]) / rate) if rate else None
        return {"job": job, "analyzed": analyzed, "images": images}

    # ---- search --------------------------------------------------------
    def match(self, query: str) -> dict[str, float]:
        """Ids whose tags or caption match the query, with a score."""
        terms = _words(query)
        if not terms:
            return {}
        hits: dict[str, float] = {}
        for item_id, t in self.tags.items():
            tagset = {singular(x) for x in t.get("tags", [])}
            tagwords = {w for x in tagset for w in _words(x)}
            cap = set(_words(t.get("caption", ""))) | set(_words(t.get("text", "")))
            score = 0.0
            for term in terms:
                if term in tagset or term in tagwords:
                    score += 2
                elif term in cap:
                    score += 1
                else:
                    score = 0
                    break
            if score:
                hits[item_id] = score
        return hits


# Apple's labels that mean the same as words people search for.
LABEL_ALIASES = {
    "canine": "dog", "puppy": "dog", "feline": "cat", "kitten": "cat",
    "adult": "people", "child": "people", "people": "people", "crowd": "people",
    "sunset_sunrise": "sunset", "foodpie": "food", "structure": "building",
    "document": "document", "screenshot": "screenshot", "receipt": "receipt",
}
RECEIPT_WORDS = {"total", "subtotal", "tax", "receipt", "change", "cash", "visa",
                 "mastercard", "amount", "balance", "qty", "invoice"}


def vision_tagger() -> Callable[[list[bytes]], list[dict]]:
    """Tags images on this Mac with Apple's Vision framework: what's in the
    picture (about 1,300 kinds of things) and any text in it. Free and private."""
    import objc
    import Vision
    from Foundation import NSData

    def one(data: bytes) -> dict:
        with objc.autorelease_pool():
            ns = NSData.dataWithBytes_length_(data, len(data))
            handler = Vision.VNImageRequestHandler.alloc().initWithData_options_(ns, None)
            classify = Vision.VNClassifyImageRequest.alloc().init()
            ocr = Vision.VNRecognizeTextRequest.alloc().init()
            ocr.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
            ocr.setUsesLanguageCorrection_(True)
            ok = handler.performRequests_error_([classify, ocr], None)
            if isinstance(ok, tuple):
                ok = ok[0]
            if not ok:
                return {"caption": "", "tags": ["not-analyzed"]}
            labels = [(str(o.identifier()), float(o.confidence()))
                      for o in (classify.results() or []) if float(o.confidence()) >= 0.3]
            labels.sort(key=lambda x: -x[1])
            lines = []
            for o in (ocr.results() or []):
                cands = o.topCandidates_(1)
                if cands and len(cands):
                    lines.append(str(cands[0].string()))
        return _local_tags(labels[:10], lines)

    def tag(images: list[bytes]) -> list[dict]:
        return [one(d) for d in images]

    return tag


def _local_tags(labels: list[tuple[str, float]], lines: list[str]) -> dict:
    tags: set[str] = set()
    for ident, _ in labels:
        tags.add(ident.replace("_", " "))
        if ident in LABEL_ALIASES:
            tags.add(LABEL_ALIASES[ident])
        for w in ident.split("_"):
            if w in LABEL_ALIASES:
                tags.add(LABEL_ALIASES[w])
    text = " ".join(lines).strip()
    words = _words(text)
    if len(words) >= 3:
        tags.add("text")
    if len(RECEIPT_WORDS & set(words)) >= 2:
        tags.add("receipt")
    if len(words) >= 40:
        tags.add("document")
    nice = [i.replace("_", " ") for i, _ in labels[:3]]
    caption = ", ".join(nice)
    if words:
        caption += (" with text: " if caption else "Text: ") + "“" + " ".join(text.split()[:12]) + "”"
    return {"caption": caption, "tags": sorted(tags) or ["nothing-recognized"], "text": text[:600]}


def _friendly(exc: Exception) -> str:
    name = exc.__class__.__name__
    if name == "AuthenticationError":
        return "Anthropic rejected the API key. Check it in AI settings."
    if name == "PermissionDeniedError":
        return "This API key can't use that model."
    if name == "RateLimitError":
        return "Anthropic rate limit reached. Try again in a few minutes."
    if name == "APIConnectionError":
        return "Couldn't reach Anthropic. Check your internet connection."
    return str(exc) or name


def demo_tagger(images: list[bytes]) -> list[dict]:
    """Stand-in for Claude used by the demo library and tests."""
    out = []
    for data in images:
        tag = data.decode().split(":", 1)[1]
        out.append({"caption": f"A {tag} picture", "tags": [tag]})
    time.sleep(0.01)
    return out
