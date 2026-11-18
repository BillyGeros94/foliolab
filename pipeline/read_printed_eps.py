"""EPS as PRINTED in the report, for European filings whose tagged EPS fails a check (D36).

An ESEF report is a web page (inline XBRL): each number is printed on the page and tagged with
attributes that turn the printed text into the machine value. Filers get those attributes wrong
for per-share figures: Ipsen 2021 printed "7,82" with scale="3" (x1000), so the data says 7,820;
Unibios 2025 printed "0.0859" but declared a comma decimal mark, so the data says 859. The
printed text is what the company published and its auditor signed, so it is the authority.

For every ESEF filing behind an EPS figure that check_financials flags as an error (eps_implied),
this step reads the report page once (filings.xbrl.org report_url), and stores each non-
dimensional EPS fact's printed text, scale, format and sign in data/reference/printed_eps.csv.
Reports already in that file are never fetched again. build_financials then applies
apply_printed_eps: the printed figure replaces the tagged one only when the two differ by an
exact power of ten (a scale or decimal-mark slip); any other difference is left to the checks.

The decimal mark is read from the printed text itself, not from the declared format, because
the declared format is one of the things filers get wrong. Only a single separator followed by
exactly three digits ("1,234") is ambiguous; then the declared format decides.

Run from the repo root, after check_financials:  python -m pipeline.read_printed_eps
(then build_financials and check_financials again).
"""

import html
import logging
import re
import sys
import time

import pandas as pd

from pipeline import logs, paths
from pipeline.http import get_json, make_session
from pipeline.safe_write import write_csv

ISSUES = paths.FINANCIALS_ISSUES
FINANCIALS = paths.FINANCIALS
OUT = paths.PRINTED_EPS
API = "https://filings.xbrl.org/api/filings?filter[fxo_id]={fid}"
BASE = "https://filings.xbrl.org"
PAUSE = 1.5
COLS = ["filing_id", "end", "concept", "text", "scale", "format", "sign", "printed"]
ESEF_ID = re.compile(r"^\w{20}-\d{4}-\d{2}-\d{2}-ESEF-")

log = logging.getLogger("read_printed_eps")


def printed_number(text: str, fmt: str = "") -> float | None:
    """The magnitude printed on the page; None for a dash or anything that is not a number."""
    t = re.sub(r"[^0-9.,]", "", html.unescape(text))
    if not t or not re.search(r"\d", t):
        return None
    if "," in t and "." in t:                       # both: the last one is the decimal mark
        dec = "," if t.rfind(",") > t.rfind(".") else "."
    elif "," in t or "." in t:
        sep = "," if "," in t else "."
        parts = t.split(sep)
        if len(parts) > 2:
            dec = None                              # 1,234,567: thousands only
        elif len(parts[1]) != 3 or parts[0] in ("", "0"):
            dec = sep                               # 11,60  0.0859  0,123
        else:                                       # 1,234 / 1.234: the declared format decides
            dec = "," if "comma" in (fmt or "").lower() else "."
    else:
        dec = None
    if dec:
        t = t.replace("." if dec == "," else ",", "").replace(dec, ".")
    else:
        t = t.replace(",", "").replace(".", "")
    try:
        return float(t)
    except ValueError:
        return None


def eps_facts(page: str, filing_id: str) -> list[dict]:
    """Non-dimensional EPS facts of one report page: printed text and tag attributes."""
    ctx = {}
    for m in re.finditer(r'<xbrli:context\b[^>]*\bid="([^"]+)"(.*?)</xbrli:context>', page, re.S):
        end = re.search(r"<xbrli:(?:endDate|instant)>\s*([0-9-]{10})", m.group(2))
        dims = re.search(r"<xbrli:(?:segment|scenario)\b", m.group(2))
        ctx[m.group(1)] = (end.group(1) if end else None, bool(dims))
    out = []
    for m in re.finditer(r"<ix:nonFraction\b([^>]*)>(.*?)</ix:nonFraction>", page, re.S):
        a = dict(re.findall(r'([\w:]+)="([^"]*)"', m.group(1)))
        name = a.get("name", "")
        if "EarningsLossPerShare" not in name:
            continue
        end, dims = ctx.get(a.get("contextRef"), (None, True))
        if dims or end is None:
            continue
        text = html.unescape(re.sub(r"<[^>]+>", "", m.group(2))).strip()
        out.append({"filing_id": filing_id, "end": end, "concept": name.split(":")[-1], "text": text[:40],
                    "scale": int(a.get("scale", "0") or 0), "format": a.get("format", ""), "sign": a.get("sign", ""),
                    "printed": printed_number(text, a.get("format", ""))})
    return out


def flagged_filings(issues: pd.DataFrame, fin: pd.DataFrame) -> list[str]:
    """ESEF filings behind EPS figures flagged as errors (the year's own report and the latest)."""
    e = issues[issues.check.isin(["eps_implied", "eps_scale"]) & (issues.severity == "error")]
    f = fin[fin.metric.isin(["eps_basic", "eps_diluted"])].copy()
    f["fye"] = f.fiscal_year_end.astype(str).str[:10]
    hit = f.merge(e[["company_id", "fiscal_year_end"]].astype(str), left_on=["company_id", "fye"],
                  right_on=["company_id", "fiscal_year_end"])
    ids = set(hit.filing_id.dropna()) | set(hit.filing_id_latest.dropna())
    return sorted(i for i in ids if ESEF_ID.match(str(i)))


def main() -> int:
    logs.setup()
    done = pd.read_csv(OUT, dtype={"filing_id": str, "end": str}) if OUT.exists() else pd.DataFrame(columns=COLS)
    seen = set(done.filing_id)
    todo = [i for i in flagged_filings(pd.read_csv(ISSUES, dtype=str), pd.read_parquet(FINANCIALS)) if i not in seen]
    log.info("%d flagged filings not read yet (%d read before)", len(todo), len(seen))
    session = make_session()
    rows = []
    for n, fid in enumerate(todo, 1):
        d = get_json(session, API.format(fid=fid))
        url = ((d or {}).get("data") or [{}])[0].get("attributes", {}).get("report_url")
        time.sleep(PAUSE)
        got = []
        if url:
            r = None
            for attempt in range(4):
                try:
                    r = session.get(BASE + url, timeout=300)
                    if r.status_code == 200 or (r.status_code < 500 and r.status_code != 429):
                        break
                except Exception as ex:              # a dropped connection on a large page: retry
                    log.warning("%s: %s", fid, ex)
                time.sleep(30 * (attempt + 1))
            if r is not None and r.status_code == 200:
                got = eps_facts(r.content.decode("utf-8", "replace"), fid)
            time.sleep(PAUSE)
        # a filing with nothing readable is still recorded, so it is not fetched again
        rows += got or [{"filing_id": fid, "end": "", "concept": "", "text": "", "scale": 0, "format": "", "sign": "", "printed": None}]
        log.info("%d/%d %s: %d EPS facts", n, len(todo), fid, len(got))
        if n % 10 == 0 or n == len(todo):
            done = pd.concat([done, pd.DataFrame(rows, columns=COLS)], ignore_index=True)
            write_csv(done, OUT, index=False)
            rows = []
    return 0


if __name__ == "__main__":
    sys.exit(main())
