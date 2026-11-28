"""Download, extract and verify the annual reports of every European company in the
universe (data/reference/universe.csv), largest first.

Per LEI:
  1. list its filings (cached in data/raw/esef_index/<LEI>.json),
  2. pick the fiscal year-end month: the only month it files in, else Yahoo's
     lastFiscalYearEnd, else December (recorded as 'fy_month_source'),
  3. keep one annual report per year-end from FY2020 (choose_annual: English, home country, latest),
  4. download the JSON, extract all numeric facts to Parquet, verify, delete the JSON (D22),
  5. check the report really is annual: a ~12-month ProfitLoss or Revenue ending on its date.
Every report gets a manifest row immediately (data/processed/esef_manifest.csv), so the run
can stop and resume at any point. A filing already in the manifest (by fxo_id) is never
fetched again.

Second pass (--second-pass), after review_esef_reports: every company with no annual report
yet - deferred ones (Yahoo data arrived later), failed ones, and those whose chosen month gave
no annual report (Gimv: March year-end) - tries each month it files in, most frequent first,
until one gives annual reports.

Gap fill (--fill-gaps), after the second pass and review_esef_reports: a company-year with no
annual report although the company files around then. Two causes found on 2026-11-15:
52/53-week years ending in early January (Ahold FY2021 ends 2 Jan 2022: "month 1") and
metadata dates that are the publication date (Unilever "2023-02-09", Tenaris "2024-04-30").
Every filing from 10 days before to 200 days after the expected year end is fetched (one per
date, English / home country / latest first); review_esef_reports then finds its true period
end or marks it not annual. These files are named with the filing id, so a second filing with
the same metadata date never reuses the first one's file.

Update (--refresh-due, D55): the filings list of a company with a report due is read again
(its next year end plus 4 months has passed, up to 24 months; and every company with no annual
report yet). A refreshed list only adds filings, and a company with annual reports keeps the
year-end month they have, so a new half-year filing cannot switch it to another month.

Run from the repo root:  python -m pipeline.fetch_esef_universe [--second-pass | --fill-gaps | --refresh-due]
"""

import argparse
import csv
import json
from collections import Counter
import logging
import sys
import time
from datetime import date
from pathlib import Path

import pandas as pd

from pipeline import logs, paths
from pipeline.esef_dims import own_statements

from pipeline.extract_esef import PROCESSED, extract
from pipeline.hints import Session
from pipeline.http import NETWORK_ERRORS, SourceDown, Streak, download, get_json, make_session
from pipeline.safe_write import write_text
from pipeline.yahoo_files import read_yahoo

BASE = "https://filings.xbrl.org"
UNIVERSE = paths.UNIVERSE
INDEX_DIR = paths.ESEF_INDEX
RAW_DIR = paths.RAW_ESEF
YAHOO_DIR = paths.YAHOO_INFO
MANIFEST = paths.ESEF_MANIFEST
FIRST_PERIOD = "2020-01-01"
PAUSE_SECONDS = 1.5
DOWN_AFTER = 5                # failures in a row before the site counts as down (each costs minutes of retries)
DUE_AFTER_MONTHS = 4          # D55: a report is looked for from 4 months after the year end ...
GIVE_UP_MONTHS = 24           # ... until 24 months after it (later: the company stopped filing here)
MANIFEST_COLS = ["yf_ticker", "lei", "country", "period_end", "fxo_id", "filing_country", "date_added", "json_url",
                 "fy_month", "fy_month_source", "facts", "facts_nondimensional", "json_mb", "parquet_kb",
                 "annual_check", "file", "status", "error"]

log = logging.getLogger("fetch_esef_universe")


def choose_annual(filings: list[dict], fy_end_month: int, home_country: str) -> list[dict]:
    """One annual filing per period end. Preference: has JSON, English version,
    filed in the home country, then the most recently added (a correction)."""
    rows = [f for f in filings if f["json_url"] and f["period_end"] and int(f["period_end"][5:7]) == fy_end_month]
    def rank(f):
        name = f["json_url"].rsplit("/", 1)[-1]
        return ("-en" in name, f["country"] == home_country, f["date_added"])
    best = {}
    for f in rows:
        if f["period_end"] not in best or rank(f) > rank(best[f["period_end"]]):
            best[f["period_end"]] = f
    return [best[k] for k in sorted(best)]


def list_filings_cached(session: Session, lei: str, refresh: bool = False) -> list[dict]:
    """The company's filings on filings.xbrl.org, cached. refresh=True reads the list again and
    keeps every filing the cache knew (a site hiccup can never shrink a good list)."""
    path = INDEX_DIR / f"{lei}.json"
    old = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    if old is not None and not refresh:
        return old
    out, page = [], 1
    while True:
        d = get_json(session, f"{BASE}/api/entities/{lei}/filings?page%5Bsize%5D=100&page%5Bnumber%5D={page}")
        if d is None:
            break
        for f in d["data"]:
            a = f["attributes"]
            # viewer_url: the human-readable report (D68: not derivable from json_url); published: the company's
            # publication date where the site has it (date_added is the upload, often much later: D83)
            out.append({"lei": lei, "fxo_id": a["fxo_id"], "period_end": a["period_end"], "country": a["country"],
                        "date_added": a["date_added"], "json_url": a["json_url"], "sha256": a.get("sha256"),
                        "viewer_url": a.get("viewer_url"), "report_url": a.get("report_url"),
                        "published": a.get("published")})
        if len(d["data"]) < 100:
            break
        page += 1
        time.sleep(PAUSE_SECONDS)
    if old:
        seen = {f["fxo_id"] for f in out}
        out += [f for f in old if f["fxo_id"] not in seen]
    INDEX_DIR.mkdir(parents=True, exist_ok=True)
    write_text(path, json.dumps(out), encoding="utf-8")
    time.sleep(PAUSE_SECONDS)
    return out


def due_leis(manifest: pd.DataFrame, leis, today: date) -> set:
    """D55: companies whose filings list is worth reading again: no annual report yet, or the next
    year end plus DUE_AFTER_MONTHS has passed (up to GIVE_UP_MONTHS) with no report for it."""
    a = manifest[(manifest.status == "ok") & (manifest.annual_check == "annual")]
    last = pd.to_datetime(a.groupby("lei").period_end.max())
    today = pd.Timestamp(today)
    out = set()
    for lei in leis:
        if lei not in last.index:
            out.add(lei)
            continue
        nxt = last[lei] + pd.DateOffset(years=1)
        if nxt + pd.DateOffset(months=DUE_AFTER_MONTHS) <= today < nxt + pd.DateOffset(months=GIVE_UP_MONTHS):
            out.add(lei)
    return out


def known_months(manifest: pd.DataFrame) -> dict:
    """lei -> the year-end month its annual reports were chosen with (gap-fill rows carry 0)."""
    a = manifest[(manifest.status == "ok") & (manifest.annual_check == "annual")]
    fm = pd.to_numeric(a.fy_month, errors="coerce").fillna(0).astype(int)
    a = a.assign(fm=fm)[fm > 0]
    return {lei: int(g.fm.mode().iloc[0]) for lei, g in a.groupby("lei")}


def fiscal_month(filings: list[dict], ticker: str) -> tuple[int, str]:
    months = {int(f["period_end"][5:7]) for f in filings if f["json_url"] and f["period_end"] and f["period_end"][:2] in ("19", "20")}
    if len(months) == 1:
        return months.pop(), "only_month_filed"
    y = read_yahoo(YAHOO_DIR, ticker)
    if y is None:
        return 0, "deferred_no_yahoo_yet"          # several months filed and no Yahoo data yet: decide later
    ts = y["info"].get("lastFiscalYearEnd")
    if ts:
        m = pd.Timestamp(ts, unit="s").month
        if not months or m in months:
            return m, "yahoo_lastFiscalYearEnd"
    return 12, "default_december"


def months_by_frequency(filings: list[dict]) -> list[int]:
    c = Counter(int(f["period_end"][5:7]) for f in filings if f["json_url"] and f["period_end"] and f["period_end"][:2] in ("19", "20"))
    return [m for m, _ in c.most_common()]


def is_annual(parquet: Path, period_end: str, lei: str | None = None) -> bool:
    df = own_statements(pd.read_parquet(parquet, columns=["concept", "period_type", "start", "end", "dimensions"]), lei)
    end = date.fromisoformat(period_end)
    d = df[(df.period_type == "duration") & (df.dimensions == "") & (df.end == end)
           & df.concept.isin(["ifrs-full:ProfitLoss", "ifrs-full:Revenue", "ifrs-full:ProfitLossAttributableToOwnersOfParent"])]
    days = (pd.to_datetime(d.end) - pd.to_datetime(d.start)).dt.days
    return bool(days.between(350, 380).any())


def _replace_failed(row: dict, cols: list[str]) -> bool:
    """One row per report: a report retried every update (a failed conversion the site may fix) replaces its own
    earlier 'failed' row, and a success drops it, instead of a new row each run. Every other row is written back
    value for value (csv in, csv out), so no other company's inputs change. True: the row is written."""
    fid = str(row.get("fxo_id") or "")
    with open(MANIFEST, encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    stale = [i for i, r in enumerate(rows) if r.get("fxo_id") == fid and r.get("status") == "failed"]
    if not fid or not stale:
        return False
    keep = [r for i, r in enumerate(rows) if i not in stale]
    pos = stale[0] if row.get("status") == "failed" else len(keep)     # a retry stays where the report was
    keep.insert(min(pos, len(keep)), {c: ("" if row.get(c) is None else row.get(c)) for c in cols})
    tmp = MANIFEST.with_suffix(".tmp")
    with open(tmp, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(keep)
    tmp.replace(MANIFEST)                                   # all or nothing: a crash leaves the old file
    return True


def done_filings() -> set:
    """fxo_ids already extracted. (Not lei + period_end: review_esef_reports corrects period ends.)"""
    if not MANIFEST.exists():
        return set()
    m = pd.read_csv(MANIFEST, dtype=str)
    return set(m[m.status == "ok"].fxo_id)


def append(row: dict) -> None:
    """Append under the file's OWN header: review_esef_reports adds columns, and a row written
    with a shorter column list would shift every value into the wrong column."""
    new = not MANIFEST.exists()
    MANIFEST.parent.mkdir(parents=True, exist_ok=True)
    cols = MANIFEST_COLS
    if not new:
        with open(MANIFEST, encoding="utf-8") as fh:
            cols = next(csv.reader(fh))
        if _replace_failed(row, cols):
            return
    with open(MANIFEST, "a", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        if new:
            w.writeheader()
        w.writerow(row)


def gap_candidates(annual_ends: list[date], filings: list[dict], done: set, first_year: int = 2020) -> list[tuple[date, dict]]:
    """(expected year end, filing) for every year with no annual report within 10 days of its
    expected end, and every unfetched filing dated -10..+200 days from that end."""
    ends = pd.to_datetime(pd.Series(annual_ends))
    month = int(ends.dt.month.mode().iloc[0])
    fl = [f for f in filings if f["json_url"] and f["period_end"] and f["period_end"][:2] in ("19", "20")]
    if not fl:
        return []
    first = min(pd.Timestamp(f["period_end"]) for f in fl)
    last = max(pd.Timestamp(f["period_end"]) for f in fl)
    out = []
    for y in range(max(first_year, first.year - 1), last.year + 1):
        exp = pd.Timestamp(year=y, month=month, day=1) + pd.offsets.MonthEnd(0)
        if exp > last + pd.Timedelta(days=10) or ((ends - exp).dt.days.abs() <= 10).any():
            continue
        for f in fl:
            if f["fxo_id"] not in done and -10 <= (pd.Timestamp(f["period_end"]) - exp).days <= 200:
                out.append((exp.date(), f))
    return out


def process(session: Session, c: tuple, filings: list[dict], month: int, source: str, done: set,
            chosen: list[dict] | None = None) -> int:
    """Fetch, extract and check the annual reports of one company for one year-end month
    (or the given filings: gap fill). Returns how many are annual."""
    annual = 0
    gap_fill = chosen is not None
    if chosen is None:
        chosen = [f for f in choose_annual(filings, month, c.country) if f["period_end"] >= FIRST_PERIOD]
    for f in chosen:
        if f["fxo_id"] in done:
            continue
        row = {"yf_ticker": c.yf_ticker, "lei": c.lei, "country": c.country, "period_end": f["period_end"],
               "period_end_meta": f["period_end"], "fxo_id": f["fxo_id"], "filing_country": f["country"],
               "date_added": f["date_added"], "json_url": f["json_url"], "fy_month": month, "fy_month_source": source}
        stem = f"{f['period_end']}__{f['fxo_id']}" if gap_fill else f["period_end"]
        raw = RAW_DIR / c.lei / f"{stem}.json"
        out = PROCESSED / c.lei / f"{stem}.parquet"
        try:
            if not out.exists():
                if not raw.exists():
                    download(session, BASE + f["json_url"], raw)
                    time.sleep(PAUSE_SECONDS)
                row.update(extract(raw, out))
                if not int(row.get("facts") or 0):
                    # the site's own JSON can be a failed conversion: facts with no concept and
                    # no value (Bluenord 2025, HAKI Safety 2024) - nothing to use, say so
                    out.unlink(missing_ok=True)
                    raise ValueError("no numeric facts in the site's JSON (conversion error on filings.xbrl.org)")
            row["annual_check"] = "annual" if is_annual(out, f["period_end"], c.lei) else "NOT_ANNUAL"
            row.update({"file": out.as_posix(), "status": "ok"})
            annual += row["annual_check"] == "annual"
            done.add(f["fxo_id"])
        except NETWORK_ERRORS:
            raise                       # not the file's fault: no manifest row, tried again next time
        except Exception as e:
            row.update({"status": "failed", "error": str(e)[:300]})
            log.warning("%s %s: %s", c.yf_ticker, f["period_end"], e)
        append(row)
    return annual


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--second-pass", action="store_true", help="companies with no annual report yet: try every month")
    ap.add_argument("--fill-gaps", action="store_true", help="years with no annual report: fetch filings near the year end")
    ap.add_argument("--refresh-due", action="store_true", help="update (D55): read again the filings lists of companies with a report due")
    ap.add_argument("--refresh-all", action="store_true", help="read every filings list again (once, 2026-11: the viewer "
                                                                 "links and publication dates; also finds late reports)")
    args = ap.parse_args(argv)
    if args.fill_gaps:
        return fill_gaps()
    logs.setup()
    u = pd.read_csv(UNIVERSE).sort_values("market_cap_eur", ascending=False, na_position="last")
    done = done_filings()
    if args.second_pass:
        m = pd.read_csv(MANIFEST, dtype=str)
        have = set(m[(m.status == "ok") & (m.annual_check == "annual")].lei)
        failed = set(m[(m.status == "failed") & ~m.fxo_id.isin(done)].lei)          # retried with today's extractor
        u = u[~u.lei.isin(have) | u.lei.isin(failed)]
        log.info("second pass: %d companies without an annual report or with a failed filing", len(u))
    due, months = set(), {}
    if (args.refresh_due or args.refresh_all) and MANIFEST.exists():
        m = pd.read_csv(MANIFEST, dtype=str)
        due = set(u.lei) if args.refresh_all else due_leis(m, u.lei, date.today())
        months = known_months(m)
        log.info("update: %d companies' filings lists are read again", len(due))
    session = make_session()
    streak = Streak(DOWN_AFTER, "filings.xbrl.org")
    try:
        for i, c in enumerate(u.itertuples(), 1):
            fetched = c.lei in due or not (INDEX_DIR / f"{c.lei}.json").exists()      # a cached list proves nothing
            try:
                filings = list_filings_cached(session, c.lei, refresh=c.lei in due)
            except NETWORK_ERRORS as e:
                log.warning("%s %s: listing failed: %s", c.yf_ticker, c.lei, e)
                streak.failed(e)
                continue
            except Exception as e:
                log.warning("%s %s: listing failed: %s", c.yf_ticker, c.lei, e)
                continue
            if fetched:
                streak.ok()
            month, source = (months[c.lei], "known_month") if c.lei in months else fiscal_month(filings, c.yf_ticker)
            try:
                if not args.second_pass:
                    if month == 0:
                        continue                        # second pass, once Yahoo's fiscal year end is known
                    process(session, c, filings, month, source, done)
                else:
                    order = ([month] if month else []) + [x for x in months_by_frequency(filings) if x != month]
                    for k, mo in enumerate(order):
                        n = process(session, c, filings, mo, source if mo == month else f"second_pass_month_{k + 1}", done)
                        if n:
                            log.info("%s: %d annual reports with year-end month %d", c.yf_ticker, n, mo)
                            break
                    else:
                        log.info("%s: no annual report in any month %s", c.yf_ticker, order)
            except NETWORK_ERRORS as e:
                log.warning("%s: a download failed (tried again next time): %s", c.yf_ticker, e)
                streak.failed(e)
            if i % 50 == 0:
                log.info("%d/%d companies processed", i, len(u))
    except SourceDown as e:
        log.error("stopped: %s", e)
        return 1
    log.info("done: %d companies", len(u))
    return 0


def fill_gaps() -> int:
    logs.setup()
    u = pd.read_csv(UNIVERSE).set_index("lei")
    m = pd.read_csv(MANIFEST, dtype=str)
    done = set(m.fxo_id)                      # every filing tried once, ok or not
    a = m[(m.status == "ok") & (m.annual_check == "annual")]
    session = make_session()
    streak = Streak(DOWN_AFTER, "filings.xbrl.org")
    try:
        return _fill_gaps(u, a, done, session, streak)
    except SourceDown as e:
        log.error("stopped: %s", e)
        return 1


def _fill_gaps(u: pd.DataFrame, a: pd.DataFrame, done: set, session: Session, streak: Streak) -> int:
    n = 0
    for lei, g in a.groupby("lei"):
        if lei not in u.index:
            continue
        c = u.loc[lei]
        c = pd.Series({**c.to_dict(), "lei": lei}).to_frame().T.itertuples().__next__()
        try:
            filings = list_filings_cached(session, lei)
        except NETWORK_ERRORS as e:
            streak.failed(e)
            continue
        cands = gap_candidates([date.fromisoformat(x) for x in g.period_end], filings, done)
        # one filing per metadata date: English, home country, latest
        picked = {}
        for _, f in cands:
            for best in choose_annual([f2 for _, f2 in cands], int(f["period_end"][5:7]), c.country):
                picked[best["fxo_id"]] = best
        if picked:
            try:
                k = process(session, c, filings, 0, "gap_fill", done, chosen=sorted(picked.values(), key=lambda f: f["period_end"]))
            except NETWORK_ERRORS as e:
                log.warning("%s: a download failed (tried again next time): %s", c.yf_ticker, e)
                streak.failed(e)
                continue
            streak.ok()
            n += len(picked)
            log.info("%s: %d filings fetched for missing years, %d annual by their own date", c.yf_ticker, len(picked), k)
    log.info("done: %d gap filings; now run review_esef_reports", n)
    return 0


if __name__ == "__main__":
    sys.exit(main())
