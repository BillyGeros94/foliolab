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
    # a margin of a negative revenue, a return on or a leverage of negative equity mean nothing: a loss over negative
    # equity showed as a positive ROE (uniQure 2024: -221m / -6m = +3,548%)
    "net_margin": Ratio("net_income", "revenue", "Net margin", True, positive_den=True),
    "operating_margin": Ratio("operating_income", "revenue", "Operating margin", True, positive_den=True),
    "roe": Ratio("net_income", "total_equity", "Return on equity", True, positive_den=True),
    "debt_to_equity": Ratio("total_liabilities", "total_equity", "Liabilities to equity", False, positive_den=True),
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


# Across companies (rankings, screens, scatters), a ratio over a base near zero is not comparable: a holding company
# with EUR 1,225 of revenue had a net margin of 4,329,286%, Ericsson's 2024 profit near zero a P/E of 14,974. Each
# company's own answers keep the figure; a list across companies leaves it out and says how many and why.
# measure -> (condition on company_years, with {c} for the measure's column and {floor} for MIN_REVENUE_EUR; the
# reason in words)
MIN_REVENUE_EUR = 1e7
COMPARABLE = {
    "net_margin": ("{rev} >= {floor} AND abs({c}) <= 1", "revenue under EUR 10m or a margin beyond ±100%"),
    "operating_margin": ("{rev} >= {floor} AND abs({c}) <= 1", "revenue under EUR 10m or a margin beyond ±100%"),
    "capex_intensity": ("{rev} >= {floor} AND {c} <= 1", "revenue under EUR 10m or capex above revenue"),
    "roe": ("abs({c}) <= 1", "a return beyond ±100% (equity near zero)"),
    "payout_ratio": ("{c} <= 3", "a payout above 300% (profit near zero)"),
    "cash_conversion": ("abs({c}) <= 10", "cash conversion beyond ±10x (profit near zero)"),
    "pe": ("{c} <= 200", "a P/E above 200 (profit near zero)"),
    "ps": ("{rev} >= {floor}", "revenue under EUR 10m"),
}


def comparable_sql(name: str, alias: str = "y") -> str | None:
    """The condition (on company_years as `alias`) for a measure to be compared across companies, or None."""
    if name not in COMPARABLE:
        return None
    return "(" + COMPARABLE[name][0].format(c=f"{alias}.{name}", rev=f"{alias}.revenue_eur", floor=MIN_REVENUE_EUR) + ")"


def ratio_sql(name: str, num: str, den: str) -> str:
    """The ratio from two columns of the same year's reported figures."""
    r = RATIOS[name]
    cond = f"{den} > 0" if r.positive_den else f"{den} <> 0"
    return f"CASE WHEN {cond} THEN {num} / {den} END"
