"""Exchange rates for the reporting currencies the ECB does not publish (D60, amended by D88).

Seventeen companies report in currencies without an ECB reference rate. Two official, free sources fill them, each
only for currencies the ECB lacks (never mixed with the ECB's own rates):
  - the IMF's exchange-rate dataset (IMF.STA:ER, SDMX 2.1): monthly end-of-period and period-average rates, US dollars
    per unit of the currency, for IMF members: Peru, Georgia, Chile, Kazakhstan, Ukraine, Egypt, the UAE;
  - the Federal Reserve's daily noon buying rate for the Taiwan dollar (H.10, served by FRED as DEXTAUS: TWD per USD).
    Taiwan is not an IMF member, so the IMF has no Taiwan dollar rate.
The files are replaced on every run (both sources add new months and days). build_db turns them into units per EUR
through the ECB's own USD rate (extra_fx_long).

Run from the repo root:  python -m pipeline.fetch_fx_extra
"""

import logging
import sys

from pipeline import logs, paths
from pipeline.http import download, make_session

# IMF country code -> the currency it reports
IMF_COUNTRIES = {"PER": "PEN", "GEO": "GEL", "CHL": "CLP", "KAZ": "KZT", "UKR": "UAH", "EGY": "EGP", "ARE": "AED"}
IMF_URL = ("https://api.imf.org/external/sdmx/2.1/data/IMF.STA,ER/"
           f"{'+'.join(IMF_COUNTRIES)}.USD_XDC.EOP_RT+PA_RT.M?startPeriod=1999-01")
FRED_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DEXTAUS"

log = logging.getLogger("fetch_fx_extra")


# FRED drops connections whose User-Agent is a phrase (our default, "finance-agent data pipeline (portfolio project)")
# and answers the usual product/version form at once (2026-11-22): the same honest name in that form
FX_USER_AGENT = "finance-agent/1.0 (portfolio project)"


def main() -> int:
    logs.setup()
    s = make_session(FX_USER_AGENT)
    rc = 0
    for url, dest in ((IMF_URL, paths.FX_IMF), (FRED_URL, paths.FX_FRED_TWD)):
        result = download(s, url, dest, refresh=True)
        log.info("%s %s", result, dest)
        rc |= 0 if result == "downloaded" else 1
    return rc


if __name__ == "__main__":
    sys.exit(main())
