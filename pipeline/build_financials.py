"""Standard metrics per company and fiscal year, from the raw facts (D9, D23).

Rules
- Tags per metric come from reference/metric_map.csv, in priority order (taxonomy must match).
- Periods: stock metrics use the instant at the fiscal year end; flow metrics use a 350-380
  day duration ending on it (52/53-week years included).
- Two values per figure: value_reported from the year's OWN annual report (the original, not a
  later amendment), value_latest from the most recent report containing it. `value` is the
  reported one when it exists. restated = True when they differ by more than 0.5%.
- Derived (derived = True): total assets = current + non-current assets (UK layout); total
  liabilities = total assets - total equity; revenue = sales of goods + services + other
  revenue (IFRS reporters without a total, e.g. Novartis).
- Banks get no revenue (D9) and do get the bank metrics; other companies get no bank metrics.

Writes data/processed/financials.parquet.
Run from the repo root:  python -m pipeline.build_financials
Check a few companies after a reviewed fix:  python -m pipeline.build_financials --only LEI:...,CIK:... --out <file>
Apply it to the data (then check_financials and build_db):  python -m pipeline.build_financials --only ... --merge
"""

import sys
from pathlib import Path

import pandas as pd

from pipeline import logs, paths
from pipeline.build_db import ESEF_MANIFEST, SEC_UNIVERSE, YAHOO, companies_frames
from pipeline.esef_dims import own_statements
from pipeline.safe_write import write_csv, write_parquet
from pipeline.financials.dart_source import DART_MAP, dart_company
from pipeline.financials.edinet_source import EDINET_MAP, edinet_company
from pipeline.sec_forms import ANNUAL_FORMS

# the parts of the build, by topic; re-exported so `from pipeline.build_financials import X` works for all of them
from pipeline.financials.common import (BALANCE, BLOCK, DEFS, DISCONTINUED, EQUITY_VARIANTS,
                                        FIT_LOOSE, FIT_TIGHT, IFRS_NAMES, MAP, NCI_INCOME, PART_SUMS,
                                        PART_SUM_CONCEPTS, RECONCILE_CONCEPTS, RESTATED, REVENUE_PARTS,
                                        SEC_FACTS, TEMP_EQUITY, _add_note, _num, _refresh_value, _sign,
                                        clean_unit, currency_of, eps_fits, log, unit_kind)
from pipeline.financials.tags import (_choose, _part_as_printed, _precision, eps_unit_slips, part_sum, pick,
                                      relabel_foreign_unit, reporting_currency, resolve_in_filing,
                                      revenue_not_a_fragment, statements_years_only)
from pipeline.financials.balance import (_balance_row, assets_equal_to_equity, net_income_after_minorities,
                                         reconcile_balance)
from pipeline.financials.metrics import company_metrics
from pipeline.financials.fixes import (PRINTED_EPS, VALUE_FIXES, _FIXES, _PRINTED, _filing_has,
                                       apply_printed_eps, apply_value_fixes, load_printed_eps)
from pipeline.financials.yahoo import (MISSING_SPLITS, SHARES_DIR, _MISSING_SPLITS, shares_in_year,
                                       split_factors, yahoo_eps, yahoo_revenue, yahoo_shares, yahoo_splits,
                                       yahoo_total_assets)
from pipeline.financials.eps import (EPS_FACTORS, EPS_SHARE_FACTORS, SHARE_FACTORS, _fits, _scale_row,
                                     _shown_report, correct_eps_vs_shares, correct_eps_vs_yahoo,
                                     correct_share_scale, derived_net_income_by_eps, diluted_eps_plausible,
                                     diluted_eps_slips, keep_per_share_basis_whole, per_share_slips,
                                     share_counts, validate_derived_eps)
from pipeline.financials.corrections import (BALANCE_SHEET, NCI_CONCEPTS, PARENT_EQUITY_CONCEPTS, POWERS,
                                             TOTAL_EQUITY_CONCEPTS, _balances, _ni_sign_wrong, _original,
                                             _slip, choose_value, correct_net_income_sign,
                                             correct_parent_equity, correct_report_scale,
                                             equity_sign_from_assets, ignore_misdated_comparatives,
                                             keep_balance_sheet_whole, owners_equity_from_total,
                                             owners_equity_without_minorities, scale_factor,
                                             validate_derived_revenue)
from pipeline.financials.tagmap import (MAP_OVERRIDES, SECTOR_REVENUE, _OVERRIDES, _SECTOR_REVENUE,
                                        company_map, is_bank, sector_group, sector_map,
                                        validate_sector_revenue)
from pipeline.financials.sources import (ZERO_LENGTH, _ZERO_LENGTH, align_report_dates, esef_company,
                                         esef_taxonomy, ifrs_named_extensions, sec_company, sec_year_ends,
                                         shift_dates)


__all__ = [
    'ANNUAL_FORMS', 'BALANCE', 'BALANCE_SHEET', 'BLOCK', 'DEFS', 'DISCONTINUED', 'EPS_FACTORS',
    'EPS_SHARE_FACTORS', 'EQUITY_VARIANTS', 'FIT_LOOSE', 'FIT_TIGHT', 'IFRS_NAMES', 'MAP', 'MAP_OVERRIDES',
    'MISSING_SPLITS', 'NCI_CONCEPTS', 'NCI_INCOME', 'PARENT_EQUITY_CONCEPTS', 'PART_SUMS',
    'PART_SUM_CONCEPTS', 'POWERS', 'PRINTED_EPS', 'RECONCILE_CONCEPTS', 'RESTATED', 'REVENUE_PARTS',
    'SECTOR_REVENUE', 'SEC_FACTS', 'SHARES_DIR', 'SHARE_FACTORS', 'TEMP_EQUITY', 'TOTAL_EQUITY_CONCEPTS',
    'VALUE_FIXES', 'ZERO_LENGTH', '_FIXES', '_MISSING_SPLITS', '_OVERRIDES', '_PRINTED', '_SECTOR_REVENUE',
    '_ZERO_LENGTH', '_add_note', '_balance_row', '_balances', '_choose', '_filing_has', '_fits',
    '_ni_sign_wrong', '_num', '_original', '_part_as_printed', '_precision', '_refresh_value', '_scale_row',
    '_shown_report', '_sign', '_slip', 'align_report_dates', 'apply_printed_eps', 'apply_value_fixes',
    'assets_equal_to_equity', 'choose_value', 'clean_unit', 'company_map', 'company_metrics',
    'correct_eps_vs_shares', 'correct_eps_vs_yahoo', 'correct_net_income_sign', 'correct_parent_equity',
    'correct_report_scale', 'correct_share_scale', 'currency_of', 'derived_net_income_by_eps',
    'diluted_eps_plausible', 'diluted_eps_slips', 'eps_fits', 'eps_unit_slips', 'equity_sign_from_assets',
    'esef_company', 'esef_taxonomy', 'ifrs_named_extensions', 'ignore_misdated_comparatives', 'is_bank',
    'keep_balance_sheet_whole', 'keep_per_share_basis_whole', 'load_printed_eps', 'log',
    'net_income_after_minorities', 'owners_equity_without_minorities', 'part_sum', 'per_share_slips', 'pick',
    'reconcile_balance', 'relabel_foreign_unit', 'reporting_currency', 'resolve_in_filing',
    'revenue_not_a_fragment', 'scale_factor', 'sec_company', 'sec_year_ends', 'sector_group', 'sector_map',
    'share_counts', 'shares_in_year', 'shift_dates', 'split_factors', 'statements_years_only', 'unit_kind',
    'validate_derived_eps', 'validate_derived_revenue', 'validate_sector_revenue', 'yahoo_eps',
    'yahoo_revenue', 'yahoo_shares', 'yahoo_splits', 'yahoo_total_assets', 'OUT', 'DROPPED',
    'merge_companies', 'correct_company', 'main', 'ESEF_MANIFEST', 'SEC_UNIVERSE', 'YAHOO', 'companies_frames', 'own_statements',
]


OUT = paths.FINANCIALS
DROPPED = paths.DERIVED_REVENUE_DROPPED


def merge_companies(full: pd.DataFrame, part: pd.DataFrame, ids: set) -> pd.DataFrame:
    """The full financials with the listed companies' rows replaced by a fresh partial build (a
    reviewed fix checked in minutes, not a full rebuild). Every other row is kept as it was; a
    listed company the partial build no longer produces (D45) simply leaves."""
    keep = full[~full.company_id.isin(ids)]
    cols = list(dict.fromkeys(list(full.columns) + list(part.columns)))
    return pd.concat([keep.reindex(columns=cols), part.reindex(columns=cols)], ignore_index=True)


def correct_company(metrics: list[dict], cid: str, facts: pd.DataFrame, ticker: str, group: str | None) -> tuple[list[dict], list[dict]]:
    """Every correction of one company's figures, European or US, in the order they must run: each
    relies on the ones before (scale before shares, value fixes before choosing reported vs latest).
    Returns the figures and the derived revenue figures dropped as unconfirmed (D46)."""
    t = ticker
    # 1. dates and scale: every later step compares figures, so they must sit in the right year and scale
    metrics = ignore_misdated_comparatives(metrics)                   # comparatives put in the wrong year column
    metrics = correct_report_scale(metrics, yahoo_total_assets(t))    # a whole report tagged x1000 or x10 off
    metrics = correct_share_scale(metrics)                            # share counts or EPS off by a power of ten
    metrics = apply_printed_eps(metrics)                              # EPS as printed in the report (D36)
    metrics = correct_eps_vs_yahoo(metrics, yahoo_eps(t))             # EPS without a share count, against Yahoo
    metrics = correct_net_income_sign(metrics)                        # a net income tagged with the wrong sign
    ys, ysp = yahoo_shares(t), yahoo_splits(t)
    metrics = correct_eps_vs_shares(metrics, ys)                      # EPS against the shares of that year
    # 2. one figure per year: reviewed fixes, then reported vs latest (D23), then the statements kept whole
    metrics = apply_value_fixes(metrics, cid, facts)                  # reviewed one-off fixes (D33)
    metrics = correct_parent_equity(metrics, facts)                   # owners' equity = total equity - minorities
    metrics = owners_equity_from_total(metrics, facts)                # never total equity when there are minorities (D91)
    metrics = choose_value(metrics)                                   # the latest figure published for the year
    metrics = keep_balance_sheet_whole(metrics)                       # one year's balance sheet from one report
    metrics = equity_sign_from_assets(metrics)                        # equity sign that fits total assets
    metrics = per_share_slips(metrics)                                # 0 share counts, EPS without its minus sign
    metrics = derived_net_income_by_eps(metrics)                      # derived net income, settled by EPS
    metrics = keep_per_share_basis_whole(metrics)                     # EPS and shares on the same split basis
    metrics = owners_equity_without_minorities(metrics)               # owners' equity when there are no minorities
    # 3. derived and diluted figures are kept only when proved
    metrics = diluted_eps_slips(metrics, ys, ysp, yahoo_eps(t))       # diluted EPS slips on its own
    metrics = validate_derived_eps(metrics, ys, ysp, yahoo_eps(t))    # derived EPS needs proof (D46)
    lost = []
    metrics = validate_derived_revenue(metrics, yahoo_revenue(t), lost)          # summed revenue must be the total
    metrics = validate_sector_revenue(metrics, yahoo_revenue(t), group, lost)    # rent as top line only for landlords
    return metrics, lost


def main(argv: list[str] | None = None) -> int:
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", help="comma-separated company_ids: build just these (a check after a reviewed fix)")
    ap.add_argument("--out", help="output parquet (default data/processed/financials.parquet); with --only, --out or --merge")
    ap.add_argument("--merge", action="store_true",
                    help="with --only: replace just these companies' rows in data/processed/financials.parquet")
    ap.add_argument("--changed", action="store_true",
                    help="rebuild only companies whose inputs changed since the last build (D51); everything if the shared rules changed")
    args = ap.parse_args(argv)
    only = set(args.only.split(",")) if args.only else None
    if args.merge and not only:
        ap.error("--merge needs --only")
    if args.changed and (only or args.out):
        ap.error("--changed decides the companies itself and writes the full output")
    if only and not args.out and not args.merge:
        ap.error("--only needs --out or --merge: a partial build must never replace the full one")
    out_path = Path(args.out) if args.out else OUT
    logs.setup()
    mmap, defs = pd.read_csv(MAP), pd.read_csv(DEFS)
    companies, ids = companies_frames()
    removed: set = set()
    if args.changed:
        from pipeline import build_cache
        plan = build_cache.plan(companies, ids, pd.read_parquet(OUT) if OUT.exists() else None)
        if plan["full"]:
            log.info("full rebuild: %s", plan["reason"])
        else:
            only, removed = plan["changed"], plan["removed"]
            log.info("companies to rebuild: %d (inputs changed or new); left the universe: %d", len(only), len(removed))
            if not only and not removed:
                log.info("nothing changed: financials are up to date")
                return 0
            args.merge = True
    rows, dropped = [], []
    m = pd.read_csv(ESEF_MANIFEST, dtype=str)
    # a reviewed report that is not the group's statements (parent-only, another entity's): its own
    # figures are not used, but its year stays, filled from the next report's comparatives (D49)
    po = m[(m.status == "ok") & (m.annual_check == "PARENT_ONLY")]
    po_ends = {lei: {pd.Timestamp(e).date() for e in g.period_end} for lei, g in po.groupby("lei")}
    m = m[(m.status == "ok") & (m.annual_check == "annual")]
    dup = m[m.duplicated(["lei", "period_end"], keep=False)]
    assert dup.empty, f"two annual reports for one year (run review_esef_reports): {dup[['yf_ticker', 'period_end']].values[:5].tolist()}"
    lei2cid = dict(zip(ids[ids.id_type == "LEI"].id_value, ids[ids.id_type == "LEI"].company_id))
    m["company_id"] = m.lei.map(lei2cid)
    tick = companies.set_index("company_id").yf_ticker
    groups = {c: sector_group(s, i) for c, s, i in zip(companies.company_id, companies.sector, companies.industry)}
    for cid, g in m.dropna(subset=["company_id"]).groupby("company_id"):
        if only and cid not in only:
            continue
        facts, ends = esef_company(g)
        ends = sorted(set(ends) | po_ends.get(g.lei.iloc[0], set()))
        t = tick.get(cid, g.yf_ticker.iloc[0])     # the universe's ticker: the manifest keeps the one from fetch time
        bank = is_bank(facts, t)
        cmap = sector_map(company_map(mmap, cid), groups.get(cid))
        metrics, lost = correct_company(company_metrics(facts, ends, cmap, defs, bank), cid, facts, t, groups.get(cid))
        dropped += [{"company_id": cid, "yf_ticker": t, **x} for x in lost]
        rows += [{"company_id": cid, "source": "esef", "is_bank": bank, **r} for r in metrics]
    log.info("ESEF done: %d rows", len(rows))
    cik_ids = ids[ids.id_type == "CIK"]
    for cid, g in cik_ids.groupby("company_id"):
        if only and cid not in only:
            continue
        cmap = sector_map(company_map(mmap, cid), groups.get(cid))
        facts, ends = sec_company(list(g.id_value), set(cmap.concept) | set(NCI_INCOME.concept))
        if facts.empty:
            continue
        t = tick[cid]
        bank = is_bank(facts, t)
        metrics, lost = correct_company(company_metrics(facts, ends, cmap, defs, bank), cid, facts, t, groups.get(cid))
        dropped += [{"company_id": cid, "yf_ticker": t, **x} for x in lost]
        rows += [{"company_id": cid, "source": "sec", "is_bank": bank, **r} for r in metrics]
    dart_ids = ids[ids.id_type == "DART"]
    if len(dart_ids) and paths.DART_MANIFEST.exists():      # D90: Korea, OpenDART in the ESEF layout
        dm = pd.read_csv(paths.DART_MANIFEST, dtype=str)
        kmap = pd.concat([mmap, pd.read_csv(DART_MAP)], ignore_index=True)
        for cid, g in dart_ids.groupby("company_id"):
            if only and cid not in only:
                continue
            facts, ends = dart_company(dm[dm.corp_code.isin(g.id_value)])
            if facts.empty:
                continue
            t = tick[cid]
            bank = is_bank(facts, t)
            cmap = sector_map(company_map(kmap, cid), groups.get(cid))
            metrics, lost = correct_company(company_metrics(facts, ends, cmap, defs, bank), cid, facts, t, groups.get(cid))
            dropped += [{"company_id": cid, "yf_ticker": t, **x} for x in lost]
            rows += [{"company_id": cid, "source": "dart", "is_bank": bank, **r} for r in metrics]
        log.info("DART done: %d companies", dart_ids.company_id.nunique())
    jp_ids = ids[ids.id_type == "EDINET"]
    if len(jp_ids) and paths.EDINET_MANIFEST.exists():   # D93: Japan, EDINET in the ESEF layout
        em = pd.read_csv(paths.EDINET_MANIFEST, dtype=str)
        jmap = pd.concat([mmap, pd.read_csv(EDINET_MAP)], ignore_index=True)
        for cid, g in jp_ids.groupby("company_id"):
            if only and cid not in only:
                continue
            facts, ends = edinet_company(em[em.edinet_code.isin(g.id_value)])
            if facts.empty:
                continue
            t = tick[cid]
            bank = is_bank(facts, t)
            cmap = sector_map(company_map(jmap, cid), groups.get(cid))
            metrics, lost = correct_company(company_metrics(facts, ends, cmap, defs, bank), cid, facts, t, groups.get(cid))
            dropped += [{"company_id": cid, "yf_ticker": t, **x} for x in lost]
            rows += [{"company_id": cid, "source": "edinet", "is_bank": bank, **r} for r in metrics]
        log.info("EDINET done: %d companies", jp_ids.company_id.nunique())
    out = pd.DataFrame(rows)
    dropped = pd.DataFrame(dropped, columns=["company_id", "yf_ticker", "fiscal_year_end", "concept", "value", "yahoo"])
    if args.merge:
        full = pd.read_parquet(OUT)
        out = merge_companies(full, out, only | removed)
        log.info("merged %d companies into %s (%d other companies untouched)", len(only), OUT, full[~full.company_id.isin(only | removed)].company_id.nunique())
        out_path = OUT
        if DROPPED.exists():               # the dropped list follows the same merge
            old = pd.read_csv(DROPPED, dtype={"fiscal_year_end": str})
            dropped = pd.concat([old[~old.company_id.isin(only | removed)], dropped], ignore_index=True)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    write_parquet(out, out_path, index=False)           # write then swap: a failed write never leaves half a file
    if out_path == OUT:
        write_csv(dropped, DROPPED, index=False)
        from pipeline import build_cache       # D51: what this output was built from
        n = build_cache.save(companies, ids, out, only, removed)
        log.info("fingerprints stored: %d companies", n)
    log.info("derived revenue dropped (not confirmed): %d -> %s", len(dropped), DROPPED)
    log.info("done: %d rows, %d companies; by metric: %s", len(out), out.company_id.nunique(), out.metric.value_counts().to_dict())
    return 0


if __name__ == "__main__":
    sys.exit(main())
