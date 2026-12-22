"""Work out the SAP system's clock offset from this machine, so nobody has to.

SU53 and /IWFND/ERROR_LOG print times on the SAP system's clock, which is
usually in a different time zone from the machine running the tests. The suite
compares those times with the wall clock around the test step, so it needs
(SAP time - local time) in minutes.

SAP publishes its own time zone, unauthenticated, at `/sap/public/info`
(`RFCTZONE`: seconds west of UTC; `RFCDAYST`: `X` while daylight saving is on).
This module reads that and compares it with this machine's current UTC offset,
which already accounts for the local daylight-saving state.

What it cannot see is clock *drift* (a server minutes fast or slow). That is what
the padding around the window (`FIORI_SU53_TOLERANCE_MINUTES`) absorbs.

FIORI_SYSTEM_TZ_OFFSET_MINUTES = auto (or unset) -> detect;
                                a number         -> use it, and say so if it
                                                    disagrees with what SAP reports.
"""

from __future__ import annotations

import re
import ssl
import urllib.request
from datetime import datetime, timedelta
from urllib.parse import urlparse

INFO_PATH = "/sap/public/info"
_cache: dict[str, int | None] = {}
_noted: set[str] = set()


def parse_info(body: str) -> int | None:
    """The system's UTC offset in minutes, east positive, from the info document."""
    zone = re.search(r"<RFCTZONE>\s*(-?\d+)\s*</RFCTZONE>", body)
    if not zone:
        return None
    dst = re.search(r"<RFCDAYST>\s*(\S*)\s*</RFCDAYST>", body)
    seconds_east = -int(zone.group(1)) + (3600 if dst and dst.group(1).upper() == "X" else 0)
    return seconds_east // 60


def local_utc_offset_minutes(now: datetime | None = None) -> int:
    offset = (now or datetime.now().astimezone()).utcoffset() or timedelta(0)
    return int(offset.total_seconds() // 60)


def detect(url: str, timeout: float = 10.0, now: datetime | None = None) -> int | None:
    """(SAP time - local time) in minutes for the system at `url`, or None if unknown."""
    parts = urlparse(url)
    if not parts.scheme.startswith("http") or not parts.netloc:
        return None
    origin = f"{parts.scheme}://{parts.netloc}"
    if origin in _cache and now is None:
        return _cache[origin]
    result: int | None = None
    try:
        context = ssl.create_default_context()
        context.check_hostname = False  # an internal CA is common; this reads public info only
        context.verify_mode = ssl.CERT_NONE
        with urllib.request.urlopen(origin + INFO_PATH, context=context, timeout=timeout) as response:
            system_east = parse_info(response.read(20000).decode("utf-8", "replace"))
        if system_east is not None:
            result = system_east - local_utc_offset_minutes(now)
    except Exception:
        result = None
    if now is None:
        _cache[origin] = result
    return result


def effective_offset(config, url: str) -> int:
    """The offset to use: the configured number, else the detected one, else 0."""
    detected = detect(url)
    if getattr(config, "system_tz_auto", False):
        if detected is None and _origin(url) not in _noted:
            _noted.add(_origin(url))
            print("\n[clock] Could not read the SAP system's time zone from /sap/public/info; "
                  "assuming it matches this machine. Set FIORI_SYSTEM_TZ_OFFSET_MINUTES "
                  "(system minus local, in minutes) if SU53 times look off.", flush=True)
        return detected if detected is not None else 0
    explicit = config.system_tz_offset_minutes
    if detected is not None and detected != explicit and url and _origin(url) not in _noted:
        _noted.add(_origin(url))
        print(f"\n[clock] FIORI_SYSTEM_TZ_OFFSET_MINUTES={explicit}, but the SAP system reports "
              f"{detected}. Set it to 'auto' (or remove it) to follow the system.", flush=True)
    return explicit


def _origin(url: str) -> str:
    p = urlparse(url)
    return f"{p.scheme}://{p.netloc}"
