# iCloud Photo Cleaner

A small desktop app for Mac and Windows that lets you browse, sort and filter your iCloud Photos, then delete many at once, safely.

It runs entirely on your own computer. It opens in your web browser at a private local address, talks to Apple directly, and never sends your photos or password anywhere else.

## What it does

- Shows your whole iCloud library as a thumbnail grid
- Sorts by date taken, date added, size or file name
- Filters by type (photos, videos, Live Photos, screenshots), album, "not in any album", date range, file size, file type and file name
- Finds likely duplicates (same size, dimensions and capture time) and can select every extra copy while keeping one
- Selects in bulk: click, Shift+click for a range, or "Select all matching" for everything the filters show
- **Albums:** creates new iCloud albums and adds the selected photos to them. Albums show up in Photos on all your devices; photos stay in your library and take no extra space.
- **AI search:** each photo is looked at once and tagged (dog, receipt, screenshot, beach and so on), and any text in it is read. Then search for "dogs", "receipts" or words from a meme, combine that with the other filters, and select, album or delete the results. On a Mac this runs for free on your computer with Apple's built-in recognition; Claude is an optional paid alternative.
- **Memes:** searching "memes" also brings up every picture and video saved from social media or other apps (TikTok and Instagram videos, saved images), even before analysis. There's also a **Saved from apps** quick view. It's a best guess from the file type, size and whether it has a location, since iCloud doesn't record which app saved a file.
- **Preview:** double-click a photo (or press Space) to see it big or play a video; arrow keys step through, and you can select, add to an album or delete from there.
- **Rename albums by date:** adds the month and year (or range) the photos were taken to every album you made, after taking out any date already in the name. You see every old and new name first, can untick any, and can undo.
- Deletes in bulk, with several layers of protection (below)

## AI search setup

**On a Mac (free):** click **Analyze photos…** and Start. "On this Mac, free" is chosen by default. Nothing is sent anywhere, and videos are included using their preview frame.

**With Claude (paid, optional, also works on Windows):**
1. Get an API key at [console.anthropic.com](https://console.anthropic.com). Usage is billed to that account.
2. In **Analyze photos…**, pick a Claude model and paste the key. It's saved in a private file in the app's folder (only you can read it).
3. The dialog shows the estimated cost before you start. Rough costs per 10,000 photos: Claude Opus 5.5 about $19, Sonnet 5.5 about $10, Haiku 5.5 about $0.50. Only small thumbnails are sent, and videos are skipped.

Each photo is analyzed once and results are saved on your computer, so searching afterwards is free.

## Safety

- **Dry run is on every time you start the app.** In dry run a delete only shows exactly what would be deleted and writes a log, but nothing changes in iCloud.
- Turn dry run off with the switch at the top (it asks you to confirm once).
- Every delete shows a review screen first (count, total size, date range, thumbnails) then asks a plain Yes / No question. "No" is the default.
- Deletes run in small batches with a pause between them, and you can stop at any time.
- Every item is written to a log file (CSV) in `~/.icloud-photo-cleaner/logs` (on Windows: `C:\Users\<you>\.icloud-photo-cleaner\logs`).
- Deleted items go to **Recently Deleted** in iCloud, where Apple keeps them for about 30 days. You can recover them from the Photos app or icloud.com during that time.
- Your password is never stored. After you sign in, Apple's session token is kept in `~/.icloud-photo-cleaner/session`, so the app signs you back in by itself next time (until Apple expires the session, usually after a couple of months). Click **Sign out** to remove it.
- The app only accepts connections from your own computer and uses a secret per-launch key, so other websites can't control it.

**Try the demo library first.** The sign-in screen has a "Try the demo library" button that loads 630 fake items so you can try every feature, including real deletes, with zero risk.

## Running it

### Option A: download the ready-made app
Open the latest run under **Actions → Test and build** on GitHub and download `iCloudPhotoCleaner-mac` or `iCloudPhotoCleaner-windows`.

Download from the [Releases page](../../releases/latest):

- **Mac:** `iCloud-Photo-Cleaner-mac-apple-silicon.dmg` (M1 or newer) or `...-intel.dmg` (older Macs). Open it and drag **iCloud Photo Cleaner** into **Applications**. The first time, right-click the app and choose **Open** (it isn't signed with a paid Apple developer certificate, so macOS asks once). If macOS says it "is damaged", run `xattr -cr "/Applications/iCloud Photo Cleaner.app"` in Terminal.
- **Windows:** `iCloudPhotoCleaner.exe`. If SmartScreen warns you, choose **More info → Run anyway**.

The app opens in its own window. Close the window to quit.

**Updates:** when a new version is published, the app shows a banner (it checks on launch and every few hours while open, or click **Check for update** at the top any time). Click **Update and restart** and it downloads and installs the new version by itself. (Publishing a new version is automatic: bump `__version__` in `photocleaner/__init__.py` and push to `main`; GitHub builds the installers and creates the release.)

### Option B: run from the source
Needs Python 3.10 or newer from [python.org](https://www.python.org/downloads/).

- **Mac:** double-click `start-mac.command`
- **Windows:** double-click `start-windows.bat`

The first run takes about a minute to set things up.

## Signing in

If sign-in fails, the app now shows Apple's actual reason. A detailed log is kept in `~/.icloud-photo-cleaner/app.log`.


Use your Apple ID email and password, then enter the 6 digit code Apple sends to your devices.

If you use **Advanced Data Protection**, turn on **Access iCloud Data on the Web** first: on your iPhone go to Settings, tap your name, then iCloud.

## Good to know

- This uses Apple's iCloud web service through the open source [pyicloud](https://pypi.org/project/pyicloud/) library. Apple doesn't offer an official API for this, so an Apple change could break the app until the library is updated.
- The first load of a large library fetches several pages at once and you can browse while it loads. After that the app opens instantly with a saved copy of the list (no photos are stored, only names, dates and sizes) and checks iCloud for changes in the background.
- Shared Libraries and Shared Albums aren't included; only your personal library is shown.

## For developers

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
python -m pytest -q          # all tests use the fake demo library, never a real account
python -m photocleaner       # start the app
```

Code layout:

| File | What it does |
| --- | --- |
| `photocleaner/sources.py` | iCloud adapter (pyicloud) and the fake demo library |
| `photocleaner/library.py` | In-memory index, filters, sorting, duplicate finder |
| `photocleaner/ai.py` | Claude photo tagging, cost estimate, tag search |
| `photocleaner/deleter.py` | Two-step plan/confirm delete, safe mode, batching, logs |
| `photocleaner/server.py` | Local API (127.0.0.1 only, token protected) |
| `photocleaner/static/` | The web interface |
