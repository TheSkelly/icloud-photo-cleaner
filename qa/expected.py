"""Independent expected counts for the fake library, for the UI check."""
import json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
import fake_icloud as f
f.build()
P = [p for p in f.STATE["photos"]]
al = {a.name: a for a in f.STATE["albums"]}
in_album = set()
for n in ("Vacation 2022", "Family", "Hikes"):
    in_album |= {p.id for p in al[n]._members}
from datetime import date
d1, d2 = date(2020, 3, 1), date(2020, 6, 30)
print(json.dumps({
    "all": len(P),
    "image": sum(p.item_type == "image" for p in P),
    "movie": sum(p.item_type == "movie" for p in P),
    "live": sum(p.is_live_photo for p in P),
    "screenshot": sum(p.item_type == "image" and p.filename.endswith(".PNG") for p in P),
    "no_album": len(P) - len(in_album),
    "vacation": 60,
    "family": len(al["Family"]._members),
    "dates": sum(d1 <= p.asset_date.date() <= d2 for p in P),
    "min5": sum(p.size >= 5_000_000 for p in P),
    "max1": sum(p.size <= 1_000_000 for p in P),
    "mov": sum(p.filename.lower().endswith(".mov") for p in P),
    "text": sum("img_12" in p.filename.lower() for p in P),
}))
