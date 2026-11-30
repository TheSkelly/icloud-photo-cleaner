"""Rename albums to "<name> MONTH YEAR" from the date of their earliest photo.

Any date already in an album's name (a year, a month, 03/2022, Dec 2021,
2022-03-14 ...) is taken out first, so every album ends up in one style.
Nothing is renamed without a preview, and every run can be undone.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Iterable

FORMATS = {
    "MONTH yyyy": "MARCH 2022",
    "month yyyy": "March 2022",
    "mm/yyyy": "03/2022",
    "mon yyyy": "Mar 2022",
    "yyyy-mm": "2022-03",
}
DEFAULT_FORMAT = "MONTH yyyy"

MONTHS = ["January", "February", "March", "April", "May", "June", "July",
          "August", "September", "October", "November", "December"]
_MON = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?"
_Y = r"(?:19|20)\d{2}"
_M = r"(?:0?[1-9]|1[0-2])"
_D = r"(?:0?[1-9]|[12]\d|3[01])"
_SEP = r"[/\\.\-_]"
_DATE_PATTERNS = [
    rf"{_Y}{_SEP}{_M}{_SEP}{_D}",          # 2022-03-14
    rf"{_M}{_SEP}{_D}{_SEP}(?:{_Y}|\d{{2}})",  # 03/14/2022, 3-14-22
    rf"{_Y}{_SEP}{_M}",                     # 2022-03
    rf"{_M}{_SEP}{_Y}",                     # 03/2022
    rf"{_MON}\s+{_D}(?:st|nd|rd|th)?,?\s+{_Y}",  # March 14, 2022
    rf"{_MON}\s*[-–]\s*{_MON}\s*,?\s*'?{_Y}",  # Jun-Jul 2023
    rf"{_MON}\s*,?\s*'?{_Y}",               # Dec 2021, Dec'2021
    rf"{_MON}\s*'\d{{2}}",                  # Dec '21
    rf"{_Y}",                               # 2021
    rf"'\d{{2}}",                           # '22
]
# A month name on its own ("March Madness", "June's party") is left alone;
# it's only removed when it comes with a year.
# A date range like "Dec 2021 - Jan 2022" or "2019-2020": the dash joins two dates.
_ONE = "(?:" + "|".join(_DATE_PATTERNS) + ")"
_DATE_RE = re.compile(rf"(?<![A-Za-z0-9']){_ONE}(?:\s*(?:-|–|—|to|thru|through)\s*{_ONE})?(?![A-Za-z0-9])", re.I)


def strip_dates(name: str) -> str:
    """The album name with any dates, years or month names taken out."""
    out = _DATE_RE.sub(" ", name)
    out = re.sub(r"\(\s*\)|\[\s*\]", " ", out)          # empty brackets left behind
    out = re.sub(r"\s+", " ", out)
    out = re.sub(r"(?:\s*[-–—_,:|/\\.]\s*)+$", "", out)  # dangling separators at the end
    out = re.sub(r"^(?:\s*[-–—_,:|/\\.]\s*)+", "", out)  # and at the start
    out = re.sub(r"\s+([-–—])\s+(?=[-–—])", " ", out)
    return out.strip()


def _label(d: datetime, fmt: str) -> str:
    if fmt == "MONTH yyyy":
        return f"{MONTHS[d.month - 1].upper()} {d.year}"
    if fmt == "month yyyy":
        return f"{MONTHS[d.month - 1]} {d.year}"
    if fmt == "mon yyyy":
        return f"{MONTHS[d.month - 1][:3]} {d.year}"
    if fmt == "yyyy-mm":
        return f"{d.year}-{d.month:02d}"
    return f"{d.month:02d}/{d.year}"


def date_label(dates: Iterable[datetime], fmt: str = DEFAULT_FORMAT, use_range: bool = False) -> str | None:
    """Month/year for a set of photo dates. By default the month of the
    earliest photo. With use_range, a range from first to last month
    (ignoring a few stray photos at either end of big albums)."""
    ds = sorted(d.astimezone() if d.tzinfo else d for d in dates)
    if not ds:
        return None
    if not use_range:
        return _label(ds[0], fmt)
    if len(ds) >= 20:  # drop the oldest and newest 5% so one stray photo doesn't stretch the range
        cut = len(ds) // 20
        ds = ds[cut: len(ds) - cut]
    first, last = ds[0], ds[-1]
    if (first.year, first.month) == (last.year, last.month):
        # One month: the month most of the photos are from.
        months: dict[tuple[int, int], int] = {}
        for d in ds:
            months[(d.year, d.month)] = months.get((d.year, d.month), 0) + 1
        y, m = max(months, key=lambda k: (months[k], k))
        return _label(datetime(y, m, 1), fmt)
    if fmt == "MONTH yyyy" and first.year == last.year:
        return f"{MONTHS[first.month - 1].upper()}-{MONTHS[last.month - 1].upper()} {first.year}"
    if fmt == "month yyyy" and first.year == last.year:
        return f"{MONTHS[first.month - 1]}-{MONTHS[last.month - 1]} {first.year}"
    if fmt == "mon yyyy" and first.year == last.year:
        return f"{MONTHS[first.month - 1][:3]}-{MONTHS[last.month - 1][:3]} {first.year}"
    return f"{_label(first, fmt)}-{_label(last, fmt)}"


def new_name(old: str, dates: Iterable[datetime], fmt: str = DEFAULT_FORMAT,
             use_range: bool = False) -> str | None:
    label = date_label(dates, fmt, use_range)
    if label is None:
        return None
    base = strip_dates(old)
    return f"{base} {label}".strip()
