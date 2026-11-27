"""Bad-data battery: realistic errors planted in new reports, on a full copy of the repo and data.

  python tools/stress_data.py <sandbox> plant      plant one error per company (newest report), keep originals
  python tools/stress_data.py <sandbox> run        review_esef_reports + update --no-fetch, as a real update does
  python tools/stress_data.py <sandbox> grade      what reached the database, case by case
  python tools/stress_data.py <sandbox> restore    put every original back (bytes and times), update, compare

Each case ends in one of:
  held        the company was held back whole (D53): its published figures stayed as before   - safe
  unchanged   not held, and its published figures did not change (a rule undid the error)    - safe
  corrected   a rule rebuilt the figure from the rest of the report (differs by rounding only) - safe
  fallback    revenue missing: the report's next-best revenue line, within 2%                 - safe
  dropped     the planted report was not used (e.g. not annual): that year left the figures    - safe if expected
  PUBLISHED   a planted error reached the database                                           - a gap to close
The newest year is what an update brings; checks that compare a year with both neighbours never see it,
so several cases run twice: with and without Yahoo figures for that year (the only outside check).
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pandas as pd

FIN = Path("data/processed/financials.parquet")
MANIFEST = Path("data/processed/esef_manifest.csv")
SEC = Path("data/processed/sec_facts")
YAHOO = Path("data/raw/yahoo")
HELD = Path("data/checks/update_held.csv")
SUMMARY = Path("data/checks/update_summary.txt")
WORK = Path("stress_data")                    # in the sandbox: originals, the case list, the figures before
CORE = ["revenue", "net_income", "total_assets", "total_liabilities", "total_equity", "eps_basic",
        "operating_cash_flow", "capex", "cash", "shares_weighted_basic"]

# id, source, needs Yahoo's figures for the year (True / False / None = either), what is planted
CASES = [
    ("E_revenue_x1000_yahoo", "esef", True, "revenue x1000"),
    ("E_revenue_x1000_noyahoo", "esef", False, "revenue x1000"),
    ("E_report_x1000_yahoo", "esef", True, "every money figure in the report x1000 (wrong decimals)"),
    ("E_report_x1000_noyahoo", "esef", False, "every money figure in the report x1000 (wrong decimals)"),
    ("E_assets_div1000", "esef", None, "total assets /1000, nothing else"),
    ("E_eps_x100", "esef", None, "EPS x100 (cents as euros)"),
    ("E_ni_sign", "esef", None, "net income sign flipped"),
    ("E_equity_sign", "esef", None, "total equity sign flipped"),
    ("E_capex_x1000", "esef", None, "capex x1000"),
    ("E_ocf_x1000", "esef", None, "operating cash flow x1000"),
    ("E_cash_x1000", "esef", None, "cash x1000"),
    ("E_cash_negative", "esef", None, "cash sign flipped"),
    ("E_revenue_missing", "esef", None, "revenue not in the report"),
    ("E_revenue_nan", "esef", None, "revenue value empty (NaN)"),
    ("E_ni_conflict", "esef", None, "net income twice in the report, the second 1.3x"),
    ("E_currency", "esef", None, "every money unit changed to another currency"),
    ("E_halfyear", "esef", None, "12-month figures made 6-month (a half-year report as annual)"),
    ("E_shares_x1000", "esef", None, "weighted shares x1000"),
    ("E_liabilities_missing", "esef", None, "total liabilities not in the report"),
    ("E_prior_restated", "esef", None, "last year's revenue in the new report 1.3x (a restatement)"),
    ("E_reviewed_moved", "esef", None, "a figure with a reviewed vs_yahoo warning moved 30% further from Yahoo (D52 must reopen it)"),
    ("S_revenue_x1000_yahoo", "sec", True, "revenue x1000"),
    ("S_report_x1000_noyahoo", "sec", False, "every USD figure of the 10-K x1000"),
    ("S_ni_sign", "sec", None, "net income sign flipped"),
    ("S_eps_x100", "sec", None, "EPS x100"),
    ("S_assets_div1000", "sec", None, "total assets /1000"),
    ("S_amended", "sec", None, "a later 10-K/A with net income 1.25x"),
    ("S_ni_conflict", "sec", None, "net income twice in the 10-K, the second 1.5x"),
    # Korea (D90): OpenDART facts in the ESEF layout, planted in the extracted file (the update does not re-extract)
    ("K_revenue_x1000_yahoo", "dart", True, "revenue x1000"),
    ("K_report_x1000_noyahoo", "dart", False, "every money figure in the report x1000"),
    ("K_report_x1000_yahoo", "dart", True, "every money figure in the report x1000"),
    ("K_eps_x100", "dart", None, "EPS x100"),
    ("K_ni_sign", "dart", None, "net income sign flipped"),
    ("K_assets_div1000", "dart", None, "total assets /1000"),
    ("K_ni_conflict", "dart", None, "net income twice in the report, the second 1.5x"),
    # Japan (D93): EDINET facts, the same
    ("J_revenue_x1000_yahoo", "edinet", True, "revenue x1000"),
    ("J_report_x1000_yahoo", "edinet", True, "every money figure in the report x1000"),
    ("J_eps_x100", "edinet", None, "EPS x100"),
    ("J_ni_sign", "edinet", None, "net income sign flipped"),
    ("J_assets_div1000", "edinet", None, "total assets /1000"),
    ("J_ni_conflict", "edinet", None, "net income twice in the report, the second 1.5x"),
    # a report that restates only some lines of the year before (D99); 10%, inside every other check's tolerance
    ("E_mixed_year", "esef", None, "last year's owners' profit in the new report 1.1x, the total and the minorities not in it"),
    ("S_mixed_year", "sec", None, "last year's owners' profit in the new 10-K 1.1x, the total and the minorities not in it"),
]
OWNERS_PROFIT = {"esef": ("ifrs-full:ProfitLossAttributableToOwnersOfParent", "ifrs-full:ProfitLoss"), "sec": ("us-gaap:NetIncomeLoss", "us-gaap:ProfitLoss")}
EDINET_MANIFEST = Path("data/processed/edinet_manifest.csv")
DART_MANIFEST = Path("data/processed/dart_manifest.csv")


def sandbox_imports():
    sys.path.insert(0, str(Path.cwd()))
    from pipeline.build_db import companies_frames
    from pipeline.yahoo_files import read_yahoo
    return companies_frames, read_yahoo


def newest(fin: pd.DataFrame) -> pd.DataFrame:
    f = fin.assign(end=fin.fiscal_year_end.astype(str).str[:10])
    last = f.groupby("company_id").end.max()
    return f[f.end == f.company_id.map(last)]


def eligible(fin: pd.DataFrame, source: str) -> pd.DataFrame:
    """Companies whose newest year is 2025 and whose core figures all come from that year's own report."""
    n = newest(fin)
    years = ("2025", "2026") if source == "edinet" else ("2025",)            # most Japanese years end in March
    n = n[(n.source == source) & ~n.is_bank & n.end.str[:4].isin(years)]
    core = [m for m in CORE if not (source in ("dart", "edinet") and m == "shares_weighted_basic")]   # neither gives share counts
    c = n[n.metric.isin(core) & ~n.derived & (n.value_source == "own_report")]
    ok = c.groupby("company_id").agg(k=("metric", "nunique"), filings=("filing_id", "nunique"))
    ok = ok[(ok.k == len(core)) & (ok.filings == 1)].index
    return n[n.company_id.isin(ok)]


def yahoo_has(ticker, end: str, read_yahoo) -> bool:
    y = read_yahoo(YAHOO, str(ticker)) if isinstance(ticker, str) else None
    if not y:
        return False
    e = pd.Timestamp(end)
    return any(abs((pd.Timestamp(k) - e).days) <= 15 for k in y.get("income", {}))


def fact_file(row) -> Path:
    if row.source == "sec":
        return SEC / f"{row.company_id.split(':')[1]}.parquet"
    if row.source == "edinet":
        m = pd.read_csv(EDINET_MANIFEST, dtype=str)
        return Path(m[m.doc_id == row.filing_id.removeprefix("EDINET-")].file.iloc[0])
    if row.source == "dart":
        m = pd.read_csv(DART_MANIFEST, dtype=str)
        return Path(m[m.rcept_no == row.filing_id.removeprefix("DART-")].file.iloc[0])
    m = pd.read_csv(MANIFEST, dtype=str)
    return Path(m[m.fxo_id == row.filing_id].file.iloc[0])


def mask(df: pd.DataFrame, source: str, concept: str, end: str, filing: str) -> pd.Series:
    e = df.end.astype(str).str[:10] == end
    if source == "sec":
        tax, c = concept.split(":", 1)
        return (df.taxonomy == tax) & (df.concept == c) & e & (df.accn == filing)
    return (df.concept == concept) & e & (df.dimensions.fillna("") == "")


def money(df: pd.DataFrame, source: str) -> pd.Series:
    u = df.unit.astype(str)
    return u.str.fullmatch(r"[A-Z]{3}") if source == "sec" else u.str.fullmatch(r"iso4217:[A-Z]{3}")


def save_original(p: Path) -> None:
    b = WORK / "originals" / p
    if not b.exists():
        b.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, b)
        st = p.stat()
        times = json.loads((WORK / "times.json").read_text()) if (WORK / "times.json").exists() else {}
        times[p.as_posix()] = [st.st_atime_ns, st.st_mtime_ns]
        (WORK / "times.json").write_text(json.dumps(times))


def plant_one(case: str, src: str, df: pd.DataFrame, rows: pd.DataFrame, end: str, filing: str, prior: str | None) -> pd.DataFrame:
    """The planted file content for one case. `rows`: the company's newest-year figures (metric -> concept)."""
    con = rows.set_index("metric").concept
    m = lambda metric, at=end: mask(df, src, con[metric], at, filing)
    scale = lambda metric, k: df.loc[m(metric), "value"].astype(float) * k
    in_report = (df.accn == filing) if src == "sec" else pd.Series(True, index=df.index)
    if case.endswith(("revenue_x1000_yahoo", "revenue_x1000_noyahoo")):
        df.loc[m("revenue"), "value"] = scale("revenue", 1000)
    elif case in ("E_report_x1000_yahoo", "E_report_x1000_noyahoo", "S_report_x1000_noyahoo", "K_report_x1000_noyahoo",
                  "K_report_x1000_yahoo", "J_report_x1000_yahoo"):
        mm = money(df, src) & in_report
        df.loc[mm, "value"] = df.loc[mm, "value"].astype(float) * 1000
    elif case.endswith("assets_div1000"):
        df.loc[m("total_assets"), "value"] = scale("total_assets", 1 / 1000)
    elif case.endswith("eps_x100"):
        df.loc[m("eps_basic"), "value"] = scale("eps_basic", 100)
        if "eps_diluted" in con:
            df.loc[m("eps_diluted"), "value"] = scale("eps_diluted", 100)
    elif case.endswith("ni_sign"):
        df.loc[m("net_income"), "value"] = scale("net_income", -1)
    elif case == "E_equity_sign":
        df.loc[m("total_equity"), "value"] = scale("total_equity", -1)
    elif case == "E_capex_x1000":
        df.loc[m("capex"), "value"] = scale("capex", 1000)
    elif case == "E_ocf_x1000":
        df.loc[m("operating_cash_flow"), "value"] = scale("operating_cash_flow", 1000)
    elif case == "E_cash_x1000":
        df.loc[m("cash"), "value"] = scale("cash", 1000)
    elif case == "E_cash_negative":
        df.loc[m("cash"), "value"] = scale("cash", -1)
    elif case == "E_revenue_missing":
        df = df[~m("revenue")]
    elif case == "E_revenue_nan":
        df.loc[m("revenue"), "value"] = float("nan")
    elif case.endswith("ni_conflict"):
        k = 1.3 if src == "esef" else 1.5
        extra = df[m("net_income")].head(1).copy()
        extra["value"] = extra.value.astype(float) * k
        df = pd.concat([df, extra], ignore_index=True)
    elif case == "E_currency":
        mm = money(df, src)
        cur = df.loc[mm, "unit"].astype(str).str[-3:].mode().iloc[0]
        new = "iso4217:USD" if cur != "USD" else "iso4217:EUR"
        df.loc[mm, "unit"] = new
    elif case == "E_halfyear":
        d = (df.period_type == "duration") & (df.end.astype(str).str[:10] == end)
        days = (pd.to_datetime(df.end.astype(str)) - pd.to_datetime(df.start.astype(str), errors="coerce")).dt.days
        hit = d & days.between(350, 380)
        newstart = (pd.Timestamp(end) - pd.Timedelta(days=181)).date()
        df.loc[hit, "start"] = newstart if not isinstance(df.start.dropna().iloc[0], str) else str(newstart)
    elif case == "E_shares_x1000":
        df.loc[m("shares_weighted_basic"), "value"] = scale("shares_weighted_basic", 1000)
    elif case == "E_liabilities_missing":
        df = df[~m("total_liabilities")]
    elif case == "E_prior_restated":
        mp = mask(df, src, con["revenue"], prior, filing)
        df.loc[mp, "value"] = df.loc[mp, "value"].astype(float) * 1.3
    elif case.endswith("_mixed_year"):
        owners, total = OWNERS_PROFIT[src]
        mp = mask(df, src, owners, prior, filing)
        df.loc[mp, "value"] = df.loc[mp, "value"].astype(float) * 1.1
        gone = (df.end.astype(str).str[:10] == prior) & df.concept.str.contains("oncontrolling|inorit", regex=True)
        if src == "sec":
            gone &= df.accn == filing
        df = df[~(gone | mask(df, src, total, prior, filing))]
    elif case == "S_amended":
        a = df[df.accn == filing].copy()
        a["accn"] = filing[:-6] + "999999"
        a["form"] = "10-K/A"
        a["filed"] = (pd.to_datetime(a.filed.astype(str)) + pd.Timedelta(days=30)).dt.date
        ni = mask(a, src, con["net_income"], end, a.accn.iloc[0])
        a.loc[ni, "value"] = a.loc[ni, "value"].astype(float) * 1.25
        df = pd.concat([df, a], ignore_index=True)
    else:
        raise ValueError(case)
    return df


def plant() -> int:
    companies_frames, read_yahoo = sandbox_imports()
    if WORK.exists():
        print(f"refused: {WORK} exists (a battery is planted); run restore first")
        return 2
    WORK.mkdir()
    fin = pd.read_parquet(FIN)
    fin.to_parquet(WORK / "financials_before.parquet")
    shutil.copy2(HELD, WORK / "held_before.csv") if HELD.exists() else None
    save_original(MANIFEST)
    tick = companies_frames()[0].set_index("company_id").yf_ticker
    used, plan = set(), []
    reviewed = pd.read_csv("reference/reviewed_warnings.csv", dtype=str)
    for case, src, need_y, what in CASES:
        el = eligible(fin, src)
        if case == "E_reviewed_moved":
            n = newest(fin)
            r = reviewed.merge(n[~n.derived & (n.value_source == "own_report") & (n.source == "esef")],
                               left_on=["company_id", "fiscal_year_end", "metric"], right_on=["company_id", "end", "metric"])
            r = r[~r.company_id.isin(used) & (r.check == "vs_yahoo")]
            # only a review whose warning fires today (a review can outlive its warning when Yahoo's figure moved)
            iss = pd.read_csv("data/checks/financials_issues.csv", dtype=str)
            iss = iss[iss.check == "vs_yahoo"].assign(e=lambda d: d.fiscal_year_end.str[:10])
            r = r.merge(iss[["company_id", "e", "metric", "detail"]], left_on=["company_id", "end", "metric"],
                        right_on=["company_id", "e", "metric"])
            if r.empty:
                plan.append({"case": case, "skipped": "no reviewed vs_yahoo warning firing on a newest-year figure"})
                continue
            x = r.iloc[0]
            cid, metric, d = x.company_id, x.metric, x.detail
            ours, yv = (float(v.replace(",", "")) for v in pd.Series([d]).str.extract(r"ours (-?[\d,.]+) vs Yahoo (-?[\d,.]+)").iloc[0])
            away = 1.3 if abs(ours) >= abs(yv) else 0.7          # further from Yahoo: the warning must stay, and reopen
            rows = n[n.company_id == cid]
        else:
            ids = [c for c in el.company_id.unique() if c not in used]
            if need_y is not None:
                end_of = el.drop_duplicates("company_id").set_index("company_id").end
                ids = [c for c in ids if yahoo_has(tick.get(c), end_of[c], read_yahoo) == need_y]
            if case == "E_prior_restated":
                ids = [c for c in ids if ((fin.company_id == c) & (fin.metric == "revenue")).sum() >= 3]
            if case.endswith("_mixed_year"):
                owners, total = OWNERS_PROFIT[src]
                t = fin[fin.value_source.eq("own_report") & ~fin.derived].assign(e=fin.fiscal_year_end.astype(str).str[:10])
                t = t[t.e.str[:4] == "2024"]                     # the year before the planted report's
                has = lambda m, c: set(t[(t.metric == m) & (t.concept == c)].company_id)
                ids = [c for c in ids if c in has("net_income", owners) & has("net_income_incl_minorities", total)]
            if not ids:
                plan.append({"case": case, "skipped": "no eligible company"})
                continue
            cid = pd.Series(ids).sample(1, random_state=len(plan) + 3).iloc[0]
            rows = el[el.company_id == cid]
            metric = None
        used.add(cid)
        r0 = rows.iloc[0]
        end, filing = r0.end, rows[rows.metric == (metric or "revenue")].filing_id.iloc[0] if (rows.metric == (metric or "revenue")).any() else r0.filing_id
        ends = sorted(fin[fin.company_id == cid].fiscal_year_end.astype(str).str[:10].unique())
        prior = ends[-2] if len(ends) > 1 else None
        path = fact_file(rows[rows.filing_id == filing].iloc[0])
        save_original(path)
        df = pd.read_parquet(path)
        if case == "E_reviewed_moved":
            mm = mask(df, src, rows.set_index("metric").concept[metric], end, filing)
            df.loc[mm, "value"] = df.loc[mm, "value"].astype(float) * away
        else:
            df = plant_one(case, src, df, rows, end, filing, prior)
        df.to_parquet(path, index=False)
        plan.append({"case": case, "company_id": cid, "ticker": tick.get(cid), "end": end, "file": path.as_posix(),
                     "yahoo_has_year": yahoo_has(tick.get(cid), end, read_yahoo), "what": what, "metric": metric})
        print(f"planted {case:26} {cid:28} {str(tick.get(cid)):10} {end}  {what}")
    pd.DataFrame(plan).to_csv(WORK / "plan.csv", index=False)
    return 0


def env() -> dict:
    return dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONPATH=".")


def run() -> int:
    codes = {}
    for cmd in (["-m", "pipeline.review_esef_reports"], ["-m", "pipeline.update", "--no-fetch"]):
        r = subprocess.run([sys.executable, *cmd], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", env=env())
        print(f"{' '.join(cmd)}: exit {r.returncode}")
        codes[" ".join(cmd)] = r.returncode
    (WORK / "run.json").write_text(json.dumps(codes))
    print(SUMMARY.read_text(encoding="utf-8"))
    return 1 if any(codes.values()) else 0


def grade() -> int:
    codes = json.loads((WORK / "run.json").read_text()) if (WORK / "run.json").exists() else {}
    if not codes or any(codes.values()):       # a failed update puts everything back: 'unchanged' would prove nothing (2026-11-24)
        print(f"VOID: the update did not finish ({codes or 'never run'}); nothing can be graded")
        return 2
    plan = pd.read_csv(WORK / "plan.csv", dtype=str)
    before = pd.read_parquet(WORK / "financials_before.parquet")
    after = pd.read_parquet(FIN)
    held = set(pd.read_csv(HELD, dtype=str).company_id) if HELD.exists() else set()
    planted = set(plan.company_id.dropna())
    key = ["company_id", "fiscal_year_end", "metric"]

    def table(f, cid):
        """value and currency label: a planted currency error keeps the numbers (stress test 2026-11-17)."""
        x = f[f.company_id == cid].assign(fiscal_year_end=lambda d: d.fiscal_year_end.astype(str).str[:10])
        return x.set_index(key).apply(lambda r: (r.value, str(r.unit)), axis=1)

    bad = 0
    for p in plan.itertuples():
        if not isinstance(p.company_id, str):
            print(f"{p.case:26} SKIPPED ({p.skipped})")
            continue
        a, b = table(before, p.company_id), table(after, p.company_id)
        gone = sorted(set(a.index) - set(b.index))
        new = sorted(set(b.index) - set(a.index))
        both = a.index.intersection(b.index)
        same = lambda x, y: x[1] == y[1] and ((pd.isna(x[0]) and pd.isna(y[0])) or x[0] == y[0])
        changed = [(k, a[k], b[k]) for k in both if not same(a[k], b[k])]
        if p.company_id in held and not gone and not new and not changed:
            status = "held"
        elif not gone and not new and not changed:
            status = "unchanged"
        elif gone and not new and not changed and all(k[1] == p.end for k in gone):
            status = "dropped"
        elif not gone and not new and all(x[1] == y[1] and pd.notna(x[0]) and pd.notna(y[0]) and x[0]
                                          and abs(y[0] / x[0] - 1) <= 1e-4 for _, x, y in changed):
            status = "corrected"            # a rule rebuilt the figure from the rest of the report (rounding only)
        elif (p.case == "E_revenue_missing" and not gone and not new and all(k[2] == "revenue" for k, _, _ in changed)
              and all(abs(y[0] / x[0] - 1) <= 0.02 for _, x, y in changed if x[0])):
            status = "fallback"             # the report's next-best revenue line, within 2%: a real figure of the report
        else:
            status = "PUBLISHED"
            bad += 1
        yh = "Yahoo has the year" if p.yahoo_has_year == "True" else "no Yahoo figures for the year"
        print(f"{p.case:26} {status:10} {p.company_id} {p.ticker} {p.end} ({yh}): {p.what}")
        for k, x, y in changed[:6]:
            print(f"      {k[1]} {k[2]}: {x[0]:,.4g} {x[1]} -> {y[0]:,.4g} {y[1]}")
        for k in gone[:4]:
            print(f"      left the figures: {k[1]} {k[2]}")
        for k in new[:4]:
            print(f"      new figure: {k[1]} {k[2]}")
    others_b = before[~before.company_id.isin(planted)].sort_values(key).reset_index(drop=True)
    others_a = after[~after.company_id.isin(planted)].sort_values(key).reset_index(drop=True)
    same = others_b.astype(str).equals(others_a.astype(str))
    print(f"\nevery other company unchanged: {same}")
    print(f"planted errors that reached the database: {bad}")
    return 1 if bad or not same else 0


def restore() -> int:
    times = json.loads((WORK / "times.json").read_text())
    for f, (at, mt) in times.items():
        shutil.copy2(WORK / "originals" / f, f)
        os.utime(f, ns=(at, mt))
    print(f"{len(times)} files put back with their times")
    r = subprocess.run([sys.executable, "-m", "pipeline.update", "--no-fetch"], stdin=subprocess.DEVNULL, capture_output=True,
                       text=True, encoding="utf-8", errors="replace", env=env())
    print(f"update: exit {r.returncode}")
    print(SUMMARY.read_text(encoding="utf-8"))
    c = subprocess.run([sys.executable, "tools/regression.py", "compare"], capture_output=True, text=True, env=env())
    print(c.stdout[-800:])
    shutil.rmtree(WORK)
    return 0


def main() -> int:
    acts = {"plant": plant, "run": run, "grade": grade, "restore": restore}
    if len(sys.argv) != 3 or sys.argv[2] not in acts:
        print(__doc__)
        return 2
    sandbox = Path(sys.argv[1]).resolve()
    if sandbox == Path(__file__).resolve().parents[1]:
        print("refused: this is the real repo; give the sandbox copy")
        return 2
    os.chdir(sandbox)
    return acts[sys.argv[2]]()


if __name__ == "__main__":
    sys.exit(main())
