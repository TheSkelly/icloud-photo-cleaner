# iCloud Photo Cleaner

A small desktop app for Mac and Windows that lets you browse, sort and filter your iCloud Photos, then delete many at once, safely.

It runs entirely on your own computer. It opens in your web browser at a private local address, talks to Apple directly, and never sends your photos or password anywhere else.

## What it does

- Shows your whole iCloud library as a thumbnail grid
- Sorts by date taken, date added, size or file name
- Filters by type (photos, videos, Live Photos, screenshots), album, date range, file size, file type and file name
- Finds likely duplicates (same size, dimensions and capture time) and can select every extra copy while keeping one
- Selects in bulk: click, Shift+click for a range, or "Select all matching" for everything the filters show
- Deletes in bulk, with several layers of protection (below)

## Safety

- **Safe mode is on every time you start the app.** In safe mode a delete is only a dry run: you see exactly what would be deleted and a log is written, but nothing changes in iCloud.
- Turning safe mode off needs you to type `REAL DELETES`.
- Every delete shows a review screen first (count, total size, date range, thumbnails) and needs you to type a phrase like `DELETE 214`.
- Deletes run in small batches with a pause between them, and you can stop at any time.
- Every item is written to a log file (CSV) in `~/.icloud-photo-cleaner/logs` (on Windows: `C:\Users\<you>\.icloud-photo-cleaner\logs`).
- Deleted items go to **Recently Deleted** in iCloud, where Apple keeps them for about 30 days. You can recover them from the Photos app or icloud.com during that time.
- Your password is never stored. After you sign in, Apple's session token is kept in `~/.icloud-photo-cleaner/session` so you don't need a 2FA code every time. Click **Sign out** or delete that folder to remove it.
- The app only accepts connections from your own computer and uses a secret per-launch key, so other websites can't control it.

**Try the demo library first.** The sign-in screen has a "Try the demo library" button that loads 630 fake items so you can try every feature, including real deletes, with zero risk.

## Running it

### Option A: download the ready-made app
Open the latest run under **Actions → Test and build** on GitHub and download `iCloudPhotoCleaner-mac` or `iCloudPhotoCleaner-windows`.

- **Mac:** unzip, then right-click `iCloudPhotoCleaner` and choose **Open** (the app isn't signed with an Apple developer certificate, so the first launch needs this).
- **Windows:** unzip and double-click `iCloudPhotoCleaner.exe`. If SmartScreen warns you, choose **More info → Run anyway**.

A small window opens and your browser shows the app. Close that window to quit.

### Option B: run from the source
Needs Python 3.10 or newer from [python.org](https://www.python.org/downloads/).

- **Mac:** double-click `start-mac.command`
- **Windows:** double-click `start-windows.bat`

The first run takes about a minute to set things up.

## Signing in

Use your Apple ID email and password, then enter the 6 digit code Apple sends to your devices.

If you use **Advanced Data Protection**, turn on **Access iCloud Data on the Web** first: on your iPhone go to Settings, tap your name, then iCloud.

## Good to know

- This uses Apple's iCloud web service through the open source [pyicloud](https://pypi.org/project/pyicloud/) library. Apple doesn't offer an official API for this, so an Apple change could break the app until the library is updated.
- Loading a very large library (tens of thousands of items) takes a few minutes the first time. You can start browsing while it loads.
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
| `photocleaner/deleter.py` | Two-step plan/confirm delete, safe mode, batching, logs |
| `photocleaner/server.py` | Local API (127.0.0.1 only, token protected) |
| `photocleaner/static/` | The web interface |
