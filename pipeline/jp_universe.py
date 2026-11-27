"""The Japanese universe (D93): reference/japan_index.csv (Nikkei 225 + TOPIX 100) joined to EDINET's code list on
the securities code, never on names. One row per company: EDINET code (the company_id, 'EDINET:<code>'),
securities code, the Yahoo ticker '<code>.T', EDINET's English name, the year end, and the CIK when the company also
files with the SEC (reference/jp_sec_overlap.csv: that CIK leaves the SEC universe, one source per company).

Run from the repo root:  python -m pipeline.jp_universe
"""

import logging
import sys

import pandas as pd

from pipeline import logs, paths
from pipeline.fetch_edinet import code_list
from pipeline.safe_write import write_csv

log = logging.getLogger("jp_universe")


def build(index: pd.DataFrame, codes: pd.DataFrame, overlap: pd.DataFrame) -> pd.DataFrame:
    """index: code, name, nikkei225, topix100; codes: EDINET's code list (pipeline.fetch_edinet.code_list)."""
    listed = codes[(codes.listed == "上場") & (codes.sec_code != "")]
    dup = listed.sec_code[listed.sec_code.duplicated()]
    if len(dup):
        raise ValueError(f"securities codes with two listed EDINET filers: {sorted(set(dup))}")
    by_code = listed.set_index("sec_code")
    cik = dict(zip(overlap.sec_code, overlap.cik))
    rows = []
    for r in index.itertuples():
        if r.code not in by_code.index:
            log.warning("%s %s: not a listed filer in EDINET's code list, left out", r.code, r.name)
            continue
        e = by_code.loc[r.code]
        rows.append({"company_id": f"EDINET:{e.edinet_code}", "edinet_code": e.edinet_code, "sec_code": r.code,
                     "yf_ticker": f"{r.code}.T", "name": str(e.name_en).strip() if pd.notna(e.name_en) and str(e.name_en).strip() else r.name,
                     "name_local": e["name"],
                     "country": "JP", "group": "world", "year_end": e.year_end, "nikkei225": r.nikkei225,
                     "topix100": r.topix100, "sec_cik": cik.get(r.code)})
    return pd.DataFrame(rows)


def main(argv: list[str] | None = None) -> int:
    logs.setup()
    idx = pd.read_csv(paths.JAPAN_INDEX, dtype=str)
    codes = code_list((paths.EDINET_RAW / "Edinetcode.zip").read_bytes())
    overlap = pd.read_csv(paths.JP_SEC_OVERLAP, dtype=str)
    u = build(idx, codes, overlap)
    write_csv(u, paths.JP_UNIVERSE, index=False)
    log.info("%d Japanese companies (%d also SEC filers) -> %s", len(u), u.sec_cik.notna().sum(), paths.JP_UNIVERSE)
    return 0


if __name__ == "__main__":
    sys.exit(main())
