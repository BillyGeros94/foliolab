"""Explanations of warnings: rules and reviewed entries, each held only for its figure (D52).

Part of the financials checks: pipeline/check_financials.py runs them in order."""

import pandas as pd

from pipeline import paths


REVIEWED = paths.REVIEWED_WARNINGS
VOLATILE = {"cash", "operating_cash_flow", "capex", "dividends_paid", "operating_income"}
SECTOR_TOP_LINES = {"InsuranceRevenue", "RentalIncomeFromInvestmentProperty", "RentalIncome", "OperatingLeaseLeaseIncome",
                    "FeeAndCommissionIncome", "RevenueAndOperatingIncome", "RevenueFromInterest"}
# the report's own cash-and-equivalents line (IFRS and US GAAP); with restricted cash where that is the tagged total
BANK_CASH_TAGS = {"CashAndCashEquivalents", "CashAndCashEquivalentsAtCarryingValue",
                  "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"}


def explain(issues: pd.DataFrame, w: pd.DataFrame, y: pd.DataFrame, reviewed: pd.DataFrame | None = None) -> pd.DataFrame:
    """Every warning gets an explanation, or stays open for review. Rules first (what the data
    itself shows), then reference/reviewed_warnings.csv (checked by hand or against the filings).
    Errors are never explained away: their figures are withheld (D34)."""
    out = issues.copy()
    out["explanation"] = None
    if out.empty:
        return out
    key = ["company_id", "fiscal_year_end", "metric"]
    wk = w.assign(fiscal_year_end=w.fiscal_year_end.astype(str).str[:10]).drop_duplicates(key).set_index(key)
    yk = y.assign(fiscal_year_end=y.fiscal_year_end.astype(str).str[:10]).drop_duplicates(key).set_index(key) if len(y) else None
    for i, r in out[out.severity == "warning"].iterrows():
        if "opposite signs: a sign slip" in str(r.detail):
            continue                    # EPS or Yahoo with the other sign (battery round 4): a person looks
        k = (r.company_id, str(r.fiscal_year_end)[:10], r.metric)
        row = wk.loc[k] if k in wk.index else None
        ydiff = yk.loc[k, "diff"] if yk is not None and k in yk.index else None
        yv = yk.loc[k, "yahoo"] if yk is not None and k in yk.index else None
        near = lambda a, b: a is not None and b is not None and pd.notna(a) and pd.notna(b) and b != 0 and abs(a / b - 1) <= 0.02
        e = None
        if r.check == "identity" and "filing balances" in str(r.detail):
            e = "the filing's own total balances: the gap is company-specific lines"
        elif r.check == "eps_diluted" and "Yahoo shows the same" in str(r.detail):
            e = "Yahoo shows the same diluted EPS: the company's own dilution (share classes, convertibles, warrants)"
        elif r.check == "eps_implied" and "Yahoo adjusts" in str(r.detail):
            e = "Yahoo restates past EPS for later splits; the figure is as published"
        elif r.check == "jump" and r.metric in VOLATILE:
            e = "a volatile line (one-offs, timing): informational"
        elif r.check == "jump" and ydiff is not None and pd.notna(ydiff) and abs(ydiff) <= 0.02:
            e = "Yahoo shows the same figure"
        elif r.check == "jump" and row is not None and row.filing_id != row.filing_id_latest and near(row.value_reported, row.value_latest):
            e = "a later report repeats the figure"
        elif r.check == "eps_scale" and "the first report fits" in str(r.detail):
            e = None                    # a later report broke EPS = net income / shares: never explained by a rule
        elif r.check == "newest_jump" and ydiff is not None and pd.notna(ydiff) and abs(ydiff) <= 0.02:
            e = "Yahoo shows the same figure"
        elif r.check == "newest_jump" and "changed shape, not scale" in str(r.detail):
            e = "the balance sheet changed shape too (equity against assets): a real change in the company, not a scale error"
        elif r.check == "newest_jump" and "the currency changed this year" in str(r.detail):
            e = "the currency changed this year: the switch itself is checked under currency_switch"
        elif r.check == "newest_flow" and r.metric == "cash" and ydiff is not None and pd.notna(ydiff) and abs(ydiff) <= 0.02:
            e = "Yahoo shows the same figure"
        elif r.check == "vs_assets" and "covered by the year before's total assets" in str(r.detail):
            e = "dividends paid out of the year before's assets: the proceeds of a sale distributed"
        elif r.check == "vs_assets" and "tiny asset base that Yahoo confirms" in str(r.detail):
            e = "a company spending more cash than its tiny asset base, funded by loans or new shares; Yahoo shows the same total assets"
        elif r.check == "restated_scale" and "in line with the company's other years" in str(r.detail):
            e = "the database shows the report in line with the company's other years; the other report has the wrong scale"
        elif r.check in ("currency_vs_yahoo", "currency_switch") and "use it in every year" in str(r.detail):
            e = "the company reports in this currency in every year; Yahoo labels the company with another currency"
        elif r.check in ("currency_vs_yahoo", "currency_switch") and "one switch, and Yahoo" in str(r.detail):
            e = "the company switched its reporting currency once; Yahoo's financial currency is the new one"
        elif r.check == "eps_scale" and "Yahoo shows the same" in str(r.detail):
            e = "Yahoo shows the same EPS: the company's own EPS basis (preference dividends, hybrid coupons, share weighting)"
        elif r.check == "eps_scale":
            x = pd.to_numeric(str(r.detail).split("=")[-1], errors="coerce")
            if pd.notna(x) and 0.8 <= x <= 1.25:
                e = "within the usual EPS bases (preferred dividends, hybrid coupons, share weighting)"
        elif r.check == "vs_yahoo" and row is not None and (near(row.value_reported, yv) or near(row.value_latest, yv)):
            e = "Yahoo uses the other report's figure (original or restated)"
        elif (r.check == "vs_yahoo" and r.metric == "cash" and row is not None and bool(row.get("is_bank"))
              and str(row.get("concept", "")).split(":")[-1] in BANK_CASH_TAGS and ydiff is not None and pd.notna(ydiff)
              and ydiff < 0):
            # banks only, our figure the report's own cash and cash equivalents, and below Yahoo's, never above:
            # Yahoo's line adds deposits with other banks and central banks (OTP, RBC, TD, Itau: 7-60% of Yahoo's)
            e = "a bank's cash and cash equivalents as its report defines them; Yahoo's cash line adds deposits with banks"
        elif r.check == "vs_yahoo" and r.metric == "revenue" and row is not None and str(row.get("concept", "")).split(":")[-1] in SECTOR_TOP_LINES:
            e = "revenue is the sector's top line (D40: insurance revenue, rental income, fee income); Yahoo's total is defined differently"
        out.at[i, "explanation"] = e
    rv = reviewed if reviewed is not None else (pd.read_csv(REVIEWED, dtype=str) if REVIEWED.exists() else None)
    if rv is not None and len(rv):
        rv = rv.drop_duplicates(["check"] + key).set_index(["check"] + key)
        for i, r in out[(out.severity == "warning") & out.explanation.isna()].iterrows():
            k = (r.check, r.company_id, str(r.fiscal_year_end)[:10], r.metric)
            if k not in rv.index:
                continue
            checked = pd.to_numeric(rv.loc[k].get("checked_value"), errors="coerce")
            now = row_value(wk, k[1:])
            if pd.notna(checked) and not same_figure(checked, now):
                # D52: the review was made against another figure; a later report changed it
                out.at[i, "detail"] = f"{r.detail} (reviewed against {checked:,.6g}; the figure is now {now:,.6g})"
                continue
            out.at[i, "explanation"] = rv.loc[k, "explanation"]
    return out


def row_value(wk: pd.DataFrame, k: tuple) -> float:
    """The figure the database shows for (company_id, fiscal_year_end, metric); NaN if none."""
    return float(wk.loc[k, "value"]) if k in wk.index and pd.notna(wk.loc[k, "value"]) else float("nan")


def same_figure(a: float, b: float) -> bool:
    """Equal up to float noise: a review holds only while the figure is the one it checked (D52)."""
    if pd.isna(a) or pd.isna(b):
        return pd.isna(a) and pd.isna(b)
    return abs(a - b) <= 1e-9 * max(abs(a), abs(b), 1.0)


def stamp_reviews(reviewed: pd.DataFrame, w: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    """Fill an empty checked_value with the figure the database shows now (D52). Only empty ones:
    a new review is made against the current figure; a filled one is never overwritten, or a changed
    figure would silently pass its old review."""
    key = ["company_id", "fiscal_year_end", "metric"]
    wk = w.assign(fiscal_year_end=w.fiscal_year_end.astype(str).str[:10]).drop_duplicates(key).set_index(key)
    out = reviewed.copy()
    if "checked_value" not in out:
        out["checked_value"] = None
    blank = out.checked_value.isna() | (out.checked_value.astype(str).str.strip() == "")
    n = 0
    for i in out[blank].index:
        v = row_value(wk, (out.at[i, "company_id"], str(out.at[i, "fiscal_year_end"])[:10], out.at[i, "metric"]))
        if pd.notna(v):
            out.at[i, "checked_value"] = repr(v)
            n += 1
    return out, n
