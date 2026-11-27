"""The Nikkei 225 and TOPIX 100 constituents from the index providers' public pages (phase 4, D81).

  Nikkei 225  Nikkei's constituents page (indexes.nikkei.co.jp/en/nkave/index/component?idx=nk225): one table per
              Nikkei sector, a row per company (code, name)
  TOPIX 100   TOPIX Core30 + TOPIX Large70 in JPX's monthly TOPIX weight file (topixweight_e.csv: date, issue, code,
              sector, weight, size series)

Both answers are kept as received (data/raw/japan_index/); the reviewed reference file reference/japan_index.csv
(code, name, nikkei225, topix100, topix_series, nikkei_sector, source, as_of) is written only when every check
passes: 223-227 Nikkei members, 98-102 TOPIX 100 members, TSE codes (four characters, letters too: 285A), no
duplicates, every code a listed filer in EDINET's code list (pipeline.fetch_edinet --codes-only).

Companies are joined on the securities code, never on names. Run from the repo root:  python -m pipeline.fetch_japan_index
"""

import html
import io
import logging
import re
import sys
import time
from datetime import date

import pandas as pd
import requests

from pipeline import logs, paths
from pipeline.fetch_edinet import SEC_CODE, code_list, listed_codes
from pipeline.safe_write import write_bytes, write_text

NIKKEI_URL = "https://indexes.nikkei.co.jp/en/nkave/index/component?idx=nk225"
TOPIX_URL = "https://www.jpx.co.jp/automation/english/markets/indices/topix/files/topixweight_e.csv"
NIKKEI_BAND = (223, 227)
TOPIX100_BAND = (98, 102)
TOPIX100 = ("TOPIX Core30", "TOPIX Large70")
USER_AGENT = "Mozilla/5.0 (finance-agent portfolio project)"
SOURCE = "Nikkei (indexes.nikkei.co.jp) and JPX (topixweight_e.csv)"
PAUSE = 2.0

log = logging.getLogger("fetch_japan_index")


def get(session, url: str, sleep=time.sleep) -> bytes:
    for wait in (5, 20, 60, None):
        try:
            r = session.get(url, timeout=60)
            if r.status_code == 429 or r.status_code >= 500:
                raise requests.HTTPError(f"HTTP {r.status_code}")
            r.raise_for_status()
            return r.content
        except requests.RequestException as e:
            if wait is None:
                raise RuntimeError(f"{url}: {e}") from None
            log.warning("%s: %s, retrying in %ss", url, e, wait)
            sleep(wait)
    raise AssertionError("unreachable")


def nikkei_members(page: str) -> pd.DataFrame:
    """(code, name, nikkei_sector) from the constituents page: each sector heading, then its table's rows."""
    rows = []
    for sector, body in re.findall(r'idx-section-subheading">([^<]+)</h3>\s*<table[^>]*>(.*?)</table>', page, re.S):
        for code, name in re.findall(r"<tr>\s*<td>\s*([^<]+?)\s*</td>\s*<td>\s*([^<]+?)\s*</td>\s*</tr>", body):
            rows.append({"code": code, "name": html.unescape(name), "nikkei_sector": html.unescape(sector)})
    return pd.DataFrame(rows, columns=["code", "name", "nikkei_sector"])


def topix100_members(csv_bytes: bytes) -> tuple[pd.DataFrame, str]:
    d = pd.read_csv(io.BytesIO(csv_bytes), dtype=str, encoding="cp932")      # Shift-JIS: 'KAPPA・CREATE'
    d.columns = [c.strip() for c in d.columns]
    d = d.rename(columns={"Issue": "name", "Code": "code", "New Index Series Code": "topix_series", "Date": "date"})
    t = d[d.topix_series.str.strip().isin(TOPIX100)].assign(code=lambda x: x.code.str.strip())
    return t[["code", "name", "topix_series"]], str(d.date.iloc[0])


def combine(nikkei: pd.DataFrame, topix: pd.DataFrame, as_of: str) -> pd.DataFrame:
    n = nikkei.assign(nikkei225=True)
    t = topix.assign(topix100=True).rename(columns={"name": "name_topix"})
    d = n.merge(t, on="code", how="outer")
    d["name"] = d.name.fillna(d.name_topix)
    d["nikkei225"] = d.nikkei225.eq(True)
    d["topix100"] = d.topix100.eq(True)
    return d[["code", "name", "nikkei225", "topix100", "topix_series", "nikkei_sector"]] \
        .assign(source=SOURCE, as_of=as_of).sort_values("code").reset_index(drop=True)


def problems(nikkei: pd.DataFrame, topix: pd.DataFrame, listed: set) -> list[str]:
    """Every reason the list cannot be used; empty means it passes."""
    out = []
    if not NIKKEI_BAND[0] <= len(nikkei) <= NIKKEI_BAND[1]:
        out.append(f"Nikkei 225: {len(nikkei)} members")
    if not TOPIX100_BAND[0] <= len(topix) <= TOPIX100_BAND[1]:
        out.append(f"TOPIX 100: {len(topix)} members")
    for name, d in (("Nikkei 225", nikkei), ("TOPIX 100", topix)):
        bad = d.code[~d.code.str.fullmatch(SEC_CODE)]
        if len(bad):
            out.append(f"{name}: not TSE codes: {bad.tolist()}")
        dup = d.code[d.code.duplicated()]
        if len(dup):
            out.append(f"{name}: listed twice: {dup.tolist()}")
    every = set(nikkei.code) | set(topix.code)
    unknown = sorted(every - listed)
    if unknown:
        out.append(f"not listed filers in EDINET's code list: {unknown}")
    return out


def main(argv: list[str] | None = None) -> int:
    logs.setup()
    zip_path = paths.EDINET_RAW / "Edinetcode.zip"
    if not zip_path.exists():
        log.error("%s is missing: run python -m pipeline.fetch_edinet --codes-only first", zip_path)
        return 1
    s = requests.Session()
    s.headers.update({"User-Agent": USER_AGENT})
    today = date.today().isoformat()
    page = get(s, NIKKEI_URL)
    time.sleep(PAUSE)
    csv = get(s, TOPIX_URL)
    paths.JAPAN_INDEX_RAW.mkdir(parents=True, exist_ok=True)
    write_bytes(paths.JAPAN_INDEX_RAW / f"nikkei225_{today}.html", page)
    write_bytes(paths.JAPAN_INDEX_RAW / f"topixweight_{today}.csv", csv)
    nikkei = nikkei_members(page.decode("utf-8"))
    topix, topix_date = topix100_members(csv)
    bad = problems(nikkei, topix, listed_codes(code_list(zip_path.read_bytes())))
    if bad:
        for b in bad:
            log.error("Japan index list: %s", b)
        log.error("%s not written (raw answers kept in %s)", paths.JAPAN_INDEX, paths.JAPAN_INDEX_RAW)
        return 1
    d = combine(nikkei, topix, f"Nikkei {today}; TOPIX {topix_date}")
    write_text(paths.JAPAN_INDEX, d.to_csv(index=False, lineterminator="\n"), encoding="utf-8")
    log.info("%s: %d companies (Nikkei 225: %d, TOPIX 100: %d, both: %d)", paths.JAPAN_INDEX, len(d),
             d.nikkei225.sum(), d.topix100.sum(), (d.nikkei225 & d.topix100).sum())
    return 0


if __name__ == "__main__":
    sys.exit(main())
