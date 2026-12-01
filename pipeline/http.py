"""Polite HTTP helpers shared by every fetch module: retries with backoff, streamed
downloads that never leave a half file behind, and JSON GETs."""

import logging
import time
from pathlib import Path

import requests

from pipeline.hints import Sleep

RETRY_WAITS = (5, 20, 60, 180)      # seconds, on 429 / 5xx / connection errors
CHUNK = 1024 * 1024                 # stream 1 MB at a time: never holds a file in memory
DEFAULT_UA = "finance-agent data pipeline (portfolio project)"

log = logging.getLogger("http")


class AccessDenied(RuntimeError):
    """The server refused access (403); retrying will not help."""


class SourceDown(RuntimeError):
    """Too many failures in a row: the source or the network is down. The step stops instead of
    trying every remaining item (each failure costs minutes of retries)."""


NETWORK_ERRORS = (requests.ConnectionError, requests.Timeout, requests.HTTPError)


class Streak:
    """Counts failures in a row in a download loop; `limit` of them raise SourceDown. A success
    resets the count, so a few items without data (normal) never stop a run."""

    def __init__(self, limit: int, source: str):
        self.limit, self.source, self.n = limit, source, 0

    def ok(self) -> None:
        self.n = 0

    def failed(self, err: object = None) -> None:
        self.n += 1
        if self.n >= self.limit:
            raise SourceDown(f"{self.source}: {self.n} failures in a row (last: {err}); the source or the network is down")


def make_session(user_agent: str = DEFAULT_UA) -> requests.Session:
    session = requests.Session()
    session.headers.update({"User-Agent": user_agent, "Accept-Encoding": "gzip, deflate"})
    return session


def _check(r: requests.Response, url: str) -> None:
    if r.status_code == 403:
        raise AccessDenied(f"403 Forbidden for {url}")
    if r.status_code == 429 or r.status_code >= 500:
        raise requests.HTTPError(f"HTTP {r.status_code}")
    r.raise_for_status()


def _with_retries(action, label: str, sleep, waits: tuple[int, ...] = RETRY_WAITS):
    for attempt, wait in enumerate((*waits, None), start=1):
        try:
            return action()
        # a stream cut halfway (ChunkedEncodingError: 2026-11-29, companyfacts.zip broke at 576 of 1,430 MB and the
        # whole update stopped) is retried like a dropped connection
        except (requests.ConnectionError, requests.Timeout, requests.HTTPError,
                requests.exceptions.ChunkedEncodingError) as e:
            if wait is None:
                raise
            log.warning("%s: %s (attempt %d), retrying in %ss", label, e, attempt, wait)
            sleep(wait)


def get_json(session: requests.Session, url: str, sleep: Sleep = time.sleep) -> dict | None:
    """GET a JSON document; returns None on 404."""
    def action():
        r = session.get(url, timeout=60)
        if r.status_code == 404:
            return None
        _check(r, url)
        return r.json()
    return _with_retries(action, url, sleep)


def download(session: requests.Session, url: str, dest: Path, refresh: bool = False,
             sleep: Sleep = time.sleep, waits: tuple[int, ...] = RETRY_WAITS) -> str:
    """Download url to dest. Returns 'skipped', 'downloaded' or 'missing' (404).
    refresh=True re-downloads files that change over time (e.g. daily FX rates). Shorter `waits` suit a source
    with a second source behind it: no point spending minutes on the first."""
    if dest.exists() and not refresh:
        return "skipped"
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")

    def action():
        try:
            with session.get(url, stream=True, timeout=60) as r:
                if r.status_code == 404:
                    return "missing"
                _check(r, url)
                with open(part, "wb") as f:
                    for chunk in r.iter_content(CHUNK):
                        f.write(chunk)
            part.replace(dest)          # only a complete file gets the real name
            return "downloaded"
        finally:
            part.unlink(missing_ok=True)
    return _with_retries(action, dest.name, sleep, waits)
