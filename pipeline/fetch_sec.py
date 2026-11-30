"""Download SEC bulk files: the quarterly Financial Statement Data Sets and companyfacts.zip.

Run from the repo root:
    python -m pipeline.fetch_sec                    # quarterly ZIPs 2021q1 -> latest
    python -m pipeline.fetch_sec --start 2024q1     # a narrower range
    python -m pipeline.fetch_sec --companyfacts     # also the ~1.2 GB companyfacts.zip
    python -m pipeline.fetch_sec --dry-run          # show what would be downloaded
    python -m pipeline.fetch_sec --companyfacts --refresh   # update (D55): companyfacts.zip again

The SEC requires a User-Agent with a name and contact email (no account or key).
Set it once:  setx SEC_USER_AGENT "Your Name your@email.com"

Safe to re-run: finished files are skipped; an interrupted download never leaves a
half file that looks complete.
"""

import argparse
import logging
import os
import sys
import time
from datetime import date

from pipeline import logs, paths
from pipeline.hints import Session
from pipeline.http import AccessDenied, download, make_session

QUARTERLY_URL = "https://www.sec.gov/files/dera/data/financial-statement-data-sets/{q}.zip"
COMPANYFACTS_URL = "https://www.sec.gov/Archives/edgar/daily-index/xbrl/companyfacts.zip"
TICKERS_URL = "https://www.sec.gov/files/company_tickers_exchange.json"   # official CIK <-> ticker <-> exchange
RAW_DIR = paths.RAW_SEC
PAUSE_SECONDS = 1.0                 # between files; far below the SEC's 10 requests/second

log = logging.getLogger("fetch_sec")


class SecAccessError(RuntimeError):
    """The SEC refused access (usually a missing or rejected User-Agent)."""


def quarters(start: str, end: str) -> list[str]:
    """All quarter labels from start to end inclusive, e.g. quarters('2025q4', '2026q2')."""
    (y, q), (end_y, end_q) = _parse(start), _parse(end)
    out = []
    while (y, q) <= (end_y, end_q):
        out.append(f"{y}q{q}")
        y, q = (y + 1, 1) if q == 4 else (y, q + 1)
    return out


def _parse(label: str) -> tuple[int, int]:
    year, quarter = label.lower().split("q")
    if not 1 <= int(quarter) <= 4:
        raise ValueError(f"bad quarter: {label}")
    return int(year), int(quarter)


def last_finished_quarter(today: date) -> str:
    """The quarter before the current one. The SEC publishes a quarter's file a few days
    after it ends, so the very latest may not exist yet; a 404 for it is expected."""
    q = (today.month - 1) // 3 + 1
    return f"{today.year - 1}q4" if q == 1 else f"{today.year}q{q - 1}"


def user_agent_from_env() -> str | None:
    """SEC_USER_AGENT from the environment; on Windows also from the user's saved
    variables (set with setx), so a terminal opened before setx still finds it."""
    value = os.environ.get("SEC_USER_AGENT")
    if not value and sys.platform == "win32":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
                value = winreg.QueryValueEx(key, "SEC_USER_AGENT")[0]
        except OSError:
            value = None
    return value


def sec_session(user_agent: str | None) -> Session:
    if not user_agent or "@" not in user_agent:
        raise SecAccessError(
            "SEC_USER_AGENT is not set (or has no email). The SEC blocks downloads without it.\n"
            '  Set it once:  setx SEC_USER_AGENT "Your Name your@email.com"\n'
            "  then open a new terminal."
        )
    return make_session(user_agent)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--start", default="2021q1")
    p.add_argument("--end", default=last_finished_quarter(date.today()))
    p.add_argument("--companyfacts", action="store_true", help="also download companyfacts.zip (~1.2 GB)")
    p.add_argument("--refresh", action="store_true", help="update (D55): download companyfacts.zip again (it changes daily)")
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args(argv)
    logs.setup()

    jobs = [(QUARTERLY_URL.format(q=q), RAW_DIR / "quarterly" / f"{q}.zip") for q in quarters(args.start, args.end)]
    if args.refresh:
        # D106: an update asks only for quarters supplement_sec has not read yet (the cloud keeps no quarterly ZIPs;
        # their facts are in its cache); the universe rebuild (no --refresh) still downloads every quarter it lacks
        from pipeline.supplement_sec import scanned
        done = scanned()
        jobs = [(u, d) for u, d in jobs if d.name not in done]
    if args.companyfacts:
        jobs.append((COMPANYFACTS_URL, RAW_DIR / "companyfacts.zip"))
    refresh = {RAW_DIR / "company_tickers_exchange.json"}                 # changes daily: always re-download
    if args.refresh:
        refresh.add(RAW_DIR / "companyfacts.zip")
    jobs.insert(0, (TICKERS_URL, RAW_DIR / "company_tickers_exchange.json"))

    if args.dry_run:
        for url, dest in jobs:
            log.info("%s -> %s%s", url, dest, "  (already have it)" if dest.exists() else "")
        return 0

    try:
        session = sec_session(user_agent_from_env())
        counts = {"downloaded": 0, "skipped": 0, "missing": 0}
        for url, dest in jobs:
            result = download(session, url, dest, refresh=dest in refresh)
            counts[result] += 1
            log.info("%-10s %s", result, dest.name)
            if result == "downloaded":
                time.sleep(PAUSE_SECONDS)
    except SecAccessError as e:
        log.error("%s", e)
        return 2
    except AccessDenied as e:
        log.error("%s. The SEC rejected the User-Agent; check SEC_USER_AGENT has a real name and email.", e)
        return 2
    log.info("done: %s", counts)
    return 0


if __name__ == "__main__":
    sys.exit(main())
