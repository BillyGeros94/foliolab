"""Exchange rates for the reporting currencies the ECB does not publish (D60, amended by D88 and D114).

Seventeen companies report in currencies without an ECB reference rate. Two official, free sources fill them, each
only for currencies the ECB lacks (never mixed with the ECB's own rates):
  - the IMF's exchange-rate dataset (IMF.STA:ER, SDMX 2.1): monthly end-of-period and period-average rates, US dollars
    per unit of the currency, for IMF members: Peru, Georgia, Chile, Kazakhstan, Ukraine, Egypt, the UAE;
  - the Federal Reserve's daily noon buying rate for the Taiwan dollar (H.10, served by FRED as DEXTAUS: TWD per USD).
    Taiwan is not an IMF member, so the IMF has no Taiwan dollar rate.
The files are replaced on every run (both sources add new months and days). build_db turns them into units per EUR
through the ECB's own USD rate (extra_fx_long).

D114 (2026-12-01): the first cloud update stopped here after 15 minutes of FRED timeouts (FRED's bot filter answers
some clients and drops others; GitHub's machines among them). So: FRED with short retries, then the Fed's own H.10
page (the same series, from the publisher), written in FRED's layout. If every source fails, the last copy is kept
only while it is recent; an older one stops the update, as a stale rate would convert new reports wrongly.

Run from the repo root:  python -m pipeline.fetch_fx_extra
"""

import datetime as dt
import logging
import re
import sys
import time
from pathlib import Path

import requests

from pipeline import logs, paths
from pipeline.http import AccessDenied, download, make_session

# IMF country code -> the currency it reports
IMF_COUNTRIES = {"PER": "PEN", "GEO": "GEL", "CHL": "CLP", "KAZ": "KZT", "UKR": "UAH", "EGY": "EGP", "ARE": "AED"}
IMF_URL = ("https://api.imf.org/external/sdmx/2.1/data/IMF.STA,ER/"
           f"{'+'.join(IMF_COUNTRIES)}.USD_XDC.EOP_RT+PA_RT.M?startPeriod=1999-01")
FRED_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DEXTAUS"
H10_URL = "https://www.federalreserve.gov/releases/h10/hist/dat00_ta.htm"     # the Fed's own page, from 2000

SHORT_WAITS = (5, 20)          # a source with another behind it
TWD_MAX_AGE = 14               # days: the newest daily rate kept, if no source answers
IMF_MAX_AGE = 31               # days since the IMF file was fetched (a monthly series)
FAILURES = (requests.ConnectionError, requests.Timeout, requests.HTTPError,
            requests.exceptions.ChunkedEncodingError, AccessDenied)

log = logging.getLogger("fetch_fx_extra")


# FRED drops connections whose User-Agent is a phrase (our default, "finance-agent data pipeline (portfolio project)")
# and answers the usual product/version form at once (2026-11-22): the same honest name in that form
FX_USER_AGENT = "finance-agent/1.0 (portfolio project)"

_H10_ROW = re.compile(r"<th[^>]*>\s*(\d{1,2}-[A-Z]{3}-\d{2})\s*</th>\s*<td[^>]*>\s*([\d.]+|ND)\s*</td>", re.S)


def h10_to_fred_csv(html: str) -> str:
    """The H.10 history page's table, in FRED's CSV layout (observation_date,DEXTAUS; no rate as an empty value),
    so build_db reads either source the same way."""
    lines = ["observation_date,DEXTAUS"]
    for day, value in _H10_ROW.findall(html):
        date = dt.datetime.strptime(day.title(), "%d-%b-%y").date()
        lines.append(f"{date.isoformat()},{'' if value == 'ND' else value}")
    return "\n".join(lines) + "\n"


def newest_rate(csv_text: str) -> dt.date | None:
    """The date of the newest row with a rate, or None."""
    for line in reversed(csv_text.strip().splitlines()[1:]):
        day, _, value = line.partition(",")
        if value.strip():
            return dt.date.fromisoformat(day)
    return None


def _recent(csv_text: str, today: dt.date) -> bool:
    newest = newest_rate(csv_text)
    return newest is not None and (today - newest).days <= TWD_MAX_AGE


def fetch_twd(session: requests.Session, dest: Path, today: dt.date, sleep=time.sleep) -> bool:
    """FRED, then the Fed's H.10 page, then the last copy while recent. True when dest holds a usable file."""
    try:
        if download(session, FRED_URL, dest, refresh=True, sleep=sleep, waits=SHORT_WAITS) == "downloaded":
            if _recent(dest.read_text(encoding="utf-8"), today):
                log.info("TWD: FRED")
                return True
            log.warning("TWD: FRED's newest rate is older than %d days", TWD_MAX_AGE)
    except FAILURES as e:
        log.warning("TWD: FRED failed (%s); trying the Fed's H.10 page", e)
    try:
        r = session.get(H10_URL, timeout=60)
        r.raise_for_status()
        text = h10_to_fred_csv(r.text)
        if _recent(text, today):
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(text, encoding="utf-8", newline="\n")
            log.info("TWD: the Fed's H.10 page (%d days)", text.count("\n") - 1)
            return True
        log.warning("TWD: the H.10 page gave no recent rate")
    except FAILURES as e:
        log.warning("TWD: the H.10 page failed (%s)", e)
    if dest.exists() and _recent(dest.read_text(encoding="utf-8"), today):
        log.warning("TWD: no source answered; the last copy is kept (newest rate %s)",
                    newest_rate(dest.read_text(encoding="utf-8")))
        return True
    log.error("TWD: no source answered and no recent copy: the update stops")
    return False


def fetch_imf(session: requests.Session, dest: Path, now: float, sleep=time.sleep) -> bool:
    """The IMF file, or the last copy while it was fetched within IMF_MAX_AGE days."""
    try:
        if download(session, IMF_URL, dest, refresh=True, sleep=sleep) == "downloaded":
            return True
    except FAILURES as e:
        log.warning("IMF: failed (%s)", e)
    if dest.exists() and (now - dest.stat().st_mtime) / 86400 <= IMF_MAX_AGE:
        log.warning("IMF: the last copy is kept (fetched %s)", dt.date.fromtimestamp(dest.stat().st_mtime))
        return True
    log.error("IMF: no answer and no recent copy: the update stops")
    return False


def main() -> int:
    logs.setup()
    s = make_session(FX_USER_AGENT)
    ok_imf = fetch_imf(s, paths.FX_IMF, time.time())
    ok_twd = fetch_twd(s, paths.FX_FRED_TWD, dt.date.today())
    return 0 if ok_imf and ok_twd else 1


if __name__ == "__main__":
    sys.exit(main())
