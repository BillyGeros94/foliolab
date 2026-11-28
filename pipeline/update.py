"""Bring the database up to date with one command (D51, D52, D53).

  1. build    rebuild the figures of companies whose inputs changed (build_financials --changed).
              A change to the shared rules needs a full rebuild (about 2 h): refused unless
              --allow-full is given.
  2. check    check_financials on all companies.
  3. hold     a rebuilt company with an error or an open warning is held back whole (D53): its
              figures, fingerprint and dropped-revenue rows go back to what they were before the
              update (a new company is left out), so the next update tries it again. Its new
              figures are kept for review in data/checks/update_held_figures.parquet and the
              findings in data/checks/update_held.csv. The checks then run again and must be
              clean (0 errors, 0 open warnings); otherwise the update stops.
  4. db       build_db: the database is replaced only when it is built in full; then build_serving
              (the agent's database, D66) - a failure there is reported, the app keeps the previous one.
  5. summary  printed and written to data/checks/update_summary.txt.

Any failure stops the update before build_db: the database in use stays as it was.
Downloading comes first (D55; --no-fetch skips it), for the current company list:
  European reports  filings lists of companies with a report due, their new reports, the
                    report review, gap fill for misdated reports, the review again;
  SEC               companyfacts.zip again and new quarterly files, extract, supplement;
  rates, prices     the ECB rates, every current company's new prices;
  Yahoo             company data again only for companies whose inputs changed;
  checks            link verification, source checks, cross-listings.
--universe first rebuilds the company list with D35's rules (D55): SEC files, the S&P 500 as it is
today (sync_sp500), European and other foreign SEC filers (D85), the ESEF filers and their listings. It is compared with
the list before: joins, leaves and ticker changes go in the summary, and if more than 25 European
or 40 SEC companies would leave at once (an incomplete answer from a source) the old list is put
back and the update stops; --accept-universe lets it through after a look.
Data files a crash left damaged are found first (verify_files): removed so the downloads bring them
back, or, with --no-fetch, the update stops naming them; checked again after the downloads.
Only one update runs at a time (data/update.lock; a lock left by a crash is taken over).
Each update keeps a folder (data/checks/updates/<date_time>/: summary, changes, held, extremes; update_report).
An update killed half-way (a crash, a power cut, Ctrl+C) leaves a marker in the backup folder;
the next update first puts back what it had changed, so unchecked figures are never taken as
up to date.

Run from the repo root:  python -m pipeline.update [--no-fetch | --universe [--accept-universe]] [--allow-full]
"""

import argparse
import logging
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pandas as pd

from pipeline import build_cache, logs, paths, update_report
from pipeline.safe_write import write_csv, write_parquet, write_text

FIN = paths.FINANCIALS
DROPPED = paths.DERIVED_REVENUE_DROPPED
ISSUES = paths.FINANCIALS_ISSUES
BACKUP = paths.UPDATE_BACKUP
HELD = paths.UPDATE_HELD
HELD_FIGURES = paths.UPDATE_HELD_FIGURES
# D103: a held company whose inputs have not changed since it was held is not built again: its figures from that build
# and its dropped rows are kept, with the fingerprint its inputs had then (here, not in paths.py: a build-rule file)
HELD_FP = Path("data/checks/update_held_fingerprints.csv")
HELD_DROPPED = Path("data/checks/update_held_dropped.csv")
SUMMARY = paths.UPDATE_SUMMARY
FETCH_STEPS: list[list[str]] = [       # D55: in this order; each later step reads the earlier ones' files
    ["pipeline.fetch_esef_universe", "--refresh-due"],
    ["pipeline.review_esef_reports"],
    ["pipeline.fetch_esef_universe", "--fill-gaps"],
    ["pipeline.fetch_esef_official"],               # D103: official packages filings.xbrl.org lacks (a reviewed list)
    ["pipeline.review_esef_reports"],
    ["pipeline.fetch_sec", "--companyfacts", "--refresh"],
    ["pipeline.extract_sec"],
    ["pipeline.fetch_dart"],                        # D90: Korea; asks only for what is new
    ["pipeline.extract_dart"],
    ["pipeline.fetch_edinet"],                      # D93: Japan; daily lists of the last days, new reports
    ["pipeline.extract_edinet"],
    ["pipeline.supplement_sec"],
    ["pipeline.fetch_fx"],
    ["pipeline.fetch_macro", "--if-older", "25"],   # D57: monthly; the World Bank and the IMF
    ["pipeline.fetch_fx_extra"],                   # D88: IMF and the Fed, for currencies the ECB lacks
    ["pipeline.fetch_prices", "--current"],
    ["pipeline.process_prices"],
    ["pipeline.fetch_yahoo_info", "--changed"],     # after reports and prices: it asks which inputs changed
    ["pipeline.verify_links"],
    ["pipeline.checks", "--report"],              # findings on the raw sources: a report, not a gate
    ["pipeline.cross_listings"],
]

UNIVERSE_STEPS: list[list[str]] = [    # --universe (D35, D55), before the downloads
    ["pipeline.fetch_sec"],                         # the SEC's ticker file and quarterly data sets
    ["pipeline.sync_sp500"],
    ["pipeline.find_sec_europeans"],
    ["pipeline.find_sec_foreign"],                  # D85: the rest of the world's SEC filers
    ["pipeline.list_esef_entities"],
    ["pipeline.list_yahoo_equities"],
    ["pipeline.find_listings_by_isin"],
    ["pipeline.match_universe"],
    ["pipeline.search_listings"],
    ["pipeline.match_universe"],
    ["pipeline.fetch_yahoo_info"],                  # new companies: Yahoo's year end picks their reports' month
]
SECOND_PASS = ["pipeline.fetch_esef_universe", "--second-pass"]    # --universe: new companies, every month
VERIFY = ["pipeline.verify_files"]                                   # damaged files (a crash): before and after downloads
SERVING = ["pipeline.build_serving"]                                 # after publishing: the agent's database (D66)
EXTREMES = ["pipeline.extremes"]                                     # after publishing: the edges, where errors show
EXTREMES_FILE = Path("data/checks/update_extremes.txt")
UNIVERSE_FILES = [paths.UNIVERSE, paths.UNIVERSE_CANDIDATES, paths.SEC_UNIVERSE]
MAX_LEFT = {"European": 25, "SEC": 40}
LOCK = Path("data/update.lock")
BUILDING = BACKUP / "IN_PROGRESS"                  # a build not finished: its backup must be put back
UNI_BACKUP = BACKUP / "universe"
UNI_CHANGING = UNI_BACKUP / "IN_PROGRESS"          # a company list not yet accepted
MANIFEST_BEFORE = BACKUP / "esef_manifest_before.csv"   # for the report folder: the reports before the downloads

log = logging.getLogger("update")


class UpdateStopped(Exception):
    """The update cannot go on; the database in use is untouched."""


def run(module: str, *args: str) -> None:
    """One pipeline step in its own process (memory is freed after each, for the 4 GB laptop)."""
    t = time.time()
    log.info("running %s %s", module, " ".join(args))
    r = subprocess.run([sys.executable, "-m", module, *args], stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        raise UpdateStopped(f"{module} failed (exit code {r.returncode})")
    log.info("%s done in %.1f min", module, (time.time() - t) / 60)


def pid_alive(pid: int) -> bool:
    """Is a process with this id running? (A lock whose process is gone was left by a crash.)"""
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, pid)          # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = k.GetExitCodeProcess(h, ctypes.byref(code))
        k.CloseHandle(h)
        return bool(ok) and code.value == 259          # STILL_ACTIVE
    try:
        os.kill(pid, 0)                                # signal 0 only asks (never on Windows: there it would kill)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def started_at(pid: int) -> float | None:
    """When the process with this id started (seconds since 1970); None where it cannot be asked."""
    if sys.platform != "win32" or pid <= 0:
        return None
    import ctypes
    k = ctypes.windll.kernel32
    h = k.OpenProcess(0x1000, False, pid)
    if not h:
        return None
    t = [ctypes.c_ulonglong() for _ in range(4)]       # created, exited, kernel, user: 100 ns since 1601
    ok = k.GetProcessTimes(h, *[ctypes.byref(x) for x in t])
    k.CloseHandle(h)
    return t[0].value / 1e7 - 11644473600 if ok else None


def holds_lock(pid: int) -> bool:
    """Does this process hold the lock? Not when it started after the lock was written: Windows gives a dead
    update's number to another program (2026-11-23: an Edge window was taken for a running update)."""
    if not pid_alive(pid):
        return False
    began = started_at(pid)
    return began is None or began <= LOCK.stat().st_mtime + 2


def take_lock() -> None:
    """One update at a time: two would overwrite each other's figures and backups."""
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        try:
            fd = os.open(LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                pid = int(LOCK.read_text().strip() or 0)
            except (OSError, ValueError):
                pid = 0
            if holds_lock(pid):
                raise UpdateStopped(f"another update is running (process {pid}); if it is not, delete {LOCK}")
            log.warning("lock left by an update that stopped (process %s): taken over", pid)
            LOCK.unlink(missing_ok=True)
            continue
        with os.fdopen(fd, "w") as fh:
            fh.write(str(os.getpid()))
        return
    raise UpdateStopped(f"could not take {LOCK}")


def release_lock() -> None:
    try:
        if LOCK.read_text().strip() == str(os.getpid()):
            LOCK.unlink()
    except OSError:
        pass


def _active_eu(path: Path) -> pd.Series:
    if not path.exists():
        return pd.Series(dtype=str)
    u = pd.read_csv(path, dtype=str)
    return u.drop_duplicates("lei").set_index("lei").yf_ticker


def _active_sec(path: Path) -> pd.Series:
    if not path.exists():
        return pd.Series(dtype=str)
    u = pd.read_csv(path, dtype=str)
    u = u[u.excluded.isna() & u.predecessor_of.isna()]
    return u.drop_duplicates("cik").set_index("cik").yf_ticker


def universe_changes(old_eu: pd.Series, new_eu: pd.Series, old_sec: pd.Series, new_sec: pd.Series) -> tuple[list[str], dict]:
    """Joins, leaves and ticker changes by LEI and CIK (never names); and how many left per side."""
    lines, left = [], {}
    for side, old, new in (("European", old_eu, new_eu), ("SEC", old_sec, new_sec)):
        joined = sorted(set(new.index) - set(old.index))
        gone = sorted(set(old.index) - set(new.index))
        moved = sorted(k for k in set(old.index) & set(new.index) if old[k] != new[k])
        left[side] = len(gone)
        lines.append(f"universe, {side}: {len(new)} companies; joined {len(joined)}, left {len(gone)}, ticker changed {len(moved)}")
        lines += [f"  joined {k} {new[k]}" for k in joined[:30]]
        lines += [f"  left {k} {old[k]}" for k in gone[:30]]
        lines += [f"  ticker {k}: {old[k]} -> {new[k]}" for k in moved[:30]]
    return lines, left


def snapshot() -> None:
    """Copies of what a hold restores: the figures, the fingerprints, the rules they were built with (2026-11-22: left
    out, a stopped full rebuild kept the new rules' mark beside the old figures, and the next update skipped the
    rebuild) and the dropped list."""
    BACKUP.mkdir(parents=True, exist_ok=True)
    for f in (FIN, build_cache.STORE, build_cache.RULES_STORE, DROPPED):
        (BACKUP / f.name).unlink(missing_ok=True)      # a file that did not exist must not come back from an old copy
        if f.exists():
            shutil.copy2(f, BACKUP / f.name)
    BUILDING.write_text("build in progress\n")       # written last: only a complete backup is ever put back


def save_universe() -> None:
    UNI_BACKUP.mkdir(parents=True, exist_ok=True)
    for f in UNIVERSE_FILES:
        (UNI_BACKUP / f.name).unlink(missing_ok=True)
        if f.exists():
            shutil.copy2(f, UNI_BACKUP / f.name)
    UNI_CHANGING.write_text("company list not accepted yet\n")


def restore_universe() -> None:
    for f in UNIVERSE_FILES:
        b = UNI_BACKUP / f.name
        if b.exists():
            shutil.copy2(b, f)
        else:
            f.unlink(missing_ok=True)
    UNI_CHANGING.unlink(missing_ok=True)


def recover() -> list[str]:
    """An update killed half-way: put back what it changed before anything else runs."""
    out = []
    if UNI_CHANGING.exists():
        restore_universe()
        out.append("the last update stopped while changing the company list: the list before it was put back")
    if BUILDING.exists():
        restore()
        out.append("the last update stopped during its build: its figures and fingerprints were put back")
    return out


def restore() -> None:
    """A stopped update undoes its build: otherwise the stored fingerprints would say the rebuilt
    companies are up to date, and the next update would take their unchecked figures."""
    for f in (FIN, build_cache.STORE, build_cache.RULES_STORE, DROPPED):
        b = BACKUP / f.name
        if b.exists():
            shutil.copy2(b, f)
        else:
            f.unlink(missing_ok=True)
    BUILDING.unlink(missing_ok=True)


def _fingerprints(path: Path) -> pd.Series:
    return pd.read_csv(path, dtype=str).set_index("company_id").fingerprint if path.exists() else pd.Series(dtype=str)


def rebuilt_companies(before: pd.Series, after: pd.Series) -> set:
    """Companies the build touched: a new, changed or removed fingerprint."""
    ids = set(before.index) | set(after.index)
    return {c for c in ids if before.get(c) != after.get(c)}


def to_hold(issues: pd.DataFrame, rebuilt: set) -> tuple[set, pd.DataFrame]:
    """D53: rebuilt companies with an error or an unexplained warning. Problems in companies the
    update did not rebuild are returned separately (the checks or the reviews changed, not the
    data: they need a look before anything is published)."""
    bad = issues[(issues.severity == "error") | ((issues.severity == "warning") & issues.explanation.isna())]
    return set(bad.company_id) & rebuilt, bad[~bad.company_id.isin(rebuilt)]


def hold_back(companies: set, fin: pd.DataFrame, old_fin: pd.DataFrame, fp: pd.Series, old_fp: pd.Series,
              dropped: pd.DataFrame | None, old_dropped: pd.DataFrame | None) -> tuple[pd.DataFrame, pd.Series, pd.DataFrame | None]:
    """The held companies back to their state before the update, whole: every year's figures,
    the fingerprint (so the next update rebuilds them again) and their dropped-revenue rows."""
    fin = pd.concat([fin[~fin.company_id.isin(companies)], old_fin[old_fin.company_id.isin(companies)]], ignore_index=True)
    fp = pd.concat([fp[~fp.index.isin(companies)], old_fp[old_fp.index.isin(companies)]])
    if dropped is not None:
        old = old_dropped[old_dropped.company_id.isin(companies)] if old_dropped is not None else dropped.iloc[0:0]
        dropped = pd.concat([dropped[~dropped.company_id.isin(companies)], old], ignore_index=True)
    return fin, fp, dropped


def held_fingerprints(held: set) -> pd.DataFrame:
    """The held companies' input fingerprints as the next update's plan will compute them (on the figures in use, which
    are their figures from before: hold_back put them back), with the shared rules they were built under."""
    from pipeline.build_db import companies_frames
    companies, ids = companies_frames()
    fp = build_cache.fingerprints(companies, ids, pd.read_parquet(FIN), set(held))
    return fp[["company_id", "fingerprint"]].assign(rules=build_cache.rules_fingerprint())


def reuse_held() -> dict:
    """D103: the held companies whose inputs and the shared rules are what they were when they were held: {company:
    fingerprint}. Their fingerprint goes into the store, so the build leaves them alone; their figures from the build
    that held them then stand in for a rebuild (the same inputs give the same figures), and the checks and the hold
    decide again exactly as after a rebuild: a review added since still lets a company in. Before 2026-11-28 every
    update rebuilt all 180 held companies (about 40 of an idle update's 58 minutes)."""
    if not (HELD_FP.exists() and HELD_FIGURES.exists() and build_cache.STORE.exists()):
        return {}
    h = pd.read_csv(HELD_FP, dtype=str)
    if h.empty or set(h.rules) != {build_cache.rules_fingerprint()}:
        return {}
    now = held_fingerprints(set(h.company_id)).set_index("company_id").fingerprint
    same = {c: f for c, f in zip(h.company_id, h.fingerprint) if now.get(c) == f}
    if same:
        store = _fingerprints(build_cache.STORE)
        for c, f in same.items():
            store[c] = f
        write_csv(store.rename("fingerprint").reset_index().sort_values("company_id"), build_cache.STORE, index=False)
    return same


def take_held_figures(reused: dict, fp: pd.Series) -> int:
    """The reused held companies' figures and dropped rows from the build that held them, in place of the old ones the
    build left (only those it did not rebuild after all). Returns how many."""
    keep = {c for c, f in reused.items() if fp.get(c) == f}
    hf = pd.read_parquet(HELD_FIGURES)
    keep &= set(hf.company_id)
    if not keep:
        return 0
    fin = pd.read_parquet(FIN)
    write_parquet(pd.concat([fin[~fin.company_id.isin(keep)], hf[hf.company_id.isin(keep)]], ignore_index=True), FIN, index=False)
    if DROPPED.exists() and HELD_DROPPED.exists():
        d, hd = pd.read_csv(DROPPED, dtype=str), pd.read_csv(HELD_DROPPED, dtype=str)
        write_csv(pd.concat([d[~d.company_id.isin(keep)], hd[hd.company_id.isin(keep)]], ignore_index=True), DROPPED, index=False)
    return len(keep)


def held_report(issues: pd.DataFrame, held: set, fin_new: pd.DataFrame) -> pd.DataFrame:
    """One row per finding of a held company, with the new figure it was found on: a review entry
    records that figure as its checked_value (D52), since the figure is not live yet."""
    bad = issues[issues.company_id.isin(held) & ((issues.severity == "error") | issues.explanation.isna())].copy()
    key = ["company_id", "fiscal_year_end", "metric"]
    v = fin_new.assign(fiscal_year_end=fin_new.fiscal_year_end.astype(str).str[:10]).drop_duplicates(key).set_index(key).value
    bad["new_figure"] = [v.get((c, str(e)[:10], m)) for c, e, m in zip(bad.company_id, bad.fiscal_year_end, bad.metric)]
    return bad[["company_id", "check", "severity", "fiscal_year_end", "metric", "new_figure", "detail"]]


def open_counts() -> tuple[int, int]:
    i = pd.read_csv(ISSUES, dtype=str)
    return int((i.severity == "error").sum()), int(((i.severity == "warning") & i.explanation.isna()).sum())


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Bring the database up to date (D51-D53)")
    ap.add_argument("--no-fetch", action="store_true", help="skip downloads; use the data already on disk")
    ap.add_argument("--allow-full", action="store_true", help="allow a full rebuild (about 2 h) when the shared rules changed")
    ap.add_argument("--universe", action="store_true", help="rebuild the company list first (D35, D55)")
    ap.add_argument("--accept-universe", action="store_true", help="with --universe: accept many companies leaving at once")
    args = ap.parse_args(argv)
    if args.universe and args.no_fetch:
        ap.error("--universe downloads the company lists: it cannot run with --no-fetch")
    logs.setup()
    try:
        take_lock()
    except UpdateStopped as x:
        print(f"\nUPDATE NOT STARTED: {x}")
        return 1
    t0, lines, built, uni_saved = time.time(), [], False, False
    stamp, extremes_ok = time.strftime("%Y-%m-%d_%H%M"), False
    try:
        lines += recover()
        BACKUP.mkdir(parents=True, exist_ok=True)
        MANIFEST_BEFORE.unlink(missing_ok=True)
        if paths.ESEF_MANIFEST.exists():               # for the report folder: which European reports are new
            shutil.copy2(paths.ESEF_MANIFEST, MANIFEST_BEFORE)
        # checked before any download: a refused run should refuse at once, not after an hour
        rules_ok = build_cache.RULES_STORE.exists() and build_cache.RULES_STORE.read_text().strip() == build_cache.rules_fingerprint()
        if not rules_ok and not args.allow_full:
            raise UpdateStopped("the shared rules changed (build code, metric map, definitions or sector table): "
                                "a full rebuild is needed, about 2 h. Run again with --allow-full")
        # files a crash left damaged: removed so the downloads below bring them back (only checked without them)
        run(*VERIFY, *([] if args.no_fetch else ["--repair"]))
        if args.universe:
            save_universe()
            uni_saved = True
            old_eu, old_sec = _active_eu(paths.UNIVERSE), _active_sec(paths.SEC_UNIVERSE)
            for step in UNIVERSE_STEPS:
                run(*step)
            ch, left = universe_changes(old_eu, _active_eu(paths.UNIVERSE), old_sec, _active_sec(paths.SEC_UNIVERSE))
            lines += ch
            over = {k: v for k, v in left.items() if v > MAX_LEFT[k]}
            if over and not args.accept_universe:
                raise UpdateStopped(f"{over} companies would leave the universe at once (limits {MAX_LEFT}): an incomplete "
                                    "answer from a source? The old company list is back; check, then run with --accept-universe")
            uni_saved = False                          # accepted: the new list stays
            UNI_CHANGING.unlink(missing_ok=True)
        if not args.no_fetch:
            for step in FETCH_STEPS:
                run(*step)
                if args.universe and step == FETCH_STEPS[0]:
                    run(*SECOND_PASS)
            run(*VERIFY)                               # every file the build reads is whole, or the update stops here
        snapshot()
        old_fp = _fingerprints(BACKUP / build_cache.STORE.name)
        built = True
        reused = reuse_held()                          # after the snapshot: a stop puts the store back as it was
        run("pipeline.build_financials", "--changed")
        fp = _fingerprints(build_cache.STORE)
        n_reused = take_held_figures(reused, fp) if reused else 0
        rebuilt = rebuilt_companies(old_fp, fp)
        lines.append(f"companies rebuilt: {len(rebuilt)}")
        if n_reused:
            lines.append(f"held companies not built again (inputs unchanged since held, D103): {n_reused}")

        run("pipeline.check_financials")
        held, elsewhere = to_hold(pd.read_csv(ISSUES, dtype=str), rebuilt)
        if len(elsewhere):
            raise UpdateStopped(f"{elsewhere.company_id.nunique()} companies the update did not rebuild have errors or open "
                                f"warnings: the checks or reviews changed. See {ISSUES}")
        if held:
            fin_new = pd.read_parquet(FIN)
            old_fin = pd.read_parquet(BACKUP / FIN.name)
            old_dropped = pd.read_csv(BACKUP / DROPPED.name, dtype=str) if (BACKUP / DROPPED.name).exists() else None
            report = held_report(pd.read_csv(ISSUES, dtype=str), held, fin_new)
            write_csv(report, HELD, index=False)
            write_parquet(fin_new[fin_new.company_id.isin(held)], HELD_FIGURES, index=False)
            new_dropped = pd.read_csv(DROPPED, dtype=str) if DROPPED.exists() else None
            if new_dropped is not None:
                write_csv(new_dropped[new_dropped.company_id.isin(held)], HELD_DROPPED, index=False)
            fin, fp2, dropped = hold_back(held, fin_new, old_fin, fp, old_fp, new_dropped, old_dropped)
            write_parquet(fin, FIN, index=False)
            write_csv(fp2.rename("fingerprint").reset_index().sort_values("company_id"), build_cache.STORE, index=False)
            if dropped is not None:
                write_csv(dropped, DROPPED, index=False)
            write_csv(held_fingerprints(held), HELD_FP, index=False)   # on the figures put back, as the next plan sees them
            lines.append(f"companies held back for review (D53): {len(held)} -> {HELD}")
            lines += [f"  {c}: " + "; ".join(f"{r.check} {r.metric} {str(r.fiscal_year_end)[:10]}"
                                              for r in report[report.company_id == c].head(3).itertuples())
                      for c in sorted(held)]
            run("pipeline.check_financials", "--put-back", str(HELD))
            e, o = open_counts()
            if e or o:
                raise UpdateStopped(f"after holding back, the checks still show {e} errors and {o} open warnings: the figures from before the update fail too, so the checks or the reviews changed. See {ISSUES}")
        else:
            for f in (HELD, HELD_FIGURES, HELD_FP, HELD_DROPPED):
                f.unlink(missing_ok=True)
            lines.append("companies held back: 0")

        run("pipeline.build_db")
        BUILDING.unlink(missing_ok=True)       # the build is published: nothing to put back any more
        fin = pd.read_parquet(FIN, columns=["company_id"])
        e, o = open_counts()
        lines.append(f"database: {len(fin):,} figures, {fin.company_id.nunique():,} companies; errors {e}, open warnings {o}")
        status = 0
        try:                                   # the agent's database (D66), from the one just published
            run(*SERVING)
            lines.append("serving database: rebuilt")
        except UpdateStopped as x:
            lines.append(f"SERVING DATABASE NOT REBUILT: {x}; the app keeps the previous one")
            status = 1
        try:                                   # a two-minute read; the database is already published, so never a stop
            run(*EXTREMES)
            extremes_ok = True
            lines.append(f"extremes to read: {EXTREMES_FILE}")
        except Exception as x:
            lines.append(f"extremes list not written: {x}")
    except BaseException as x:             # any failure, expected or not, and Ctrl+C: nothing half-done is kept
        if uni_saved:                      # the company list as before this update
            restore_universe()
        if built:
            restore()
        lines.append(f"STOPPED: {x}. The database in use was not changed" + ("; the figures were put back as before the update." if built else "."))
        status = 1
    lines.append(f"time: {(time.time() - t0) / 60:.1f} min")
    lines.append(f"report folder: {update_report.ROOT / stamp}")
    SUMMARY.parent.mkdir(parents=True, exist_ok=True)
    write_text(SUMMARY, "\n".join(lines) + "\n", encoding="utf-8")
    try:                                       # this update's own folder (owner, 2026-11-18): never a stop
        update_report.write_folder(stamp, SUMMARY, HELD, EXTREMES_FILE, BACKUP / FIN.name if built else None, FIN,
                                   MANIFEST_BEFORE, paths.ESEF_MANIFEST, extremes_ok)
    except Exception as x:
        lines.append(f"report folder not written: {x}")
    print("\n".join(["", "UPDATE SUMMARY", *lines]))
    release_lock()
    return status


if __name__ == "__main__":
    sys.exit(main())
