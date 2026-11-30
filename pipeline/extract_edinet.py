"""EDINET annual reports as facts in the ESEF layout (D93), so the financials build, checks, fixes and rules run on
Japanese companies unchanged.

One report's main CSV (EDINET's XBRL-to-CSV conversion, UTF-16, tab-separated) -> data/processed/edinet_facts/
<edinet_code>/<period_end>.parquet, columns as an ESEF facts file: concept, period_type, start, end, unit, value,
decimals, dimensions.

- Taxonomies: 'jppfs' (Japan GAAP statements, jppfs_cor), 'jpigp' (Japan's own IFRS taxonomy, jpigp_cor, the 'IFRS'
  suffix removed: it is NOT the IFRS Foundation's taxonomy and is never read as ifrs-full), 'jpsum' (the summary of
  business results, jpcrp_cor:...SummaryOfBusinessResults, the suffix and the IFRS/USGAAP variant removed: the only
  tagged figures of US GAAP filers, and Japan GAAP filers' EPS), 'jpext' (the company's own elements, kept under
  their names for a reviewed per-company map only). Other jpcrp elements (notes, text) are left out.
- Dates: from the report's own cover data (jpdei_cor: current and previous fiscal year start and end), so a
  transition year of nine months is dated as filed. The current year and the comparative are kept (D49).
- Consolidated figures only; a company that prepares no consolidated statements (jpdei_cor:Whether
  ConsolidatedFinancialStatementsArePreparedDEI false) gives its separate ones. Lines of other members are kept
  with them in dimensions (the build ignores dimensional facts).
- Derived, labelled 'jpderived' (the reported facts are kept):
  * EquityAttributableToOwnersOfParent for Japan GAAP: net assets - share subscription rights - minorities (D91,
    D93); never shareholders' equity (株主資本), which leaves out accumulated other comprehensive income.
  * capex and dividends as positive payments (metric_definitions.csv), from the cash-flow lines that EDINET signs
    by direction (-134,196m for a payment).
- A value '－' (none) or text is not a figure.
- D106 (the cloud keeps no report CSVs): every report extracted is recorded in data/processed/edinet_extracted.csv
  with a stamp of this file's code; an update reads only the reports not recorded. A new code stamp re-extracts
  every report, and stops (exit 1) when their CSVs are not here: never facts from older code beside newer ones.

Run from the repo root:  python -m pipeline.extract_edinet
"""

import io
import json
import logging
import re
import sys
from datetime import date
from pathlib import Path

import pandas as pd

from pipeline import logs, paths
from pipeline.safe_write import write_csv, write_parquet

log = logging.getLogger("extract_edinet")

COLUMNS = ["concept", "period_type", "start", "end", "unit", "value", "decimals", "dimensions"]
CONTEXTS = {"CurrentYearDuration": ("current", "duration"), "CurrentYearInstant": ("current", "instant"),
            "Prior1YearDuration": ("previous", "duration"), "Prior1YearInstant": ("previous", "instant")}
SEPARATE = "_NonConsolidatedMember"
# cash-flow payments signed by direction -> the positive payment the metric definitions use
OUTFLOWS = {"jppfs:PurchaseOfPropertyPlantAndEquipmentInvCF": "jpderived:PurchaseOfPropertyPlantAndEquipment",
            "jppfs:CashDividendsPaidFinCF": "jpderived:DividendsPaid",
            "jpigp:PurchaseOfPropertyPlantAndEquipmentInvCF": "jpderived:PurchaseOfPropertyPlantAndEquipment",
            # one line for both, as Sony's below (233 company-years); 'fixed assets' alone (PurchaseOfNoncurrentAssets) is
            # not taken: it can hold investments
            "jppfs:PurchaseOfPropertyPlantAndEquipmentAndIntangibleAssetsInvCF": "jpderived:PurchaseOfPropertyPlantAndEquipmentAndIntangibleAssets",
            "jpigp:PurchaseOfPropertyPlantAndEquipmentAndIntangibleAssetsInvCF": "jpderived:PurchaseOfPropertyPlantAndEquipmentAndIntangibleAssets",
            "jpigp:DividendsPaidToOwnersOfParentFinCF": "jpderived:DividendsPaidToOwnersOfParent",
            "jpigp:DividendsPaidFinCF": "jpderived:DividendsPaid",
            # Toyota's own capex line: fixed assets excluding the vehicles leased to finance customers (2.15tn in
            # FY2026; with the leased vehicles 4.9tn); its reports have no standard PP&E purchase line
            "jpext:AdditionsToFixedAssetsExcludingEquipmentLeasedToOthersInvCFIFRS": "jpderived:PurchaseOfPropertyPlantAndEquipment"}
UNITS = {"JPY": "iso4217:JPY", "JPYPerShares": "iso4217:JPY/xbrli:shares", "shares": "xbrli:shares"}


def read_table(data: bytes) -> pd.DataFrame:
    t = pd.read_csv(io.BytesIO(data), sep="\t", encoding="utf-16", dtype=str, keep_default_na=False)
    t.columns = ["element", "caption", "context", "relative", "consolidation", "period", "unit_id", "unit", "value"]
    return t


def cover(t: pd.DataFrame) -> dict:
    """The report's own data: accounting standard, consolidated or not, the two years' dates."""
    d = dict(zip(t.element.str.split(":").str[1], t.value))
    day = lambda k: date.fromisoformat(d[k]) if re.fullmatch(r"\d{4}-\d\d-\d\d", d.get(k, "")) else None
    return {"standard": d.get("AccountingStandardsDEI"), "edinet_code": d.get("EDINETCodeDEI"),
            "consolidated": d.get("WhetherConsolidatedFinancialStatementsArePreparedDEI", "true") == "true",
            "current": (day("CurrentFiscalYearStartDateDEI"), day("CurrentFiscalYearEndDateDEI")),
            "previous": (day("PreviousFiscalYearStartDateDEI"), day("PreviousFiscalYearEndDateDEI"))}


def concept_of(element: str) -> str | None:
    prefix, _, name = element.partition(":")
    if prefix == "jppfs_cor":
        return f"jppfs:{name}"
    if prefix == "jpigp_cor":
        return f"jpigp:{re.sub(r'IFRS$', '', name)}"
    if prefix == "jpcrp_cor" and name.endswith("SummaryOfBusinessResults"):
        return f"jpsum:{re.sub(r'(IFRS|USGAAP|JMIS)$', '', name[: -len('SummaryOfBusinessResults')])}"
    if re.match(r"jpcrp\d+-\w+_E\d+-\d+$", prefix):
        return f"jpext:{name}"
    return None


def number(v: str) -> float | None:
    v = (v or "").replace(",", "").strip()
    try:
        return float(v)
    except ValueError:
        return None


SUMMARY_VARIANT = {"IFRS": "IFRS", "US GAAP": "USGAAP", "JMIS": "JMIS", "Japan GAAP": ""}


def summary_variant(element: str) -> str | None:
    """The standard a summary line is in: 'IFRS', 'USGAAP', 'JMIS', '' (Japan GAAP); None for any other element."""
    if not (element.startswith("jpcrp_cor:") and element.endswith("SummaryOfBusinessResults")):
        return None
    m = re.search(r"(IFRS|USGAAP|JMIS)$", element[: -len("SummaryOfBusinessResults")])
    return m.group(1) if m else ""


def own_standard_only(f: pd.DataFrame, standard: str | None) -> pd.DataFrame:
    """The summary in the report's own standard: around a change of standard it holds both (MS&AD FY2026: net income
    510.6bn under IFRS and 787.3bn under Japan GAAP), and both would become one name (131 reports, 2026-11-23). For each
    date, when any summary line is in the report's standard, the lines in another standard are left out."""
    want = SUMMARY_VARIANT.get(standard or "")
    if want is None or f.empty:
        return f.drop(columns="variant")
    s = f.variant.notna()
    own_dates = set(f.end[s & (f.variant == want)])
    other = s & (f.variant != want) & f.end.isin(own_dates)
    return f[~other].drop(columns="variant")


def report_facts(t: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    c = cover(t)
    out = []
    for el, ctx, unit_id, v in zip(t.element, t.context, t.unit_id, t.value):
        concept = concept_of(el)
        if concept is None or unit_id not in UNITS:
            continue
        base, _, member = ctx.partition("_")
        if base not in CONTEXTS:
            continue
        member = "_" + member if member else ""
        if c["consolidated"]:
            dims = "" if member == "" else json.dumps({"jp:Context": member[1:]})
        else:
            dims = "" if member == SEPARATE else json.dumps({"jp:Context": member[1:] or "Consolidated"})
        x = number(v)
        if x is None:
            continue
        which, kind = CONTEXTS[base]
        start, end = c[which]
        if end is None or (kind == "duration" and start is None):
            continue
        out.append({"concept": concept, "period_type": kind, "start": start if kind == "duration" else None, "end": end,
                    "unit": UNITS[unit_id], "value": x, "decimals": "0", "dimensions": dims, "variant": summary_variant(el)})
    f = own_standard_only(pd.DataFrame(out, columns=[*COLUMNS, "variant"]), c["standard"]).drop_duplicates(["concept", "period_type", "start", "end", "unit", "value", "dimensions"])
    return pd.concat([f, derived(f, c["standard"])], ignore_index=True), c


def derived(f: pd.DataFrame, standard: str | None) -> pd.DataFrame:
    plain = f[f.dimensions == ""]
    add = []
    for src, dst in OUTFLOWS.items():
        for r in plain[plain.concept == src].itertuples():
            add.append({**r._asdict(), "concept": dst, "value": -r.value})
    if standard == "Japan GAAP":
        inst = plain[plain.period_type == "instant"]
        for end, g in inst.groupby("end"):
            v = dict(zip(g.concept, g.value))
            if "jppfs:NetAssets" in v:
                owners = v["jppfs:NetAssets"] - v.get("jppfs:SubscriptionRightsToShares", 0.0) - v.get("jppfs:NonControllingInterests", 0.0)
                add.append({"concept": "jpderived:EquityAttributableToOwnersOfParent", "period_type": "instant", "start": None,
                            "end": end, "unit": "iso4217:JPY", "value": owners, "decimals": "0", "dimensions": ""})
    # banks (Japan GAAP): net interest income = income - expense (equal to Yahoo's in 44 of 44 bank years); loans net
    # of the balance sheet's allowance, as metric_definitions.csv defines them
    for (end, kind), g in plain.groupby(["end", "period_type"]):
        v, start = dict(zip(g.concept, g.value)), g.start.iloc[0]
        for a, b, sign, dst in (("jppfs:InterestIncomeOIBNK", "jppfs:InterestExpensesOEBNK", -1, "jpderived:NetInterestIncome"),
                                ("jppfs:LoansAndBillsDiscountedAssetsBNK", "jppfs:AllowanceForLoanLossesAssetsBNK", 1, "jpderived:NetLoans")):
            if a in v and b in v:
                add.append({"concept": dst, "period_type": kind, "start": start if kind == "duration" else None, "end": end,
                            "unit": "iso4217:JPY", "value": v[a] + sign * v[b], "decimals": "0", "dimensions": ""})
    d = pd.DataFrame(add, columns=COLUMNS + ["Index"]).drop(columns="Index", errors="ignore")
    return d[COLUMNS]


def chosen_reports(lists_dir, reports_dir) -> pd.DataFrame:
    """One report per company and year end: the latest submission (an amendment replaces the report it corrects)."""
    from pipeline.fetch_edinet import annual_reports
    have = {p.stem: p for p in reports_dir.glob("*/*.csv")}
    r = annual_reports(lists_dir, {p.parent.name for p in have.values()})
    r = r[r.docID.isin(have)].sort_values("submitDateTime")
    r = r.drop_duplicates(["edinetCode", "periodEnd"], keep="last")
    return r.assign(file=r.docID.map(lambda d: have[d].as_posix()))


def latest_per_year(manifest: pd.DataFrame) -> pd.DataFrame:
    """One report per company and year end, the latest submission: the filing lists give an amendment without the
    period of the report it replaces, so chosen_reports cannot pair them (155 year ends were listed twice,
    2026-11-23: the same facts under two reports). The reports are extracted in order of submission, so the fact
    file already holds the latest one."""
    m = manifest.sort_values("submitted", kind="stable").drop_duplicates(["edinet_code", "period_end"], keep="last")
    return m.sort_values(["edinet_code", "period_end"]).reset_index(drop=True)


EXTRACTED = Path("data/processed/edinet_extracted.csv")   # D106: every report read (here: paths.py is a build rule)


def code_stamp() -> str:
    """This file's code, hashed: facts extracted by other code are extracted again."""
    import hashlib
    return hashlib.sha256(Path(__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest()[:16]


def main(argv: list[str] | None = None) -> int:
    logs.setup()
    reps = chosen_reports(paths.EDINET_RAW / "lists", paths.EDINET_RAW / "reports")
    stamp = code_stamp()
    if not EXTRACTED.exists() and paths.EDINET_MANIFEST.exists() and reps.empty:
        # facts extracted before, no record of them and no report CSVs here (a cloud copy pushed before the record
        # existed): extracting nothing would write an empty manifest. Stop: the record is made where the CSVs are.
        log.error("no %s and no report CSVs, but a manifest exists: run this step once where the reports are kept",
                  EXTRACTED)
        return 1
    done = pd.read_csv(EXTRACTED, dtype=str) if EXTRACTED.exists() else pd.DataFrame(columns=["doc_id", "stamp"])
    old = pd.read_csv(paths.EDINET_MANIFEST, dtype=str) if paths.EDINET_MANIFEST.exists() and len(done) else pd.DataFrame()
    if len(done) and (done.stamp != stamp).any():
        missing = set(done.doc_id) - set(reps.docID)
        if missing:
            log.error("the extraction code changed (stamp %s) and %d recorded reports have no CSV here: re-extract them "
                      "where the reports are kept (python -m pipeline.fetch_edinet, then this step)", stamp, len(missing))
            return 1
        log.info("the extraction code changed: every report is extracted again")
        done, old = done.iloc[0:0], pd.DataFrame()
    # a recorded report whose facts file is gone is read again (when its CSV is here)
    have = set(done.doc_id)
    if len(old):
        gone = old[[not Path(f).exists() for f in old.file]]
        have -= set(gone.doc_id)
        old = old[~old.doc_id.isin(gone.doc_id)]
    latest = {(r.edinet_code, r.period_end): r.submitted for r in old.itertuples()} if len(old) else {}
    manifest, record = [], []
    for r in reps.itertuples():
        if r.docID in have:
            continue
        t = read_table(open(r.file, "rb").read())
        facts, c = report_facts(t)
        end = c["current"][1]
        record.append({"doc_id": r.docID, "stamp": stamp})
        if end is None:
            log.warning("%s %s: no fiscal year end in the cover data, not extracted", r.edinetCode, r.docID)
            continue
        if str(latest.get((r.edinetCode, end.isoformat()), "")) > str(r.submitDateTime):
            continue                            # a later report of that year is already the year's facts
        out = paths.EDINET_FACTS / r.edinetCode / f"{end.isoformat()}.parquet"
        out.parent.mkdir(parents=True, exist_ok=True)
        write_parquet(facts, out, index=False)
        latest[(r.edinetCode, end.isoformat())] = r.submitDateTime
        manifest.append({"edinet_code": r.edinetCode, "sec_code": str(r.secCode)[:4] if isinstance(r.secCode, str) else "", "doc_id": r.docID,
                         "doc_type": r.docTypeCode, "period_end": end.isoformat(), "submitted": r.submitDateTime,
                         "standard": c["standard"], "consolidated": c["consolidated"], "facts": len(facts),
                         "file": out.as_posix()})
    log.info("reports read: %d new, %d already extracted", len(record), len(have))
    if record:
        write_csv(pd.concat([done, pd.DataFrame(record)], ignore_index=True), EXTRACTED, index=False)
    new = pd.DataFrame(manifest)
    both = pd.concat([old, new], ignore_index=True) if len(old) else new
    m = latest_per_year(both) if len(both) else pd.DataFrame()
    write_csv(m, paths.EDINET_MANIFEST, index=False)
    log.info("extracted %d reports of %d companies (%s) -> %s", len(m), m.edinet_code.nunique() if len(m) else 0,
             m.standard.value_counts().to_dict() if len(m) else {}, paths.EDINET_MANIFEST)
    return 0


if __name__ == "__main__":
    sys.exit(main())
