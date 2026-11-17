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
  4. db       build_db: the database is replaced only when it is built in full.
  5. summary  printed and written to data/checks/update_summary.txt.

Any failure stops the update before build_db: the database in use stays as it was.
Downloading new reports, prices and rates comes first (to add: refresh options for the
download steps); --no-fetch skips it.

Run from the repo root:  python -m pipeline.update [--no-fetch] [--allow-full]
"""

import argparse
import logging
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pandas as pd

from pipeline import build_cache, logs, paths
from pipeline.safe_write import write_csv, write_parquet, write_text

FIN = paths.FINANCIALS
DROPPED = paths.DERIVED_REVENUE_DROPPED
ISSUES = paths.FINANCIALS_ISSUES
BACKUP = paths.UPDATE_BACKUP
HELD = paths.UPDATE_HELD
HELD_FIGURES = paths.UPDATE_HELD_FIGURES
SUMMARY = paths.UPDATE_SUMMARY
FETCH_STEPS: list[list[str]] = []      # filled in with the download refresh options (next step)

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


def snapshot() -> None:
    """Copies of what a hold restores: the figures, the fingerprints and the dropped list."""
    BACKUP.mkdir(parents=True, exist_ok=True)
    for f in (FIN, build_cache.STORE, DROPPED):
        if f.exists():
            shutil.copy2(f, BACKUP / f.name)


def restore() -> None:
    """A stopped update undoes its build: otherwise the stored fingerprints would say the rebuilt
    companies are up to date, and the next update would take their unchecked figures."""
    for f in (FIN, build_cache.STORE, DROPPED):
        b = BACKUP / f.name
        if b.exists():
            shutil.copy2(b, f)
        else:
            f.unlink(missing_ok=True)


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
    args = ap.parse_args(argv)
    logs.setup()
    t0, lines, built = time.time(), [], False
    try:
        if not args.no_fetch:
            for step in FETCH_STEPS:
                run(*step)
        rules_ok = build_cache.RULES_STORE.exists() and build_cache.RULES_STORE.read_text().strip() == build_cache.rules_fingerprint()
        if not rules_ok and not args.allow_full:
            raise UpdateStopped("the shared rules changed (build code, metric map, definitions or sector table): "
                                "a full rebuild is needed, about 2 h. Run again with --allow-full")
        snapshot()
        old_fp = _fingerprints(BACKUP / build_cache.STORE.name)
        built = True
        run("pipeline.build_financials", "--changed")
        fp = _fingerprints(build_cache.STORE)
        rebuilt = rebuilt_companies(old_fp, fp)
        lines.append(f"companies rebuilt: {len(rebuilt)}")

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
            fin, fp2, dropped = hold_back(held, fin_new, old_fin, fp, old_fp,
                                          pd.read_csv(DROPPED, dtype=str) if DROPPED.exists() else None, old_dropped)
            write_parquet(fin, FIN, index=False)
            write_csv(fp2.rename("fingerprint").reset_index().sort_values("company_id"), build_cache.STORE, index=False)
            if dropped is not None:
                write_csv(dropped, DROPPED, index=False)
            lines.append(f"companies held back for review (D53): {len(held)} -> {HELD}")
            lines += [f"  {c}: " + "; ".join(f"{r.check} {r.metric} {str(r.fiscal_year_end)[:10]}"
                                              for r in report[report.company_id == c].head(3).itertuples())
                      for c in sorted(held)]
            run("pipeline.check_financials")
            e, o = open_counts()
            if e or o:
                raise UpdateStopped(f"after holding back, the checks still show {e} errors and {o} open warnings: the figures from before the update fail too, so the checks or the reviews changed. See {ISSUES}")
        else:
            HELD.unlink(missing_ok=True)
            HELD_FIGURES.unlink(missing_ok=True)
            lines.append("companies held back: 0")

        run("pipeline.build_db")
        fin = pd.read_parquet(FIN, columns=["company_id"])
        e, o = open_counts()
        lines.append(f"database: {len(fin):,} figures, {fin.company_id.nunique():,} companies; errors {e}, open warnings {o}")
        status = 0
    except Exception as x:                 # any failure, expected or not: nothing half-done is kept
        if built:
            restore()
        lines.append(f"STOPPED: {x}. The database in use was not changed" + ("; the figures were put back as before the update." if built else "."))
        status = 1
    lines.append(f"time: {(time.time() - t0) / 60:.1f} min")
    SUMMARY.parent.mkdir(parents=True, exist_ok=True)
    write_text(SUMMARY, "\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(["", "UPDATE SUMMARY", *lines]))
    return status


if __name__ == "__main__":
    sys.exit(main())
