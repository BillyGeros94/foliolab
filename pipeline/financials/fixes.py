"""Reviewed fixes: reference/value_fixes.csv and EPS as printed in the report (D36).

Part of the financials build: pipeline/build_financials.py runs the parts in order."""

import math
import re
from pathlib import Path

import pandas as pd

from pipeline import paths

from pipeline.financials.common import SEC_FACTS, _add_note, log, unit_kind


VALUE_FIXES = paths.VALUE_FIXES
_FIXES = pd.read_csv(VALUE_FIXES, dtype={"fiscal_year_end": str}) if VALUE_FIXES.exists() else pd.DataFrame()


def _filing_has(filing_id, end: str, value: float, cid: str = "") -> bool:
    """The value among ALL facts (dimensional ones too) of one filing, for that year end: an ESEF
    report's facts, or a SEC filing's (by accession number) in the company's companyfacts."""
    m = re.match(r"(\w{20})-(\d{4}-\d{2}-\d{2})-ESEF", str(filing_id))
    if m:
        p = paths.ESEF_FACTS / m.group(1) / f"{m.group(2)}.parquet"
        if not p.exists():
            return False
        f = pd.read_parquet(p, columns=["end", "value"])
        return bool(((f.end.astype(str) == end) & (f.value == value)).any())
    p = SEC_FACTS / f"{cid.split(':')[-1]}.parquet"
    if not cid.startswith("CIK:") or not p.exists():
        return False
    f = pd.read_parquet(p, columns=["accn", "end", "value"], filters=[("accn", "==", str(filing_id))])
    return bool(((f.end.astype(str) == end) & (f.value == value)).any())


def apply_value_fixes(rows: list[dict], cid: str, facts: pd.DataFrame) -> list[dict]:
    """Reviewed one-off fixes for filing errors no general rule can tell apart (D33): drop a
    figure the filing contradicts, take the filing's own fact where it swapped two contexts, or
    negate a figure the page prints as a loss (in brackets) but the tag carries as positive.
    A `set` value must exist in that very filing for that year end (any context), so a fix can
    never bring in a number the filing does not contain."""
    if _FIXES.empty:
        return rows
    fixes = _FIXES[_FIXES.company_id == cid]
    out = rows
    for f in fixes.itertuples():
        hit = [r for r in out if str(r["fiscal_year_end"]) == f.fiscal_year_end and (r["metric"] == f.metric or f.metric == "*")]
        if not hit:
            log.warning("value fix for %s %s %s finds no row", cid, f.fiscal_year_end, f.metric)
            continue
        if f.action == "drop":
            out = [r for r in out if r not in hit]
            log.info("dropped by value fix: %s %s %s", cid, f.fiscal_year_end, f.metric)
        elif f.action == "set":
            r = hit[0]
            assert _filing_has(r.get("filing_id"), f.fiscal_year_end, float(f.value), cid), \
                f"value fix {cid} {f.fiscal_year_end} {f.metric}: {f.value} is not in filing {r.get('filing_id')}"
            r["value"] = r["value_reported"] = r["value_latest"] = float(f.value)
            _add_note(r, "value_fix: the filing's own fact under a swapped context (reference/value_fixes.csv)")
        elif f.action == "keep_original":
            # a later report's comparative swapped two lines (Norsk Hydro 2021 EPS in the FY2022 report)
            r = hit[0]
            r["value_latest"] = r.get("value_reported")
            _add_note(r, "value_fix: later report's comparative swapped lines; the year's own report kept (reference/value_fixes.csv)")
        elif f.action == "scale":
            # a whole report tagged in thousands without a scale (Digitalist 2021): metric '*' = every
            # amount of that year; figures shown from later reports keep their own value
            for r in hit:
                if f.metric == "*" and unit_kind(r.get("unit", "")) != "currency":
                    continue
                rep = r.get("value_reported")
                if rep is not None and pd.notna(rep):
                    shown_original = r.get("value") == rep
                    r["value_reported"] = rep * float(f.value)
                    if shown_original:
                        r["value"] = r["value_reported"]
                if r.get("filing_id_latest") == r.get("filing_id") and r.get("value_latest") is not None and pd.notna(r.get("value_latest")):
                    r["value_latest"] = r["value_latest"] * float(f.value)
                _add_note(r, f"value_fix: the report is tagged without its scale, x{float(f.value):g} (reference/value_fixes.csv)")
        elif f.action == "scale_all":
            # the same slip in every report that covers the year (Tatry Mountain Resorts: shares x1000 and EPS x0.01
            # in its own report and in the next report's comparative): the year's own figure and the later
            # restatement are scaled alike, so a restated figure keeps its restatement
            for r in hit:
                for k in ("value", "value_reported", "value_latest"):
                    if r.get(k) is not None and pd.notna(r.get(k)):
                        r[k] = r[k] * float(f.value)
                _add_note(r, f"value_fix: every report covering the year carries the slip, x{float(f.value):g} "
                             "(reference/value_fixes.csv)")
        elif f.action == "currency":
            # a report tagged with the wrong currency code: the numbers are right, the label is not (found
            # 2026-11-17: Josef Manner FY2025 'FJD' for EUR, Wise FY2025 'GIP' for GBP; the next report repeats
            # the same numbers under the right code). Only the label of money and per-share figures changes.
            new = str(f.value).strip().upper()
            assert re.fullmatch(r"[A-Z]{3}", new), f"currency fix {cid} {f.fiscal_year_end}: {f.value!r} is not a currency code"
            for r in hit:
                if unit_kind(r.get("unit", "")) not in ("currency", "currency_per_share"):
                    continue
                u = str(r["unit"])
                cur = re.sub(r"(?i)iso4217:", "", u).split("/")[0]
                if cur != new:
                    r["unit"] = u.replace(cur, new, 1)
                    _add_note(r, f"value_fix: the report tags {cur} for {new}; the next report repeats the numbers as {new} "
                                 "(reference/value_fixes.csv)")
        elif f.action == "negate":
            # the page prints the figure in brackets (a loss) but the tag lacks sign="-" (Digital Bros FY2024)
            r = hit[0]
            for k in ("value", "value_reported", "value_latest"):
                if r.get(k) is not None and pd.notna(r.get(k)) and r[k] > 0:
                    r[k] = -r[k]
            _add_note(r, "value_fix: printed in brackets, tagged without the minus sign (reference/value_fixes.csv)")
    return out


PRINTED_EPS = paths.PRINTED_EPS


def load_printed_eps(path: Path = PRINTED_EPS) -> dict:
    """(filing_id, year end, concept) -> the EPS as printed in the report (read_printed_eps, D36).
    A fact printed with two different values in one report is left out (no single answer)."""
    if not path.exists():
        return {}
    p = pd.read_csv(path, dtype={"filing_id": str, "end": str, "concept": str}).dropna(subset=["printed"])
    g = p.groupby(["filing_id", "end", "concept"]).printed.agg(["min", "max"])
    g = g[g["min"] == g["max"]]
    return dict(zip(g.index, g["min"]))


_PRINTED = load_printed_eps()


def apply_printed_eps(rows: list[dict], printed: dict | None = None) -> list[dict]:
    """EPS as printed in the report where the tagged figure differs from it by an exact power of
    ten: a wrong scale attribute (Ipsen 2021: "7,82" tagged x1000) or a misdeclared decimal mark
    (Unibios 2025: "0.0859" read as 859). The tagged sign is kept: the printed text carries none
    (D36). Any other difference is not a slip of scale and is left to the checks."""
    printed = _PRINTED if printed is None else printed
    if not printed:
        return rows
    for r in rows:
        if r["metric"] not in ("eps_basic", "eps_diluted"):
            continue
        concept = str(r.get("concept", "")).split(":")[-1]
        end = str(r["fiscal_year_end"])[:10]
        for key, fid in (("value_reported", r.get("filing_id")), ("value_latest", r.get("filing_id_latest"))):
            e, pv = r.get(key), printed.get((str(fid), end, concept))
            if e is None or pd.isna(e) or e == 0 or not pv:
                continue
            k = math.log10(abs(e) / pv)
            if abs(k - round(k)) > 1e-6 or round(k) == 0:
                continue
            r[key] = math.copysign(pv, e)
            note = f"eps_as_printed (tagged x1e{round(k)})"
            if note not in str(r.get("correction") or ""):
                _add_note(r, note)
        rep, lat = r.get("value_reported"), r.get("value_latest")
        if rep is not None and pd.notna(rep):
            r["value"] = rep
        elif lat is not None and pd.notna(lat):
            r["value"] = lat
        # neither: a derived EPS (continuing + discontinued, D46) keeps its own value
    return rows
