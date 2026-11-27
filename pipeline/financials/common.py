"""Constants and small helpers every part of the build uses.

Part of the financials build: pipeline/build_financials.py runs the parts in order."""

import logging
import re

import pandas as pd

from pipeline import paths


MAP = paths.METRIC_MAP
DEFS = paths.METRIC_DEFINITIONS
IFRS_NAMES = set(pd.read_csv(MAP).query("taxonomy == 'ifrs-full'").concept) if MAP.exists() else set()
SEC_FACTS = paths.SEC_FACTS
BALANCE = {"Assets", "LiabilitiesAndStockholdersEquity", "EquityAndLiabilities"}
RESTATED = 0.005
REVENUE_PARTS = ["RevenueFromSaleOfGoods", "RevenueFromRenderingOfServices", "OtherRevenue"]
# D46: a total that is tagged only as its parts. (taxonomy, main part, parts that must also be
# there, parts added when there). Exact by definition: basic EPS = continuing + discontinued.
PART_SUMS = {
    "eps_basic": [("ifrs-full", "BasicEarningsLossPerShareFromContinuingOperations", [], ["BasicEarningsLossPerShareFromDiscontinuedOperations"]),
                  ("us-gaap", "IncomeLossFromContinuingOperationsPerBasicShare", [], ["IncomeLossFromDiscontinuedOperationsNetOfTaxPerBasicShare"])],
    "eps_diluted": [("ifrs-full", "DilutedEarningsLossPerShareFromContinuingOperations", [], ["DilutedEarningsLossPerShareFromDiscontinuedOperations"]),
                    ("us-gaap", "IncomeLossFromContinuingOperationsPerDilutedShare", [], ["IncomeLossFromDiscontinuedOperationsNetOfTaxPerDilutedShare"])],
    "operating_cash_flow": [("ifrs-full", "CashFlowsFromUsedInOperatingActivitiesContinuingOperations", [],
                             ["CashFlowsFromUsedInOperatingActivitiesDiscontinuedOperations"])],
    "profit_before_tax": [("us-gaap", "IncomeLossFromContinuingOperationsBeforeIncomeTaxesDomestic",
                           ["IncomeLossFromContinuingOperationsBeforeIncomeTaxesForeign"], [])],
}
# a continuing-operations figure stands for the total only when the report shows no profit from
# discontinued operations (a 2021 report with a disposal gain: continuing EPS 0.022, total 0.12)
DISCONTINUED = {"ifrs-full": "ProfitLossFromDiscontinuedOperations", "us-gaap": "IncomeLossFromDiscontinuedOperationsNetOfTax"}
PART_SUM_CONCEPTS = {c for v in PART_SUMS.values() for _, m, req, opt in v for c in [m, *req, *opt]} | set(DISCONTINUED.values())
# balance-sheet reconciliation (D28): equity variants in preference order, and the mezzanine tags
EQUITY_VARIANTS = [("StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",),
                   ("Equity",),
                   ("StockholdersEquity", "MinorityInterest"),
                   ("EquityAttributableToOwnersOfParent", "NoncontrollingInterests"),
                   ("StockholdersEquity",),
                   ("EquityAttributableToOwnersOfParent",)]
TEMP_EQUITY = ["TemporaryEquityCarryingAmountIncludingPortionAttributableToNoncontrollingInterests",
               "TemporaryEquityCarryingAmountAttributableToParent", "TemporaryEquityCarryingAmount",
               "RedeemableNoncontrollingInterestEquityCarryingAmount", "RedeemableNoncontrollingInterestEquityFairValue",
               "RedeemableNoncontrollingInterestEquityCommonCarryingAmount", "RedeemableNoncontrollingInterestEquityOtherCarryingAmount",
               "RedeemableNoncontrollingInterestEquityOtherFairValue", "RedeemableNoncontrollingInterestEquityPreferredCarryingAmount",
               "TemporaryEquityRedemptionValue"]
RECONCILE_CONCEPTS = {c for v in EQUITY_VARIANTS for c in v} | set(TEMP_EQUITY) | {"Liabilities"}
BLOCK = ("total_liabilities", "temporary_equity", "total_equity")
FIT_TIGHT, FIT_LOOSE = 0.001, 0.005

log = logging.getLogger("build_financials")


def unit_kind(unit: str) -> str:
    u = str(unit)
    if "/" in u and "share" in u.lower():
        return "currency_per_share"
    if "share" in u.lower():
        return "shares"
    if re.fullmatch(r"(?i:iso4217:)?[A-Z]{3}", u):        # the prefix in any case: 11 reports write 'ISO4217:' (Electroaparataj)
        return "currency"
    return "other"


def clean_unit(unit: str) -> str:
    return re.sub(r"iso4217:|xbrli:", "", str(unit), flags=re.IGNORECASE)


def currency_of(unit: str) -> str:
    return clean_unit(unit).split("/")[0]


# the minorities' share of profit (D31); second choices seen in the D85 foreign filers: redeemable minorities only
# (Hamilton: 613m - 213m = the owners' 400m; Colliers, FirstService) and the continuing-operations share (FEMSA 2024:
# 40,236m - 13,501m = the owners' 26,735m, which is Yahoo's figure)
NCI_INCOME = pd.DataFrame([
    {"taxonomy": "us-gaap", "concept": "NetIncomeLossAttributableToNoncontrollingInterest", "priority": 1},
    {"taxonomy": "ifrs-full", "concept": "ProfitLossAttributableToNoncontrollingInterests", "priority": 1},
    {"taxonomy": "us-gaap", "concept": "NetIncomeLossAttributableToRedeemableNoncontrollingInterest", "priority": 2},
    {"taxonomy": "ifrs-full", "concept": "ProfitLossFromContinuingOperationsAttributableToNoncontrollingInterests",
     "priority": 2}])


def _refresh_value(r: dict) -> None:
    """The shown value after a correction: the original's, else the latest's; a derived figure
    with neither (D46) keeps its own."""
    rep, lat = r.get("value_reported"), r.get("value_latest")
    if rep is not None and pd.notna(rep):
        r["value"] = rep
    elif lat is not None and pd.notna(lat):
        r["value"] = lat


def _add_note(row: dict, note: str) -> None:
    row["correction"] = f"{row['correction']}; {note}" if row.get("correction") else note


def eps_fits(eps: float, shares: float, ni: float, tol: float = 0.10) -> bool:
    """EPS agrees with net income / shares: within 10%, or within EPS rounding (2 decimals)."""
    if not (eps and shares and ni):
        return False
    implied = ni / shares
    rounding = abs(eps) >= 0.01 and abs(implied - eps) <= 0.005      # tiny EPS: rounding would accept anything
    return abs(implied / eps - 1) <= tol or rounding


def _sign(x) -> int:
    return 0 if not x else (1 if x > 0 else -1)


def _num(r: dict | None, key: str) -> float | None:
    """The value of one filing (reported or latest), falling back to `value`; None if missing/NaN."""
    if r is None:
        return None
    x = r.get(key)
    x = r.get("value") if x is None or pd.isna(x) else x
    return None if x is None or pd.isna(x) else float(x)
