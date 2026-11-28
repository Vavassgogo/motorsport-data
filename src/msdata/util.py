from __future__ import annotations

import re
import unicodedata


def slug(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    text = re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-").lower()
    return text or "event"


_CLOCK = re.compile(r"^(?:(\d+):)?(?:(\d+)[:'])?(\d+(?:\.\d+)?)$")


def parse_clock(text: str | None) -> float | None:
    """'1:42:06.304', "1'53.624", '53.624', '+5.2' -> seconds. None if unparseable."""
    if text is None:
        return None
    t = str(text).strip().lstrip("+").replace('"', "")
    if not t:
        return None
    m = _CLOCK.match(t)
    if not m:
        return None
    h, mnt, s = m.groups()
    if h is not None and mnt is None:      # 'm:ss.sss' matched as h + s
        h, mnt = None, h
    return (int(h or 0) * 3600) + (int(mnt or 0) * 60) + float(s)
