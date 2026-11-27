"""The KOSPI 200 constituents from Naver Finance's public index page (D90).

KRX, the index provider, refuses automated requests and asks for a login even to download by hand, so the list
is read from Naver Finance, the page a reader sees at m.stock.naver.com/domestic/index/KPI200 (member list, 20 a
page). Each page's answer is kept as received (data/raw/naver/kospi200_<date>.json); the reviewed reference file
reference/kospi200.csv (stock_code, name, market, source, as_of) is written only when every check passes:

  195-205 members (200, plus a spin-off the index holds for a while: 201 on 2026-11-22), 6-character KRX codes
  (digits, and capital letters for new listings: Samsung Epis Holdings 0126Z0), no duplicates, every member on the
  KOSPI market, and every code in OpenDART's list of listed filers (data/raw/dart/corpCode.zip, pipeline.fetch_dart).

Companies are joined on the stock code, never on names. Run from the repo root:  python -m pipeline.fetch_kospi200
"""

import argparse
import json
import logging
import sys
import time
from datetime import date
from pathlib import Path

import pandas as pd
import requests

from pipeline import logs, paths
from pipeline.safe_write import write_text

URL = "https://m.stock.naver.com/front-api/stock/domestic/index/enrollStock/list"
INDEX = "KPI200"
PAGE_SIZE = 20
MAX_PAGES = 20                                    # 200 members / 20 a page = 10; a stop if the site loops
EXPECTED = 200
BAND = (195, 205)                                 # spin-offs join for a while; anything further off is not the index
PAUSE = 1.5
SOURCE = "Naver Finance (m.stock.naver.com), KOSPI 200 members"
USER_AGENT = "finance-agent/1.0 (portfolio project)"

log = logging.getLogger("fetch_kospi200")


def get_page(session, page: int, sleep=time.sleep) -> dict:
    """One page, retried with backoff on network errors and HTTP 429/5xx."""
    for wait in (5, 20, 60, None):
        try:
            r = session.get(URL, params={"code": INDEX, "page": page, "pageSize": PAGE_SIZE}, timeout=30)
            if r.status_code == 429 or r.status_code >= 500:
                raise requests.HTTPError(f"HTTP {r.status_code}")
            r.raise_for_status()
            return r.json()
        except (requests.RequestException, ValueError) as e:
            if wait is None:
                raise RuntimeError(f"page {page}: {e}") from None
            log.warning("page %d: %s, retrying in %ss", page, e, wait)
            sleep(wait)
    raise AssertionError("unreachable")


def fetch_pages(session, sleep=time.sleep) -> list[dict]:
    pages = []
    for page in range(1, MAX_PAGES + 1):
        p = get_page(session, page, sleep)
        if not p.get("isSuccess"):
            raise RuntimeError(f"page {page}: the site answered {p.get('detailCode')!r} {p.get('message')!r}")
        pages.append(p)
        if not (p.get("result") or {}).get("hasNext"):
            return pages
        sleep(PAUSE)
    raise RuntimeError(f"more than {MAX_PAGES} pages: the list is not what was expected")


def members(pages: list[dict], as_of: str) -> pd.DataFrame:
    rows = [{"stock_code": str(s.get("itemCode", "")).strip(), "name": s.get("name", ""), "market": s.get("marketType", "")}
            for p in pages for s in (p.get("result") or {}).get("stocks", [])]
    d = pd.DataFrame(rows, columns=["stock_code", "name", "market"])
    return d.assign(source=SOURCE, as_of=as_of)


def problems(d: pd.DataFrame, listed_codes: set) -> list[str]:
    """Every reason the list cannot be used; empty means it passes."""
    from pipeline.fetch_dart import STOCK_CODE
    out = []
    if not BAND[0] <= len(d) <= BAND[1]:
        out.append(f"{len(d)} members, not about {EXPECTED}")
    bad = d.stock_code[~d.stock_code.str.fullmatch(STOCK_CODE)]
    if len(bad):
        out.append(f"not KRX stock codes: {bad.tolist()}")
    dup = d.stock_code[d.stock_code.duplicated()]
    if len(dup):
        out.append(f"listed twice: {dup.tolist()}")
    other = d[d.market != "KOSPI"]
    if len(other):
        out.append(f"not on the KOSPI market: {other.stock_code.tolist()}")
    unknown = d[~d.stock_code.isin(listed_codes)]
    if len(unknown):
        out.append(f"not among OpenDART's listed filers: {list(zip(unknown.stock_code, unknown.name))}")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.parse_args(argv)
    logs.setup()
    from pipeline.fetch_dart import corp_codes
    dart_zip = paths.DART_RAW / "corpCode.zip"
    if not dart_zip.exists():
        log.error("%s is missing: run python -m pipeline.fetch_dart --codes 005930 first", dart_zip)
        return 1
    s = requests.Session()
    s.headers.update({"User-Agent": USER_AGENT})
    as_of = date.today().isoformat()
    pages = fetch_pages(s)
    paths.KOSPI200_RAW.mkdir(parents=True, exist_ok=True)
    raw = paths.KOSPI200_RAW / f"kospi200_{as_of}.json"
    write_text(raw, json.dumps(pages, ensure_ascii=False), encoding="utf-8")
    d = members(pages, as_of)
    bad = problems(d, set(corp_codes(dart_zip).stock_code))
    if bad:
        for b in bad:
            log.error("KOSPI 200 list: %s", b)
        log.error("%s not written (raw answer kept in %s)", paths.KOSPI200, raw)
        return 1
    if len(d) != EXPECTED:
        log.warning("KOSPI 200 list: %d members (a spin-off held for a while, or a change pending)", len(d))
    write_text(paths.KOSPI200, d.to_csv(index=False, lineterminator="\n"), encoding="utf-8")
    log.info("%s: %d members as of %s (raw: %s)", paths.KOSPI200, len(d), as_of, raw)
    return 0


if __name__ == "__main__":
    sys.exit(main())
