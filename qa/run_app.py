"""Run the real app server against the fake iCloud in qa/fake_icloud.py.

    python qa/run_app.py --home /tmp/qa-home --port 8822

The app is exactly what ships, except `pyicloud.PyiCloudService` is the fake.
"""

import argparse
import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fake_icloud  # noqa: E402

fake_icloud.build()
mod = types.ModuleType("pyicloud")
mod.PyiCloudService = fake_icloud.PyiCloudService
sys.modules["pyicloud"] = mod
consts = types.ModuleType("pyicloud.services.photos.constants")


class DirectionEnum:
    ASCENDING = "ASCENDING"


consts.DirectionEnum = DirectionEnum
sys.modules["pyicloud.services"] = types.ModuleType("pyicloud.services")
sys.modules["pyicloud.services.photos"] = types.ModuleType("pyicloud.services.photos")
sys.modules["pyicloud.services.photos.constants"] = consts
mappers = types.ModuleType("pyicloud.services.photos.mappers")
mappers.record_name = lambda r: r["recordName"]
mappers.record_field_value = lambda r, f: r["fields"].get(f, {}).get("value")
sys.modules["pyicloud.services.photos.mappers"] = mappers

import uvicorn  # noqa: E402

from photocleaner import server  # noqa: E402

p = argparse.ArgumentParser()
p.add_argument("--home", required=True)
p.add_argument("--port", type=int, default=8822)
a = p.parse_args()
home = Path(a.home)
home.mkdir(parents=True, exist_ok=True)
server.data_dir = lambda: home  # use the QA folder instead of ~/.icloud-photo-cleaner
app = server.create_app(token="qa")
uvicorn.run(app, host="127.0.0.1", port=a.port, log_level="warning")
