"""D19: verify every company-ticker link with numbers, not names.

For each company, total assets from its filings (ESEF or SEC) are compared with Yahoo's
total assets for the linked ticker, year by year (period ends matched within +-7 days, for
52/53-week years). If the filing currency differs from Yahoo's financial currency, the
filing value is converted with the ECB rate at the period end and the mismatch is recorded.

Status per company:
  verified      median absolute difference <= 2%
  close         2% - 10%  (review)
  mismatch      > 10%     (error: probably the wrong company behind the ticker)
  unverifiable  no common year, or one side missing (needs another check)

Writes data/checks/link_verification.csv (one row per company) and
data/checks/link_verification_years.csv (one row per company and year).

Run from the repo root:  python -m pipeline.verify_links
"""

import logging
import sys
import zipfile
from datetime import date

import pandas as pd

from pipeline import logs, paths
from pipeline.esef_dims import own_statements
from pipeline.safe_write import write_csv
from pipeline.sec_forms import ANNUAL_FORMS
from pipeline.yahoo_files import read_yahoo

ESEF_MANIFEST = paths.ESEF_MANIFEST
EU_UNIVERSE = paths.UNIVERSE
SEC_UNIVERSE = paths.SEC_UNIVERSE
SEC_FACTS = paths.SEC_FACTS
YAHOO = paths.YAHOO_INFO
FX_ZIP = paths.FX_ZIP
OUT = paths.LINK_VERIFICATION
OUT_YEARS = paths.LINK_VERIFICATION_YEARS
VERIFIED, CLOSE = 0.02, 0.10

log = logging.getLogger("verify_links")


# ---------------------------------------------------------------- filing side

def esef_assets(facts: pd.DataFrame, end: date) -> tuple[float | None, str | None, str | None]:
    """Total assets at a year end: Assets, else EquityAndLiabilities, else current + non-current
    (UK layout). Returns (value, currency, how)."""
    f = facts[(facts.period_type == "instant") & (facts.end == end) & (facts.dimensions == "")]
    f = f.assign(concept=f.concept.str.replace(r"^ifrs:", "ifrs-full:", regex=True))     # draft prefix (CEZ 2020)

    def one(concept):
        v = f[f.concept == concept]
        return (float(v.value.iloc[0]), v.unit.iloc[0].split(":")[-1]) if v.value.nunique() == 1 else (None, None)

    c, ccur = one("ifrs-full:CurrentAssets")
    n, _ = one("ifrs-full:NoncurrentAssets")
    e, _ = one("ifrs-full:Equity")
    for concept in ("ifrs-full:Assets", "ifrs-full:EquityAndLiabilities"):
        v, cur = one(concept)
        if v is not None:
            # 'Assets' holding net assets (Johnson Service Group 2025), as in build_financials
            if e is not None and v and abs(e / v - 1) <= 0.001 and c is not None and n is not None and c + n > v * 1.01:
                return c + n, cur, "CurrentAssets+NoncurrentAssets (Assets tag = equity)"
            return v, cur, concept.split(":")[1]
    if c is not None and n is not None:
        return c + n, ccur, "CurrentAssets+NoncurrentAssets"
    return None, None, None


def sec_assets(facts: pd.DataFrame) -> pd.DataFrame:
    """One total-assets value per period end from annual reports; the latest filing wins."""
    a = facts[facts.form.isin(ANNUAL_FORMS) & facts.start.isna()
              & facts.concept.isin(["Assets", "LiabilitiesAndStockholdersEquity", "EquityAndLiabilities"])]
    if a.empty:
        return pd.DataFrame(columns=["end", "value", "currency", "how"])
    a = a.assign(pri=a.concept.map({"Assets": 0, "EquityAndLiabilities": 1, "LiabilitiesAndStockholdersEquity": 2}))
    a = a.sort_values(["end", "pri", "filed"]).groupby("end").tail(1) if False else \
        a.sort_values(["pri", "filed"]).groupby("end").agg(value=("value", "last"), currency=("unit", "last"), how=("concept", "first")).reset_index()
    return a


# ---------------------------------------------------------------- comparison

def ecb_rates() -> pd.DataFrame:
    z = zipfile.ZipFile(FX_ZIP)
    fx = pd.read_csv(z.open(z.namelist()[0]))
    fx.columns = [c.strip() for c in fx.columns]
    fx["Date"] = pd.to_datetime(fx.Date)
    return fx.set_index("Date").sort_index().apply(pd.to_numeric, errors="coerce")


def convert(value: float, cur: str, to: str, when: date, fx: pd.DataFrame) -> float | None:
    """Convert via EUR with the ECB rate on or before `when` (units per EUR)."""
    if cur == to:
        return value
    before = fx.loc[:pd.Timestamp(when)].ffill()
    row = before.iloc[-1] if len(before) else fx.iloc[0]       # no earlier rate: use the first one
    rate = lambda c: 1.0 if c == "EUR" else row.get(c)
    a, b = rate(cur), rate(to)
    if a is None or b is None or pd.isna(a) or pd.isna(b):
        return None
    return value / a * b


def compare(filing: pd.DataFrame, yahoo_balance: dict, yahoo_cur: str | None, fx: pd.DataFrame) -> pd.DataFrame:
    """filing: columns end, value, currency. Returns one row per matched year."""
    rows = []
    for ydate, lines in yahoo_balance.items():
        y = lines.get("Total Assets")
        if y is None or y == 0:
            continue
        yd = date.fromisoformat(ydate)
        cand = filing[filing.end.map(lambda e: abs((e - yd).days) <= 7)]
        if cand.empty:
            continue
        r = cand.iloc[0]
        label_only = bool(yahoo_cur) and r.currency != yahoo_cur and abs(r.value / y - 1) <= 0.001
        # the same number to 0.1% in two currencies is Yahoo's currency label, not a coincidence
        # (WindowMaster 2024: EUR in the filing, the same figure labelled DKK by Yahoo)
        v = r.value if not yahoo_cur or r.currency == yahoo_cur or label_only else convert(r.value, r.currency, yahoo_cur, r.end, fx)
        if v is None:
            continue
        rows.append({"end": r.end, "filing": r.value, "filing_currency": r.currency, "yahoo": y,
                     "yahoo_currency": yahoo_cur, "diff": v / y - 1, "currency_label_only": label_only})
    return pd.DataFrame(rows, columns=["end", "filing", "filing_currency", "yahoo", "yahoo_currency", "diff", "currency_label_only"])


POWERS = (10.0, 100.0, 1e3, 1e6, 0.1, 0.01, 1e-3, 1e-6)


def scale_error_year(diff: float) -> bool:
    """The filing differs from Yahoo by an exact power of ten (within 3%): the company tagged
    that report with the wrong scale (D26). It says nothing about the link either way."""
    r = 1 + diff
    return any(abs(r / k - 1) < 0.03 for k in POWERS)


def status(years: pd.DataFrame) -> tuple[str, float | None]:
    """Median absolute difference over the years compared, leaving out scale-error years;
    if every year is a scale-error year the link cannot be judged."""
    if years.empty:
        return "unverifiable", None
    normal = years[~years["diff"].map(scale_error_year)]
    if normal.empty:
        return "unverifiable", None
    med = float(normal["diff"].abs().median())
    return ("verified" if med <= VERIFIED else "close" if med <= CLOSE else "mismatch"), med


def load_yahoo(ticker: str) -> dict | None:
    return read_yahoo(YAHOO, ticker)


def korea_assets(manifest: pd.DataFrame) -> pd.DataFrame:
    """One company's total assets per year end from its OpenDART reports (each report's own year)."""
    rows = []
    for r in manifest.itertuples():
        end = date.fromisoformat(r.period_end)
        f = pd.read_parquet(r.file, columns=["concept", "period_type", "end", "unit", "value", "dimensions"])
        f = f.assign(end=pd.to_datetime(f.end).dt.date, dimensions=f.dimensions.fillna(""))
        v, cur, how = esef_assets(f, end)
        if v is not None:
            rows.append({"end": end, "value": v, "currency": cur, "how": how})
    return pd.DataFrame(rows, columns=["end", "value", "currency", "how"])


def record_korea(record, manifest: pd.DataFrame, universe: pd.DataFrame) -> None:
    """The universe gives each corp_code its .KS ticker; companies without a report are recorded too."""
    by_corp = {c: g for c, g in manifest.groupby("corp_code")}
    for r in universe.itertuples():
        g = by_corp.get(r.corp_code, manifest.iloc[0:0])
        record("dart", r.yf_ticker, r.company_id, korea_assets(g))


JP_ASSETS = ("jppfs:Assets", "jpigp:Assets", "jpsum:TotalAssets")


def japan_assets(manifest: pd.DataFrame) -> pd.DataFrame:
    """One company's total assets per year end from its EDINET reports (each report's own year, consolidated)."""
    rows = []
    for r in manifest.itertuples():
        end = date.fromisoformat(r.period_end)
        f = pd.read_parquet(r.file, columns=["concept", "end", "unit", "value", "dimensions"])
        f = f[(pd.to_datetime(f.end).dt.date == end) & (f.dimensions.fillna("") == "")]
        for c in JP_ASSETS:
            v = f[f.concept == c].value
            if v.nunique() == 1:
                rows.append({"end": end, "value": float(v.iloc[0]), "currency": "JPY", "how": c})
                break
    return pd.DataFrame(rows, columns=["end", "value", "currency", "how"])


def main() -> int:
    logs.setup()
    fx = ecb_rates()
    out, years_out = [], []

    def record(source, ticker, key, filing):
        y = load_yahoo(ticker)
        if y is None:
            out.append({"source": source, "yf_ticker": ticker, "id": key, "status": "unverifiable", "reason": "no Yahoo data"})
            return
        cur = y["info"].get("financialCurrency")
        yrs = compare(filing, y.get("balance", {}), cur, fx)
        st, med = status(yrs)
        out.append({"source": source, "yf_ticker": ticker, "id": key, "status": st, "median_abs_diff": med,
                    "scale_error_years": int(yrs["diff"].map(scale_error_year).sum()) if len(yrs) else 0,
                    "years_compared": len(yrs), "filing_currency": filing.currency.mode().iloc[0] if len(filing) else None,
                    "yahoo_financial_currency": cur, "yahoo_name": y["info"].get("longName"),
                    "reason": None if len(yrs) else ("no assets in filings" if filing.empty else "no common year")})
        years_out.extend({"source": source, "yf_ticker": ticker, **r} for r in yrs.to_dict("records"))

    # Europe
    if ESEF_MANIFEST.exists():
        m = pd.read_csv(ESEF_MANIFEST, dtype=str)
        m = m[(m.status == "ok") & (m.annual_check == "annual")]
        if EU_UNIVERSE.exists():                 # the universe's ticker: the manifest keeps the one from fetch time
            u = pd.read_csv(EU_UNIVERSE, dtype=str).dropna(subset=["yf_ticker"]).drop_duplicates("lei").set_index("lei").yf_ticker
            m["yf_ticker"] = m.lei.map(u).fillna(m.yf_ticker)
        for ticker, g in m.groupby("yf_ticker"):
            rows = []
            for r in g.itertuples():
                end = date.fromisoformat(r.period_end)
                facts = own_statements(pd.read_parquet(r.file, columns=["concept", "period_type", "end", "unit", "value", "dimensions"]), r.lei)
                k = pd.to_numeric(getattr(r, "facts_shift_years", 0), errors="coerce")
                if k == k and k:                     # reviewed: every fact dated k years early (D31)
                    from pipeline.build_financials import shift_dates
                    facts = facts.assign(end=shift_dates(facts.end, int(k)))
                v, cur, how = esef_assets(facts, end)
                if v is not None:
                    rows.append({"end": end, "value": v, "currency": cur, "how": how})
            record("esef", ticker, ",".join(sorted(set(g.lei))), pd.DataFrame(rows, columns=["end", "value", "currency", "how"]))

    # SEC
    if SEC_UNIVERSE.exists():
        u = pd.read_csv(SEC_UNIVERSE, dtype=str)
        for ticker, g in u[u.excluded.isna()].groupby("yf_ticker"):
            parts = [pd.read_parquet(SEC_FACTS / f"{c}.parquet", columns=["concept", "unit", "start", "end", "value", "form", "filed"])
                     for c in g.cik if (SEC_FACTS / f"{c}.parquet").exists()]
            if parts:
                record("sec", ticker, "|".join(g.cik), sec_assets(pd.concat(parts, ignore_index=True)))

    # Korea (D90): OpenDART statements as ESEF-layout facts, the ticker joined on the stock code
    if paths.DART_MANIFEST.exists() and paths.KR_UNIVERSE.exists():
        record_korea(record, pd.read_csv(paths.DART_MANIFEST, dtype=str), pd.read_csv(paths.KR_UNIVERSE, dtype=str))

    # Japan (D93): EDINET reports, the ticker joined on the securities code
    if paths.EDINET_MANIFEST.exists() and paths.JP_UNIVERSE.exists():
        em = pd.read_csv(paths.EDINET_MANIFEST, dtype=str)
        by_code = {c: g for c, g in em.groupby("edinet_code")}
        for r in pd.read_csv(paths.JP_UNIVERSE, dtype=str).itertuples():
            record("edinet", r.yf_ticker, r.company_id, japan_assets(by_code.get(r.edinet_code, em.iloc[0:0])))

    res = pd.DataFrame(out)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    write_csv(res, OUT, index=False)
    write_csv(pd.DataFrame(years_out), OUT_YEARS, index=False)
    log.info("by source and status:\n%s", res.groupby(["source", "status"]).size().to_string())
    return 0


if __name__ == "__main__":
    sys.exit(main())
