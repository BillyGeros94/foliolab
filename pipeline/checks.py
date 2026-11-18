"""Data-quality checks. Each check returns a list of issues (dicts) with a severity:
  error    the data is wrong or unusable as is (blocks use until fixed or approved)
  warning  suspicious; must be explained (restatement, filler prices...)
  info     a fact worth knowing (coverage, currency differs from home country...)

Run from the repo root:  python -m pipeline.checks [--report]
  --report (the update): write the findings and exit 0. They describe the raw sources (about 4,700
  errors always: download failures, price glitches, conflicting facts) and the build handles them;
  without it the step exits 1 when any error is found (first live update, 2026-11-18: this stopped it).
Writes data/checks/issues.csv and prints a summary per source and check.
"""

import argparse
import logging
import sys
import zipfile
from pathlib import Path

import pandas as pd

from pipeline import logs, paths
from pipeline.companies import load_companies, ticker_from_stem
from pipeline.hints import DateLike
from pipeline.safe_write import write_csv
from pipeline.sec_forms import ANNUAL_FORMS

ESEF_MANIFEST = paths.ESEF_MANIFEST
SEC_FACTS_DIR = paths.SEC_FACTS
SEC_UNIVERSE = paths.SEC_UNIVERSE
PRICES_DIR = paths.RAW_PRICES
FX_ZIP = paths.FX_ZIP
OUT = paths.ISSUES
CLOSURES = paths.MARKET_CLOSURES

BALANCE_TOLERANCE = 0.001        # assets vs equity + liabilities: 0.1%
RESTATEMENT_TOLERANCE = 0.005    # same figure in two reports: 0.5%
PRICE_JUMP = 0.5                 # one-day move above 50% without a split
STALE_DAYS = 10                  # identical close for 10+ trading days in a row
PRICE_HISTORY_START = pd.Timestamp("2000-01-03")   # D21: earlier Yahoo data is unreliable (splits, filler)

log = logging.getLogger("checks")


def issue(source: str, check: str, severity: str, company: str, detail: str, **extra) -> dict:
    return {"source": source, "check": check, "severity": severity, "company": company, "detail": detail, **extra}


# ---------------------------------------------------------------- European reports

def headline(facts: pd.DataFrame, concept: str, end: DateLike, period_type: str = "instant") -> list[float]:
    """Distinct non-dimensional values of a concept at a period end."""
    f = facts[(facts.concept == concept) & (facts.end == end) & (facts.period_type == period_type) & ~facts.dimensional]
    if period_type == "duration":
        f = f[(pd.to_datetime(f.end) - pd.to_datetime(f.start)).dt.days.between(350, 380)]
    return sorted(set(f.value))


def check_esef_report(company: str, facts: pd.DataFrame, period_end: DateLike) -> list[dict]:
    out, src = [], "esef"
    if facts.empty:
        return [issue(src, "no_facts", "error", company, f"{period_end}: no numeric facts")]

    # 1. the report's own year end must carry balance-sheet facts (catches date-convention mistakes)
    assets = headline(facts, "ifrs-full:Assets", period_end)
    eql = headline(facts, "ifrs-full:EquityAndLiabilities", period_end)
    equity = headline(facts, "ifrs-full:Equity", period_end)
    liab = headline(facts, "ifrs-full:Liabilities", period_end)
    at_end = facts[(facts.period_type == "instant") & (facts.end == period_end) & ~facts.dimensional]
    if at_end.empty:
        out.append(issue(src, "no_balance_sheet_at_year_end", "error", company,
                         f"{period_end}: no balance-sheet facts dated at the year end (date convention?)"))
    if not assets:
        # UK layout: no total-assets line. Derive it and check it balances.
        cur = headline(facts, "ifrs-full:CurrentAssets", period_end)
        noncur = headline(facts, "ifrs-full:NoncurrentAssets", period_end)
        if len(cur) == 1 and len(noncur) == 1 and len(equity) == 1 and len(liab) == 1:
            derived = cur[0] + noncur[0]
            if abs(derived - equity[0] - liab[0]) > BALANCE_TOLERANCE * abs(derived):
                out.append(issue(src, "derived_assets_unbalanced", "error", company,
                                 f"{period_end}: Current+Noncurrent assets {derived:,.0f} vs Equity+Liabilities {equity[0] + liab[0]:,.0f}"))

    # 2. one value per headline figure (conflicting duplicates = broken report)
    for name, vals in [("Assets", assets), ("Equity", equity), ("Liabilities", liab), ("EquityAndLiabilities", eql)]:
        if len(vals) > 1:
            out.append(issue(src, "conflicting_values", "error", company, f"{period_end}: {name} has {len(vals)} values {vals}"))

    # 3. the balance sheet balances
    a = assets[0] if len(assets) == 1 else None
    if a is not None and len(eql) == 1 and abs(a - eql[0]) > BALANCE_TOLERANCE * abs(a):
        out.append(issue(src, "assets_ne_equity_and_liabilities", "error", company,
                         f"{period_end}: Assets {a:,.0f} vs EquityAndLiabilities {eql[0]:,.0f}"))
    if a is not None and len(equity) == 1 and len(liab) == 1 and abs(a - equity[0] - liab[0]) > BALANCE_TOLERANCE * abs(a):
        out.append(issue(src, "assets_ne_equity_plus_liabilities", "error", company,
                         f"{period_end}: Assets {a:,.0f} vs Equity+Liabilities {equity[0] + liab[0]:,.0f}"))

    # 4. key figures present
    profit = headline(facts, "ifrs-full:ProfitLoss", period_end, "duration")
    if not profit:
        out.append(issue(src, "missing_profit", "warning", company, f"{period_end}: no full-year ProfitLoss"))
    if not equity:
        out.append(issue(src, "missing_equity_tag", "warning", company,
                         f"{period_end}: no ifrs-full:Equity (mapping must use another tag)"))
    if not assets:
        out.append(issue(src, "missing_assets_tag", "warning", company,
                         f"{period_end}: no ifrs-full:Assets (mapping must derive it)"))

    # 5. one reporting currency for the main statements
    money = facts[facts.unit.str.startswith("iso4217:") & ~facts.dimensional & (facts.end == period_end)]
    currencies = money.unit.value_counts()
    if len(currencies) > 1 and currencies.iloc[1] > 0.05 * currencies.iloc[0]:
        out.append(issue(src, "mixed_currencies", "warning", company, f"{period_end}: {currencies.to_dict()}"))
    return out


def check_restatements(company: str, reports: dict) -> list[dict]:
    """The same figure for the same year in two consecutive reports (the later report
    repeats last year as a comparative). Differences are restatements: legitimate, but
    they must be known, and the later value is the one to use."""
    out = []
    ends = sorted(reports)
    for prev, cur in zip(ends, ends[1:]):
        for concept, ptype in [("ifrs-full:Assets", "instant"), ("ifrs-full:Equity", "instant"), ("ifrs-full:ProfitLoss", "duration")]:
            a = headline(reports[prev], concept, prev, ptype)
            b = headline(reports[cur], concept, prev, ptype)
            if len(a) == 1 and len(b) == 1 and abs(a[0] - b[0]) > RESTATEMENT_TOLERANCE * abs(a[0]):
                out.append(issue("esef", "restated", "warning", company,
                                 f"{concept.split(':')[1]} {prev}: {a[0]:,.0f} in its own report, {b[0]:,.0f} in the next ({(b[0] / a[0] - 1):+.1%})"))
    return out


def load_processed(path: Path) -> pd.DataFrame:
    f = pd.read_parquet(path)
    f["dimensional"] = f.dimensions.fillna("") != ""
    return f


def run_esef() -> list[dict]:
    if not ESEF_MANIFEST.exists():
        return []
    m = pd.read_csv(ESEF_MANIFEST, dtype=str)
    out = [issue("esef", "download_failed", "error", r.yf_ticker, f"{r.period_end}: {r.error}") for r in m[m.status != "ok"].itertuples()]
    out += [issue("esef", "not_annual", "warning", r.yf_ticker, f"{r.period_end}: no 12-month profit or revenue ending on this date; report not used")
            for r in m[(m.status == "ok") & (m.annual_check != "annual")].itertuples()]
    m = m[(m.status == "ok") & (m.annual_check == "annual")]
    for company, g in m.groupby("yf_ticker"):
        reports = {}
        for r in g.itertuples():
            end = pd.Timestamp(r.period_end).date()
            facts = load_processed(Path(r.file))
            reports[end] = facts
            out += check_esef_report(company, facts, end)
        out += check_restatements(company, reports)
        years = sorted({e.year for e in reports})
        gaps = sorted(set(range(years[0], years[-1] + 1)) - set(years))
        if gaps:
            out.append(issue("esef", "missing_years", "warning", company, f"annual reports {years[0]}-{years[-1]} missing for {gaps}"))
    return out


# ---------------------------------------------------------------- SEC


def check_sec_company(company: str, f: pd.DataFrame, today: DateLike | None = None) -> list[dict]:
    out, src = [], "sec"
    a = f[f.form.isin(ANNUAL_FORMS)]
    if a.empty:
        return [issue(src, "no_annual_reports", "error", company, "no 10-K / 20-F / 40-F facts")]
    inst = a[a.start.isna()]
    k = inst[inst.concept.isin(["Assets", "Liabilities", "StockholdersEquity", "LiabilitiesAndStockholdersEquity"])]
    # 1. conflicting values inside ONE filing (same concept, date, unit)
    conflicts = k.groupby(["accn", "concept", "end", "unit"]).value.nunique()
    if (conflicts > 1).any():
        out.append(issue(src, "conflicting_values", "error", company,
                         f"{int((conflicts > 1).sum())} concept/date pairs with several values in one filing"))
    # 2. balance: Assets = LiabilitiesAndStockholdersEquity in the same filing and date
    bal = k[k.concept.isin(["Assets", "LiabilitiesAndStockholdersEquity"])].pivot_table(
        index=["accn", "end"], columns="concept", values="value", aggfunc="first")
    if {"Assets", "LiabilitiesAndStockholdersEquity"} <= set(bal.columns):
        b = bal.dropna()
        bad = b[(b.Assets - b.LiabilitiesAndStockholdersEquity).abs() > BALANCE_TOLERANCE * b.Assets.abs()]
        if len(bad):
            out.append(issue(src, "assets_ne_liabilities_and_equity", "error", company,
                             f"{len(bad)} balance sheets do not balance, e.g. {bad.index[0]}"))
    # 3. restatements (latest filing vs first filing for the same date)
    for concept, dur in [("Assets", False), ("NetIncomeLoss", True)]:
        x = a[(a.concept == concept) & (a.start.notna() == dur)].sort_values("filed")
        if dur:
            x = x[(pd.to_datetime(x.end) - pd.to_datetime(x.start)).dt.days.between(350, 380)]
        g = x.groupby("end").value.agg(["first", "last"])
        g = g[g["first"] != 0]
        changed = g[(g["last"] / g["first"] - 1).abs() > RESTATEMENT_TOLERANCE]
        if len(changed):
            e = changed.index[-1]
            out.append(issue(src, "restated", "warning", company,
                             f"{concept}: {len(changed)} year(s) restated, latest {e}: {changed.loc[e, 'first']:,.0f} -> {changed.loc[e, 'last']:,.0f}"))
    # 4. coverage: years without an annual report; stopped filing
    filed_years = sorted(set(pd.to_datetime(a.filed).dt.year))
    gaps = sorted(set(range(filed_years[0], filed_years[-1] + 1)) - set(filed_years))
    if gaps:
        out.append(issue(src, "missing_years", "warning", company, f"no annual report filed in {gaps}"))
    last = pd.to_datetime(a.filed).max()
    today = pd.Timestamp(today) if today is not None else pd.Timestamp.today().normalize()
    if (today - last).days > 400:
        out.append(issue(src, "stopped_filing", "warning", company, f"last annual report filed {last.date()}"))
    return out


def run_sec() -> list[dict]:
    if not SEC_UNIVERSE.exists():
        return []
    u = pd.read_csv(SEC_UNIVERSE, dtype=str)
    out = []
    for ticker, g in u[u.excluded.isna()].groupby("yf_ticker"):
        parts = []
        for c in g.cik:
            p = SEC_FACTS_DIR / f"{c}.parquet"
            if not p.exists():
                out.append(issue("sec", "missing_facts_file", "error", ticker, f"CIK {c}"))
                continue
            parts.append(pd.read_parquet(p, columns=["concept", "unit", "start", "end", "value", "accn", "form", "filed"]))
        if parts:
            out += check_sec_company(ticker, pd.concat(parts, ignore_index=True))
    return out


# ---------------------------------------------------------------- prices

def check_price_series(ticker: str, df: pd.DataFrame, expected_currency: str | None = None) -> list[dict]:
    out, src = [], "prices"
    if df.empty:
        return [issue(src, "empty", "error", ticker, "no rows")]
    if df.index.min() < PRICE_HISTORY_START:
        start = max(PRICE_HISTORY_START, first_regular_trading(df))
        out.append(issue(src, "history_before_use_start", "info", ticker,
                         f"rows from {df.index.min().date()}; used from {start.date()} (D21)"))
        df = df[df.index >= start]
    close = df["Close"]
    if (close <= 0).any():
        out.append(issue(src, "non_positive_price", "error", ticker, f"{int((close <= 0).sum())} rows with close <= 0"))
    if df.index.duplicated().any():
        out.append(issue(src, "duplicate_dates", "error", ticker, f"{int(df.index.duplicated().sum())} duplicate dates"))
    if not df.index.is_monotonic_increasing:
        out.append(issue(src, "unsorted", "error", ticker, "dates not in order"))

    # glitches: a one-day spike that reverses the next day (15.8 -> 3.2 -> 15.8). Data errors.
    glitch = spike_glitches(close)
    if glitch.any():
        sample = ", ".join(str(d.date()) for d in close.index[glitch][:5])
        out.append(issue(src, "spike_glitch", "error", ticker, f"{int(glitch.sum())} days far from the surrounding prices (exclude these rows): {sample}"))
    zmove = zero_volume_moves(df) & (df.index >= first_regular_trading(df))   # before that, volume simply wasn't recorded
    if zmove.any():
        sample = ", ".join(str(d.date()) for d in close.index[zmove][:5])
        out.append(issue(src, "zero_volume_price_move", "error", ticker, f"{int(zmove.sum())} days with no trading but a moved price (exclude these rows): {sample}"))
    glitch = glitch | zmove

    # lasting jumps not explained by a split on that day: real events or unrecorded corporate actions
    ret = close.pct_change()
    splits = df.get("Stock Splits", pd.Series(0, index=df.index)).fillna(0)
    near_glitch = glitch | glitch.shift(1, fill_value=False)
    regular = df.index >= first_regular_trading(df)
    jumps = ret[(ret.abs() > PRICE_JUMP) & (splits == 0) & ~near_glitch & regular]
    if len(jumps):
        sample = ", ".join(f"{d.date()} {r:+.0%}" for d, r in jumps.head(5).items())
        out.append(issue(src, "unexplained_jump", "warning", ticker, f"{len(jumps)} lasting one-day moves >50% without a split: {sample}"))

    # stale runs (same close for many days) after regular trading starts, outside known closures
    closed = closure_mask(ticker, df.index)
    if closed.any():
        out.append(issue(src, "market_closure", "info", ticker, f"{int(closed.sum())} days inside a known market closure (flat prices are expected)"))
    same = (close.diff() == 0) & regular & ~closed
    run_id = (~same).cumsum()
    run_lengths = same.groupby(run_id).sum()
    long_runs = run_lengths[run_lengths >= STALE_DAYS]
    for rid, length in long_runs.items():
        days = df.index[(run_id == rid) & same]
        traded = int((df.loc[days, "Volume"] > 0).sum())
        if traded <= 0.1 * len(days):   # frozen price and (almost) no trading recorded: missing data, not a quiet market
            out.append(issue(src, "missing_data_run", "error", ticker,
                             f"{days.min().date()} to {days.max().date()}: {int(length)} days frozen with zero volume (exclude these rows)"))
        else:
            out.append(issue(src, "stale_run", "warning", ticker,
                             f"{days.min().date()} to {days.max().date()}: {int(length)} identical closes while trading"))

    start = first_regular_trading(df)
    if start > df.index.min():
        out.append(issue(src, "filler_history", "info", ticker,
                         f"rows from {df.index.min().date()} but regular trading only from {start.date()}: use from {start.date()}"))
    if expected_currency == "GBp" and close.iloc[-1] < 20:
        out.append(issue(src, "pence_suspect", "warning", ticker, f"London close {close.iloc[-1]} looks like pounds, not pence"))
    return out


def spike_glitches(close: pd.Series, threshold: float = PRICE_JUMP, window: int = 11, reach: int = 5) -> pd.Series:
    """True on days whose price is more than `threshold` away from the median of the
    surrounding `window` days AND has normal prices (within 15% of that median) both
    before and after it within `reach` days. Catches one-day and short multi-day spikes
    (Novo Nordisk doubling on 24 and 31 December). A real lasting jump moves the median
    with it; a jump at the start or end of the series (e.g. yesterday's real crash) has no
    normal prices on one side, so it is never called a glitch."""
    med = close.rolling(window, center=True, min_periods=3).median()
    far = (close / med - 1).abs() > threshold
    normal = (close / med - 1).abs() < 0.15
    before = pd.concat([normal.shift(k) for k in range(1, reach + 1)], axis=1).fillna(False).any(axis=1)
    after = pd.concat([normal.shift(-k) for k in range(1, reach + 1)], axis=1).fillna(False).any(axis=1)
    return (far & before & after).fillna(False)


def zero_volume_moves(df: pd.DataFrame) -> pd.Series:
    """True on days with no trading whose price differs from the previous close by more
    than 1%. Without trades the price cannot move: these rows are filler errors."""
    moved = (df["Close"] / df["Close"].shift(1) - 1).abs() > 0.01
    return ((df["Volume"] == 0) & moved).fillna(False)


def closure_mask(ticker: str, index: pd.DatetimeIndex) -> "pd.Series":
    mask = pd.Series(False, index=index)
    if CLOSURES.exists():
        for c in pd.read_csv(CLOSURES).itertuples():
            if ticker.endswith(c.exchange_suffix):
                mask |= (index >= pd.Timestamp(c.start)) & (index <= pd.Timestamp(c.end))
    return mask


def first_regular_trading(df: pd.DataFrame, window: int = 60, share: float = 0.9) -> pd.Timestamp:
    """First date from which at least 90% of the next 60 trading days had volume."""
    has_vol = (df["Volume"] > 0).astype(float)
    ok = (has_vol[::-1].rolling(window, min_periods=window).mean()[::-1] >= share) & (has_vol == 1)
    return ok.idxmax() if ok.any() else df.index.max()


def run_prices() -> list[dict]:
    out = []
    companies = load_companies().set_index("yf_ticker")
    for path in sorted(PRICES_DIR.glob("*.parquet")):
        if path.stem.endswith("_shares"):
            continue
        ticker = ticker_from_stem(path.stem)
        cur = companies.trading_currency.get(ticker)
        out += check_price_series(ticker, pd.read_parquet(path), cur)
    return out


# ---------------------------------------------------------------- FX

def check_fx(fx: pd.DataFrame,
             currencies: tuple[str, ...] = ("USD", "GBP", "CHF", "DKK", "SEK", "NOK", "PLN", "JPY", "KRW")) -> list[dict]:
    out, src = [], "fx"
    fx = fx.sort_values("Date")
    if fx.Date.duplicated().any():
        out.append(issue(src, "duplicate_dates", "error", "ECB", f"{int(fx.Date.duplicated().sum())} duplicate days"))
    gaps = pd.to_datetime(fx.Date).diff().dt.days
    if (gaps > 5).any():
        out.append(issue(src, "gap", "warning", "ECB", f"gaps over 5 days: {int((gaps > 5).sum())}, longest {int(gaps.max())}"))
    for c in currencies:
        if c not in fx:
            out.append(issue(src, "missing_currency", "error", c, "not in the ECB file"))
            continue
        s = pd.to_numeric(fx[c], errors="coerce")
        first = fx.Date[s.notna()].min()
        missing = int(s[fx.Date >= first].isna().sum())
        if missing:
            out.append(issue(src, "missing_values", "warning", c, f"{missing} missing days since {first}"))
        if (s <= 0).any():
            out.append(issue(src, "non_positive_rate", "error", c, "rate <= 0"))
        moves = s.pct_change().abs()
        if (moves > 0.15).any():
            out.append(issue(src, "big_move", "warning", c, f"{int((moves > 0.15).sum())} daily moves >15%"))
    return out


def run_fx() -> list[dict]:
    if not FX_ZIP.exists():
        return []
    z = zipfile.ZipFile(FX_ZIP)
    fx = pd.read_csv(z.open(z.namelist()[0]))
    fx.columns = [c.strip() for c in fx.columns]
    return check_fx(fx)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Checks of the raw sources")
    ap.add_argument("--report", action="store_true", help="write the findings and exit 0 (the update)")
    args = ap.parse_args(argv)
    logs.setup()
    issues = run_esef() + run_sec() + run_prices() + run_fx()
    df = pd.DataFrame(issues, columns=["source", "check", "severity", "company", "detail"])
    OUT.parent.mkdir(parents=True, exist_ok=True)
    write_csv(df, OUT, index=False)
    if len(df):
        log.info("issues by source, check and severity:\n%s",
                 df.groupby(["source", "check", "severity"]).size().to_string())
    log.info("done: %d issues (%d errors) -> %s", len(df), int((df.severity == "error").sum()) if len(df) else 0, OUT)
    if args.report:
        return 0
    return 1 if len(df) and (df.severity == "error").any() else 0


if __name__ == "__main__":
    sys.exit(main())
