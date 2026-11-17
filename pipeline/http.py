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


def _with_retries(action, label: str, sleep):
    for attempt, wait in enumerate((*RETRY_WAITS, None), start=1):
        try:
            return action()
        except (requests.ConnectionError, requests.Timeout, requests.HTTPError) as e:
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
             sleep: Sleep = time.sleep) -> str:
    """Download url to dest. Returns 'skipped', 'downloaded' or 'missing' (404).
    refresh=True re-downloads files that change over time (e.g. daily FX rates)."""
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
    return _with_retries(action, dest.name, sleep)
