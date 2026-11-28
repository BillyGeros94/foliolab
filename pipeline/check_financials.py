"""Checks on the standard metrics (data/processed/financials.parquet).

1. identity      total assets = total liabilities + temporary equity + total equity (reported, not derived),
                 0.5%. When the filing's own 'total liabilities and equity' equals total assets, the gap is
                 items under company-specific tags: warning if under 10% of assets, else error.
2. eps_scale     basic EPS x weighted shares = net income within 5% (catches thousands-vs-units errors)
   eps_implied   years without a share count: net income / EPS 20x off the company's other years
   wrong_accounts  total assets 5x or more from Yahoo's: the year's figures from that report are errors (parent-only statements)
                 (error); EPS 20x off Yahoo's EPS of the year only (warning: Yahoo adjusts for splits)
3. vs_yahoo      revenue, net income, equity, cash, liabilities vs Yahoo's statements (latest values,
                 period ends within 7 days, same currency): <=2% ok, 2-20% definition difference
                 (warning), >20% error
4. plausibility  assets > 0; |value| < 1e14 (errors); revenue < 0 and cash < 0 (net of overdrafts) are warnings
5. newest year (stress test 2026-11-17: the checks needing a year on both sides never see it)
   newest_jump        total assets, revenue or equity 8x or more from the year before (warning)
   currency_switch    the newest year's currency differs from the year before (warning)
   currency_vs_yahoo  any year's currency differs from Yahoo's financial currency (warning)
   scale_vs_other_currency  a scale the build took against Yahoo while Yahoo is in another currency (D103, Pexip; warning)
   currency_blip      any year's currency differs from both neighbouring years (warning)
   market_value       market value 0.02-200x the newest book equity, else a warning (a consistent scale or currency error)
   vs_assets          cash, capex, dividends above total assets, operating cash flow above 5x (warning)
   newest_flow        the newest year's cash, capex, dividends or operating cash flow 300x from the year before (warning)
   restated_scale     first and later report 100x+ apart by a power of ten (warning)
   and an EPS warning whose first report fits is never explained by a rule
   revenue_restated  a later report moves a year's revenue by over 20% and no other line; explained when the
                 restated figure fits the next year better (a new basis) (warning)
   profit_restated  a later report moves a year's owners' profit by over 10% while revenue, operating income and equity
                 stand as first reported: the year mixes two reports (D99's lasting check, D103; warning, reviewed by a person)
6. one_report    owners' and total profit (or equity) moved apart by a restatement stand in no single report (D99): a later
                 report restated only some lines of the year (warning, never explained by a rule)
   profit_gap    owners' and total profit over 5% apart with no minorities in equity, opposite signs or the owners' above the
                 total, and no report's line for others' share equal to the gap (warning, never explained by a rule)

Every warning gets an explanation (a rule, or reference/reviewed_warnings.csv) or stays open.
Writes data/checks/financials_issues.csv and data/checks/financials_vs_yahoo.csv.
Run from the repo root:  python -m pipeline.check_financials
"""

import argparse
import sys

import pandas as pd

from pipeline import logs, paths
# the checks, by topic; re-exported so `from pipeline.check_financials import X` works for all of them
from pipeline.financial_checks.common import (BALANCE_METRICS, YAHOO, YAHOO_LINES, issue, log, yahoo_line)
from pipeline.financial_checks.statements import (JUMP_METRICS, NEWEST_METRICS, check_currency, check_currency_blip, check_currency_switch,
                                                  check_newest_flows, check_vs_assets,
                                                  check_identity, check_jumps, check_newest_year, check_plausibility,
                                                  check_profit_restated, check_restated_scale, check_revenue_restated,
                                                  check_scale_breaks, check_sign)
from pipeline.financial_checks.eps import (check_eps_diluted, check_eps_implied, check_eps_scale,
                                           consensus_shares)
from pipeline.financial_checks.yahoo import (_shown_filing, check_currency_vs_yahoo, check_market_value,
                                             check_scale_vs_other_currency, check_wrong_accounts, compare_yahoo)
from pipeline.financial_checks.one_report import check_one_report, check_profit_gap
from pipeline.financial_checks.reviews import (REVIEWED, SECTOR_TOP_LINES, VOLATILE, explain, row_value,
                                               same_figure, stamp_reviews)
from pipeline.safe_write import write_csv


__all__ = [
    'BALANCE_METRICS', 'JUMP_METRICS', 'NEWEST_METRICS', 'REVIEWED', 'SECTOR_TOP_LINES', 'VOLATILE', 'YAHOO', 'YAHOO_LINES',
    '_shown_filing', 'check_currency', 'check_eps_diluted', 'check_eps_implied', 'check_eps_scale',
    'check_identity', 'check_jumps', 'check_plausibility', 'check_scale_breaks', 'check_sign',
    'check_newest_year', 'check_profit_restated', 'check_restated_scale', 'check_revenue_restated', 'check_currency_switch', 'check_currency_vs_yahoo', 'check_currency_blip', 'check_market_value', 'check_vs_assets', 'check_newest_flows',
    'check_one_report', 'check_profit_gap', 'check_wrong_accounts', 'compare_yahoo', 'consensus_shares', 'explain', 'issue', 'log', 'row_value',
    'same_figure', 'stamp_reviews', 'yahoo_line', 'FIN', 'OUT', 'OUT_Y', 'main',
]


FIN = paths.FINANCIALS
MIRROR = "opposite signs: a sign slip, never explained by a rule"
OUT = paths.FINANCIALS_ISSUES
OUT_Y = paths.FINANCIALS_VS_YAHOO


def main(argv: list[str] | None = None) -> int:
    logs.setup()
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--stamp-reviews", action="store_true",
                    help="fill empty checked_value in reference/reviewed_warnings.csv with the current figure (D52), then check")
    ap.add_argument("--put-back", metavar="FILE", help="the update's held list: those companies' figures were put back and are older "
                    "than their reports on disk, so the checks that read the reports leave them out")
    args = ap.parse_args(argv)
    put_back = set(pd.read_csv(args.put_back, dtype=str).company_id) if args.put_back else set()
    from pipeline.build_db import companies_frames
    companies, ids = companies_frames()
    w = pd.read_parquet(FIN)
    w = w[w.company_id.isin(companies.company_id)]      # companies in reference/excluded_companies.csv are out
    if args.stamp_reviews:
        rv, n = stamp_reviews(pd.read_csv(REVIEWED, dtype=str), w)
        write_csv(rv, REVIEWED, index=False)
        log.info("reviews stamped with their figure: %d", n)
    tickers = dict(zip(companies.company_id, companies.yf_ticker))
    issues = (check_identity(w) + check_eps_scale(w, tickers) + check_eps_implied(w, tickers) + check_eps_diluted(w, tickers)
              + check_sign(w) + check_currency(w) + check_jumps(w) + check_scale_breaks(w) + check_plausibility(w)
              + check_wrong_accounts(w, tickers)
              + check_newest_year(w) + check_restated_scale(w) + check_revenue_restated(w) + check_profit_restated(w)
              + check_currency_switch(w, tickers)
              + check_currency_vs_yahoo(w, tickers) + check_scale_vs_other_currency(w, tickers)
              + check_currency_blip(w) + check_market_value(w, tickers)
              + check_vs_assets(w, tickers) + check_newest_flows(w) + check_one_report(w, ids, put_back=put_back)
              + check_profit_gap(w, ids, put_back=put_back))
    y = compare_yahoo(w, tickers)
    y["band"] = pd.cut(y["diff"].abs(), [-1, 0.02, 0.20, float("inf")], labels=["ok", "definition", "error"])
    for r in y[y.band == "error"].itertuples():
        mirror = -1.02 <= r.ours / r.yahoo <= -0.98          # the same figure with the other sign (battery round 4)
        issues.append(issue("vs_yahoo", "warning", r.company_id, r.fiscal_year_end, r.metric,
                            f"ours {r.ours:,.0f} vs Yahoo {r.yahoo:,.0f} ({r.diff:+.1%})"
                            + (f" ({MIRROR})" if mirror else "")))
    OUT.parent.mkdir(parents=True, exist_ok=True)
    issues = explain(pd.DataFrame(issues, columns=["check", "severity", "company_id", "fiscal_year_end", "metric", "detail"]), w, y)
    write_csv(issues, OUT, index=False)
    warn = issues[issues.severity == "warning"]
    log.info("warnings: %d explained, %d open (open ones need review)", warn.explanation.notna().sum(), warn.explanation.isna().sum())
    write_csv(y, OUT_Y, index=False)
    log.info("vs Yahoo by metric:\n%s", y.groupby(["metric", "band"], observed=True).size().unstack(fill_value=0).to_string())
    log.info("issues: %s", issues.groupby(["check", "severity"]).size().to_dict() if len(issues) else {})
    return 0


if __name__ == "__main__":
    sys.exit(main())
