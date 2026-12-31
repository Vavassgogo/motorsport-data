"""Polite HTTP client: per-host rate limiting, retries, on-disk cache.

The cache matters twice over: it keeps Jolpica and friends well under their
rate limits, and GitHub Actions restores it between runs so a weekly build only
downloads what is new.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

USER_AGENT = "motorsport-data/0.1 (+https://github.com/Vavassgogo/motorsport-data)"

# Minimum seconds between requests to the same host.
# Jolpica: burst 4 req/s, sustained ~500 req/h for anonymous clients.
_HOST_INTERVAL = {"api.jolpi.ca": 7.5, "en.wikipedia.org": 2.0, "www.fia.com": 2.0, "api.fia.com": 2.0, "formel3guide.com": 1.0,
                  "www.touringcars.net": 1.0, "superformula.net": 1.0, "www.f1academy.com": 1.0,
                  "www.gt-world-challenge-europe.com": 0.7, "www.suzukacircuit.jp": 1.0,
                  "media.adac-motorsport.de": 1.0, "www.speedsport-magazine.com": 1.0}
_DEFAULT_INTERVAL = 0.2
_last_hit: dict[str, float] = {}

CACHE_DIR = Path(os.environ.get("MSDATA_CACHE", ".cache/http"))


class FetchError(RuntimeError):
    pass


def _cache_path(url: str) -> Path:
    h = hashlib.sha1(url.encode()).hexdigest()
    return CACHE_DIR / h[:2] / h


# Set by the builder while it refetches a session whose source was incomplete last
# time: the cached copy is the incomplete one, so it must not be read (it is rewritten).
BYPASS_CACHE_READS = False


# Listings for the current season (calendars, standings pages, result indexes) change
# as the season runs; documents (PDF, CSV) and anything naming a past season don't.
LISTING_MAX_AGE_S = 20 * 3600


def is_stable(url: str, this_year: int | None = None) -> bool:
    """True when a cached copy of this URL can be kept for good."""
    import datetime as dt
    import re
    this_year = this_year or dt.date.today().year
    low = url.lower().split("?")[0]
    if low.endswith((".pdf", ".csv")):
        return True
    # A year stands on its own ("/2019/", "2019_Formula"), never inside an ID ("c27c1906").
    years = [int(y) for y in re.findall(r"(?<![0-9A-Za-z])(19\d\d|20\d\d)(?![0-9A-Za-z])", url)]
    return bool(years) and max(years) < this_year


def fetch(url: str, *, cache: bool = True, retries: int = 4, timeout: int = 60, body_of_404: bool = False) -> bytes:
    """GET a URL and return the body. `cache=False` for data that can still change.
    `body_of_404`: for sites that answer a full page with status 404 (touringcars.net)."""
    path = _cache_path(url)
    if cache and path.exists() and not BYPASS_CACHE_READS:
        if is_stable(url) or time.time() - path.stat().st_mtime < LISTING_MAX_AGE_S:
            return path.read_bytes()

    host = urlparse(url).netloc
    wait = _HOST_INTERVAL.get(host, _DEFAULT_INTERVAL) - (time.monotonic() - _last_hit.get(host, 0))
    if wait > 0:
        time.sleep(wait)

    delay = 2.0
    for attempt in range(retries + 1):
        _last_hit[host] = time.monotonic()
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read()
            break
        except urllib.error.HTTPError as e:
            if e.code == 404 and body_of_404:
                body = e.read()
                break
            if e.code == 404:
                raise FetchError(f"404 {url}") from e
            if attempt == retries or e.code not in (429, 500, 502, 503, 504):
                raise FetchError(f"HTTP {e.code} {url}") from e
            retry_after = e.headers.get("Retry-After")
            time.sleep(float(retry_after) if retry_after and retry_after.isdigit() else delay)
            delay *= 2
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt == retries:
                raise FetchError(f"{e} {url}") from e
            time.sleep(delay)
            delay *= 2

    if cache:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
    return body


def fetch_json(url: str, **kw) -> object:
    return json.loads(fetch(url, **kw))
