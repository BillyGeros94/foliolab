"""Which tags a company uses: map overrides, sector top lines, banks (D40).

Part of the financials build: pipeline/build_financials.py runs the parts in order."""

import pandas as pd

from pipeline import paths
from pipeline.build_db import YAHOO
from pipeline.financials.common import log
from pipeline.yahoo_files import read_yahoo


SECTOR_REVENUE = paths.SECTOR_REVENUE


MAP_OVERRIDES = paths.METRIC_MAP_OVERRIDES
_OVERRIDES = pd.read_csv(MAP_OVERRIDES, dtype={"priority": int}) if MAP_OVERRIDES.exists() else pd.DataFrame()


def company_map(mmap: pd.DataFrame, cid: str) -> pd.DataFrame:
    """The tag map with a company's reviewed overrides on top (priority 0): a tag a company uses
    for a metric's total that the general map cannot rank right for everyone (D32)."""
    if _OVERRIDES.empty:
        return mmap
    o = _OVERRIDES[_OVERRIDES.company_id == cid]
    return pd.concat([o[["metric", "taxonomy", "concept", "priority"]], mmap], ignore_index=True) if len(o) else mmap


def sector_group(sector: str | None, industry: str | None) -> str | None:
    """The sector groups whose top line is not tagged as revenue (D40), from Yahoo's labels."""
    sector, industry = str(sector or ""), str(industry or "")
    if industry.startswith("Insurance"):
        return "insurance"
    if sector == "Real Estate" or industry.startswith("REIT"):
        return "real_estate"
    if industry == "Asset Management":         # not 'Capital Markets': a broker's fee income is part of its income
        return "asset_management"
    if industry in ("Credit Services", "Mortgage Finance"):
        return "lender"
    return None


_SECTOR_REVENUE = pd.read_csv(SECTOR_REVENUE, dtype={"priority": int}) if SECTOR_REVENUE.exists() else pd.DataFrame()


def sector_map(cmap: pd.DataFrame, group: str | None, table: pd.DataFrame | None = None) -> pd.DataFrame:
    """Revenue for sectors that report their top line under another name (D40): insurers'
    insurance revenue, property companies' rental income, asset managers' fee income. Added
    below every ordinary revenue tag, so a company that tags revenue keeps it; the figure's
    concept column says which line it is."""
    t = _SECTOR_REVENUE if table is None else table
    if not group or t.empty:
        return cmap
    rows = t[t.sector_group == group].assign(metric="revenue")
    return pd.concat([cmap, rows[["metric", "taxonomy", "concept", "priority"]]], ignore_index=True) if len(rows) else cmap


def validate_sector_revenue(rows: list[dict], yahoo_revenue: dict, group: str | None, dropped: list) -> list[dict]:
    """Rental income is a property company's top line only when renting is its main business. For
    developers it is a sideline (Altarea 2022: EUR 210m of rent, EUR 3.0bn of revenue; One United
    Properties): when a company's rental income is under 40% of Yahoo's total revenue (median of
    the years Yahoo has, positive totals only), its sector revenue is dropped (D40)."""
    if group != "real_estate" or not yahoo_revenue:
        return rows
    concepts = set(_SECTOR_REVENUE[_SECTOR_REVENUE.sector_group == group].concept) if not _SECTOR_REVENUE.empty else set()
    mine = [r for r in rows if r.get("metric") == "revenue" and str(r.get("concept", "")).split(":")[-1] in concepts]
    ratios = []
    for r in mine:
        end = pd.Timestamp(str(r["fiscal_year_end"])[:10])
        y = next((v for k, v in yahoo_revenue.items() if abs((pd.Timestamp(str(k)[:10]) - end).days) <= 7), None)
        if y and y > 0 and r.get("value") is not None and pd.notna(r.get("value")):
            ratios.append(r["value"] / y)
    if ratios and float(pd.Series(ratios).median()) < 0.4:
        dropped += [{"fiscal_year_end": r["fiscal_year_end"], "concept": r["concept"], "value": r.get("value"), "yahoo": None} for r in mine]
        log.info("sector revenue dropped: rental income is %.0f%% of Yahoo's revenue (a sideline)", 100 * float(pd.Series(ratios).median()))
        return [r for r in rows if r not in mine]
    return rows


def is_bank(facts: pd.DataFrame, ticker: str) -> bool:
    y = read_yahoo(YAHOO, ticker)
    industry = (y["info"].get("industry") or "") if y is not None else ""
    if "bank" in industry.lower():
        return True
    if industry:
        return False
    concepts = set(facts.concept)
    return bool({"DepositsFromCustomers", "Deposits"} & concepts) and bool({"InterestRevenueExpense", "InterestIncomeExpenseNet"} & concepts)
