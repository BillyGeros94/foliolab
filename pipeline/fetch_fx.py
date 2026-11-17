"""Download the ECB's daily euro reference rates (full history since 1999, one small ZIP).

The file is replaced on every run because the ECB adds a new day each working day.
Rates are 'units of currency per 1 EUR'.

Run from the repo root:  python -m pipeline.fetch_fx
"""

import logging
import sys

from pipeline import logs, paths
from pipeline.http import download, make_session

URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist.zip"
DEST = paths.FX_ZIP

log = logging.getLogger("fetch_fx")


def main() -> int:
    logs.setup()
    result = download(make_session(), URL, DEST, refresh=True)
    log.info("%s %s", result, DEST)
    return 0 if result == "downloaded" else 1


if __name__ == "__main__":
    sys.exit(main())
