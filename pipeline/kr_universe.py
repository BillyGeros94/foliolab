"""The Korean universe (D90): the KOSPI 200 list joined to OpenDART's company records on the 6-digit stock code,
never on names. One row per company: DART corp code (the company_id, 'DART:<corp_code>'), stock code, the Yahoo
ticker '<stock_code>.KS', DART's English name, the settlement month, and the CIK when the company also files with
the SEC (reference/kr_sec_overlap.csv: that CIK leaves the SEC universe, one source per company).

Run from the repo root:  python -m pipeline.kr_universe
"""

import json
import logging
import sys

import pandas as pd

from pipeline import logs, paths
from pipeline.safe_write import write_csv

log = logging.getLogger("kr_universe")


def profile(corp_code: str) -> dict:
    p = paths.DART_RAW / "company" / f"{corp_code}.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def build(kospi: pd.DataFrame, corp_of_stock: dict, overlap: pd.DataFrame, profiles) -> pd.DataFrame:
    """kospi: stock_code, name; corp_of_stock: stock code -> corp code; profiles: corp code -> company record."""
    cik = dict(zip(overlap.stock_code, overlap.cik))
    rows = []
    for s, local in zip(kospi.stock_code, kospi.name):
        corp = corp_of_stock.get(s)
        if corp is None:
            log.warning("%s %s: not in OpenDART's corpCode list, left out", s, local)
            continue
        p = profiles(corp)
        if p.get("stock_code") and p["stock_code"] != s:
            raise ValueError(f"{s}: DART's company record {corp} has stock code {p['stock_code']}")
        rows.append({"company_id": f"DART:{corp}", "corp_code": corp, "stock_code": s, "yf_ticker": f"{s}.KS",
                     "name": (p.get("corp_name_eng") or "").strip() or local, "name_local": local, "country": "KR",
                     "group": "world", "acc_mt": p.get("acc_mt"), "sec_cik": cik.get(s)})
    return pd.DataFrame(rows)


def main(argv: list[str] | None = None) -> int:
    logs.setup()
    kospi = pd.read_csv(paths.KOSPI200, dtype=str)
    from pipeline.fetch_dart import corp_codes
    corps = corp_codes(paths.DART_RAW / "corpCode.zip")
    overlap = pd.read_csv(paths.KR_SEC_OVERLAP, dtype=str)
    u = build(kospi, dict(zip(corps.stock_code, corps.corp_code)), overlap, profile)
    write_csv(u, paths.KR_UNIVERSE, index=False)
    log.info("%d Korean companies (%d also SEC filers) -> %s", len(u), u.sec_cik.notna().sum(), paths.KR_UNIVERSE)
    return 0


if __name__ == "__main__":
    sys.exit(main())
