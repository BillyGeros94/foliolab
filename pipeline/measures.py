"""Every measure the agent can rank, screen, compare or benchmark, defined once (agent step 5, D68-D69): the
serving database computes them into company_years; the agent's catalog and templates read the definitions here.

Ratios come from the company's own figures of the same year (currencies cancel). Market measures use the
split-adjusted month-end price nearest the fiscal year end and the year's share count on today's basis, only
where the reported share count agrees with the listing's (an ADR or a second share class breaks price x shares).
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Ratio:
    num: str
    den: str
    label: str
    percent: bool               # shown as a percentage, else as a multiple (x)
    positive_den: bool = False  # only with a positive denominator (a payout of a loss means nothing)
    banks: bool = False         # a bank ratio


RATIOS = {
    "net_margin": Ratio("net_income", "revenue", "Net margin", True),
    "operating_margin": Ratio("operating_income", "revenue", "Operating margin", True),
    "roe": Ratio("net_income", "total_equity", "Return on equity", True),
    "debt_to_equity": Ratio("total_liabilities", "total_equity", "Liabilities to equity", False),
    "equity_to_assets": Ratio("total_equity", "total_assets", "Equity to assets", True),
    "payout_ratio": Ratio("dividends_paid", "net_income", "Payout ratio", True, positive_den=True),
    "cash_conversion": Ratio("operating_cash_flow", "net_income", "Cash conversion (operating cash flow / net income)",
                             False, positive_den=True),
    "capex_intensity": Ratio("capex", "revenue", "Capex to revenue", True, positive_den=True),
    "loan_to_deposit": Ratio("loans_to_customers", "customer_deposits", "Loans to deposits", True, positive_den=True,
                             banks=True),
    "nii_to_assets": Ratio("net_interest_income", "total_assets", "Net interest income to assets", True,
                           positive_den=True, banks=True),
    "cost_of_risk": Ratio("loan_loss_provisions", "loans_to_customers", "Cost of risk (provisions / loans)", True,
                          positive_den=True, banks=True),
}

MARKET = {   # measure -> (label, unit): 'currency' (EUR), 'multiple' or 'percent'
    "market_value": ("Market value", "currency"),
    "pe": ("Price to earnings", "multiple"),
    "pb": ("Price to book", "multiple"),
    "ps": ("Price to sales", "multiple"),
    "dividend_yield": ("Dividend yield", "percent"),
}

PB_RANGE = (0.02, 200)       # price to book outside this: the figures or the share count are wrong (D59)
SHARES_AGREE = (0.8, 1.25)   # reported shares / the listing's shares, both on today's basis
PRICE_DAYS = 10              # the month-end price at most this far from the fiscal year end
SHARES_STABLE = (0.8, 1.25)  # the year's weighted shares against the years before and after: outside, shares were
                             # issued or bought back in bulk (Atos, Dec 2024) and the average is not the year-end count
PE_MIN = 1.0                 # a price to earnings below 1 is a data error or a one-off gain, not a valuation
YIELD_MAX = 0.30             # a dividend yield above 30%: a special payout or a wrong figure - not shown


def ratio_sql(name: str, num: str, den: str) -> str:
    """The ratio from two columns of the same year's reported figures."""
    r = RATIOS[name]
    cond = f"{den} > 0" if r.positive_den else f"{den} <> 0"
    return f"CASE WHEN {cond} THEN {num} / {den} END"
