"""OpenDART statements as facts in the ESEF layout (D90), so the financials build, its checks, fixes and rules
run on Korean companies unchanged.

One business report (fnlttSinglAcntAll, consolidated) -> one file data/processed/dart_facts/<corp_code>/<end>.parquet
with the columns of an ESEF facts file: concept, period_type, start, end, unit, value, decimals, dimensions.

- Concepts: OpenDART gives each line the IFRS element as 'ifrs-full_X' (older reports 'ifrs_X'), or its own
  standard account as 'dart_X'. They become 'ifrs-full:X' and 'dart:X'. A line marked as using no standard code
  ('-표준계정코드 미사용-') has only a Korean caption: it is left out, never guessed from the caption, with one
  exception under a strict rule: the ordinary share's EPS when the report has no coded EPS line (eps_by_caption).
- Periods: a line carries the period's number ('제 42 기'), not dates. The year end comes from the company's
  settlement month (company.json acc_mt) and the business year; the current year (thstrm) and the comparative
  (frmtrm) are kept, as an ESEF report's two years. The column two years back (bfefrmtrm) is not: the build reads
  only a report's own statements' years (D49).
- Statements: balance sheet (instant), income statement and comprehensive income (12-month durations), cash
  flows (durations). The statement of changes in equity is left out: its lines repeat per equity column.
- The profit split: when owners' and minorities' shares are only on uncoded lines, they are taken if they add up
  to the statement's ProfitLoss (owners_split).
- Units: won as reported (OpenDART gives amounts in won, per-share lines in won per share), except older reports
  whose EPS carries the statement's unit (eps_unit_slips, proved by owners' net income / EPS).
- Signs: amounts as printed, except cash outflow elements, which are positive by definition (OUTFLOW).
- A line with an account detail (a column or member) is kept with it in dimensions, so the build ignores it as
  it ignores dimensional ESEF facts.

Run from the repo root:  python -m pipeline.extract_dart
"""

import calendar
import json
import logging
import math
import re
import sys
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from pipeline import logs, paths
from pipeline.safe_write import write_csv, write_parquet

log = logging.getLogger("extract_dart")

STATEMENTS = {"BS": "instant", "IS": "duration", "CIS": "duration", "CF": "duration"}
NO_CODE = "-표준계정코드 미사용-"
COLUMNS = ["concept", "period_type", "start", "end", "unit", "value", "decimals", "dimensions"]


def concept_of(account_id: str) -> str | None:
    """'ifrs-full_Revenue' / 'ifrs_Revenue' -> 'ifrs-full:Revenue'; 'dart_OperatingIncomeLoss' -> 'dart:...'."""
    a = (account_id or "").strip()
    for prefix, tax in (("ifrs-full_", "ifrs-full"), ("ifrs_", "ifrs-full"), ("dart_", "dart")):
        if a.startswith(prefix) and len(a) > len(prefix):
            return f"{tax}:{a[len(prefix):]}"
    return None


def year_end(business_year: int, settlement_month: int) -> date:
    """The last day of the settlement month in the business year (December for almost every KOSPI company)."""
    return date(business_year, settlement_month, calendar.monthrange(business_year, settlement_month)[1])


def amount(s) -> float | None:
    s = str(s or "").replace(",", "").strip()
    if s in ("", "-"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _back_one_year(d: date) -> date:
    return year_end(d.year - 1, d.month)


EPS_CODED = ("ifrs-full:BasicEarningsLossPerShare", "ifrs-full:DilutedEarningsLossPerShare",
             "ifrs-full:BasicAndDilutedEarningsLossPerShare")
EPS_NOT = ("우선주", "계속", "중단", "분기")   # preferred shares, continuing/discontinued operations, quarter


def eps_by_caption(caption: str) -> str | None:
    """A per-share line without a standard code (87 KOSPI companies, mostly 'ordinary share' captions such as
    '보통주 기본주당이익' when the company also has preferred shares): read by a strict rule, used only when the
    report has no coded EPS line. The ordinary share's whole-year EPS only; a caption that does not say basic
    (기본) or diluted (희석) is not used."""
    c = re.sub(r"\(단위[^)]*\)|\(원\)|\(손실\)|^\(?\d+[.)]\s*", "", caption or "")
    c = re.sub(r"\s+", "", c)
    if "주당" not in c or any(w in c for w in EPS_NOT):
        return None
    basic, diluted = "기본" in c, "희석" in c
    if basic and diluted:
        return "ifrs-full:BasicAndDilutedEarningsLossPerShare"
    if basic:
        return "ifrs-full:BasicEarningsLossPerShare"
    if diluted:
        return "ifrs-full:DilutedEarningsLossPerShare"
    return None


# cash outflow elements: positive by their definition in the taxonomy; OpenDART gives amounts as printed, and
# some companies print outflows as negative (S-Oil 2024 dividends -189bn, its next report +189bn)
OUTFLOW = re.compile(r"ifrs-full:(PurchaseOf|PaymentsFor|PaymentsTo|DividendsPaid|RepaymentsOf)")
OWNERS = "ifrs-full:ProfitLossAttributableToOwnersOfParent"
MINORITIES = "ifrs-full:ProfitLossAttributableToNoncontrollingInterests"


def _caption(r: dict) -> str:
    return re.sub(r"\s+", "", r.get("account_nm") or "")


def owners_split(rows: list[dict]) -> dict[int, str]:
    """The profit split into owners' and minorities' shares when the report gives it only on lines without a
    standard code (Lotte Chemical 2022: '지배기업의 소유주' 61.6bn and '비지배지분' -33.8bn under 'ProfitLoss'
    27.8bn). Taken only when the report has no coded owners' line and the pair adds up to the same statement's
    ProfitLoss (to 1 won) in the current year and in the comparative: the comprehensive income and continuing
    operations splits carry the same captions but add up to other totals. Returns row index -> concept."""
    if any(concept_of(r.get("account_id", "")) == OWNERS for r in rows):
        return {}
    for sj in ("IS", "CIS"):
        idx = [i for i, r in enumerate(rows) if r.get("sj_div") == sj]
        pl = next((rows[i] for i in idx if concept_of(rows[i].get("account_id", "")) == "ifrs-full:ProfitLoss"), None)
        if pl is None or amount(pl.get("thstrm_amount")) is None:
            continue

        def adds_up(o: int, n: int, col: str) -> bool:
            a, b, t = amount(rows[o].get(col)), amount(rows[n].get(col)), amount(pl.get(col))
            if col == "frmtrm_amount" and None in (a, b, t):
                return True                       # no comparative to check against
            return None not in (a, b, t) and abs(a + b - t) <= 1
        uncoded = [i for i in idx if (rows[i].get("account_id") or "").startswith("-")]
        # '지배기업의 소유주', '지배기업 소유주지분', '지배주주순이익' (00102858 2019): the sum to ProfitLoss is the proof
        own = [i for i in uncoded if "비지배" not in _caption(rows[i]) and ("지배" in _caption(rows[i]) or "소유주" in _caption(rows[i]))]
        nci = [i for i in uncoded if "비지배" in _caption(rows[i])]
        for o in own:
            for n in nci:
                # both columns: Samsung Electro-Mechanics 2016 splits continuing operations and profit alike in
                # the current year, but the continuing split's comparative is 2015's continuing figure
                if adds_up(o, n, "thstrm_amount") and adds_up(o, n, "frmtrm_amount"):
                    return {o: OWNERS, n: MINORITIES}
    return {}


def report_facts(rows: list[dict], end: date) -> pd.DataFrame:
    """One business report's lines as ESEF-layout facts, current year and comparative."""
    out = []
    split = owners_split(rows)
    coded_eps = any(concept_of(r.get("account_id", "")) in EPS_CODED for r in rows
                    if r.get("sj_div") in ("IS", "CIS"))
    for i, r in enumerate(rows):
        kind = STATEMENTS.get(r.get("sj_div"))
        concept = split.get(i) or concept_of(r.get("account_id", ""))
        if concept is None and not coded_eps and r.get("sj_div") in ("IS", "CIS") \
                and (r.get("account_id") or "").startswith("-"):
            concept = eps_by_caption(r.get("account_nm", ""))
        if kind is None or concept is None:
            continue
        cur = (r.get("currency") or "KRW").strip() or "KRW"
        unit = f"iso4217:{cur}/xbrli:shares" if "PerShare" in concept else f"iso4217:{cur}"
        detail = (r.get("account_detail") or "-").strip()
        dims = "" if detail in ("", "-") else json.dumps({"dart:AccountDetail": detail}, ensure_ascii=False)
        outflow = r.get("sj_div") == "CF" and OUTFLOW.match(concept) is not None
        for col, e in (("thstrm_amount", end), ("frmtrm_amount", _back_one_year(end))):
            v = amount(r.get(col))
            if v is None:
                continue
            if outflow:
                v = abs(v)
            start = None if kind == "instant" else _back_one_year(e) + timedelta(days=1)
            out.append({"concept": concept, "period_type": kind, "start": start, "end": e, "unit": unit,
                        "value": v, "decimals": "0", "dimensions": dims})
    f = pd.DataFrame(out, columns=COLUMNS)
    return f.drop_duplicates(["concept", "period_type", "start", "end", "unit", "value", "dimensions"]).reset_index(drop=True)


EPS_UNITS = (1e3, 1e6)       # the statement's unit (thousand or million won) applied to its per-share lines


def _implied_shares(facts: pd.DataFrame, end: date) -> float | None:
    cur = facts[(facts.end == end) & (facts.dimensions == "")]
    ni = cur[cur.concept == OWNERS].value
    if ni.empty and not (cur.concept == MINORITIES).any():      # no minorities at all: the profit is the owners'
        ni = cur[cur.concept == "ifrs-full:ProfitLoss"].value
    eps = cur[cur.concept.isin(EPS_CODED)].value
    if ni.empty or eps.empty or not eps.iloc[0] or not ni.iloc[0]:
        return None
    return ni.iloc[0] / eps.iloc[0]


def eps_unit_slips(reports: dict) -> dict:
    """Some older business reports (2015-2017) give EPS multiplied by the statement's unit: LG 2015 'EPS'
    5,371,000,000 for 5,371 won, Hyundai Rotem 2015 -3,602,000 for -3,602. Owners' net income / EPS then implies
    1,000 or 1,000,000 times too few shares. A report whose implied share count is 1e3 or 1e6 below the median of
    the company's reports (within a factor 1.4 either way: share counts drift over the years, Hyundai Rotem 2015 is
    1,119x) has its EPS divided by that factor. Returns period end -> factor."""
    implied = {e: _implied_shares(f, e) for e, f in reports.items()}
    good = pd.Series({e: v for e, v in implied.items() if v and v > 0})
    if len(good) < 3:
        return {}
    med = good.median()
    out = {}
    for e, v in good.items():
        for k in EPS_UNITS:
            if abs(math.log10(med / v / k)) <= 0.15:
                out[e] = k
    return out


def settlement_month(corp_code: str) -> int | None:
    p = paths.DART_RAW / "company" / f"{corp_code}.json"
    if not p.exists():
        return None
    m = str(json.loads(p.read_text(encoding="utf-8")).get("acc_mt", "")).strip()
    return int(m) if m.isdigit() and 1 <= int(m) <= 12 else None


def main(argv: list[str] | None = None) -> int:
    logs.setup()
    manifest, skipped = [], {"no_month": 0, "no_rows": 0}
    for d in sorted((paths.DART_RAW / "statements").iterdir()):
        corp = d.name
        month = settlement_month(corp)
        if month is None:
            skipped["no_month"] += 1
            log.warning("%s: no company record (acc_mt); its reports are not extracted", corp)
            continue
        separate = paths.DART_RAW / "statements_ofs" / corp       # no consolidated statements in any year
        basis = "separate" if separate.is_dir() else "consolidated"
        reports, meta = {}, {}
        for f in sorted((separate if basis == "separate" else d).glob("*.json")):
            payload = json.loads(f.read_text(encoding="utf-8"))
            rows = payload.get("list") or []
            if payload.get("status") != "000" or not rows:
                skipped["no_rows"] += 1
                continue
            end = year_end(int(f.stem), month)
            reports[end] = report_facts(rows, end)
            meta[end] = (int(f.stem), rows[0].get("rcept_no", ""))
        slips = eps_unit_slips(reports)
        for end, facts in reports.items():
            k = slips.get(end)
            if k:
                eps = facts.concept.isin(EPS_CODED)
                facts.loc[eps, "value"] = facts.loc[eps, "value"] / k
                log.info("%s %s: EPS given in units of %s won, divided (owners' net income / EPS)", corp, end, f"{k:,.0f}")
            out = paths.DART_FACTS / corp / f"{end.isoformat()}.parquet"
            out.parent.mkdir(parents=True, exist_ok=True)
            write_parquet(facts, out, index=False)
            fy, rcept = meta[end]
            manifest.append({"corp_code": corp, "fiscal_year": fy, "period_end": end.isoformat(),
                             "rcept_no": rcept, "received": f"{rcept[:4]}-{rcept[4:6]}-{rcept[6:8]}" if len(rcept) >= 8 else "",
                             "basis": basis, "facts": len(facts), "eps_divided_by": int(k) if k else None,
                             "file": out.as_posix()})
    m = pd.DataFrame(manifest)
    write_csv(m, paths.DART_MANIFEST, index=False)
    log.info("extracted %d reports of %d companies (%s); manifest %s", len(m), m.corp_code.nunique() if len(m) else 0,
             skipped, paths.DART_MANIFEST)
    return 0


if __name__ == "__main__":
    sys.exit(main())
