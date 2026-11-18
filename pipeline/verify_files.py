"""Find data files a crash or a power cut left damaged, before the build reads them (stress test 2026-11-17:
a fact file cut in half stopped every update, and the download step skips files it already has, so the
file was never repaired).

Checked: the European fact files in the manifest, the SEC fact files, raw and processed prices, and the
Yahoo company files. A Parquet file must have its footer (a cut file has none); a JSON file must parse.
A file already verified with the same size and modified time is not read again
(data/processed/verified_files.json).

--repair (the update, with downloads): a damaged file is removed, so this same update downloads or
rebuilds it - a European report also loses its manifest rows, so its filing is fetched again; SEC
facts come back from companyfacts.zip, prices from Yahoo, processed prices from the raw ones.
Without --repair (an update with --no-fetch): the damaged files are listed and the step fails: removing
them without downloading again would quietly drop a year from a company's figures.

Run from the repo root:  python -m pipeline.verify_files [--repair]
"""

import argparse
import json
import logging
import sys
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq

from pipeline import logs, paths
from pipeline.safe_write import write_csv, write_text

MANIFEST = paths.ESEF_MANIFEST
FOLDERS = [paths.SEC_FACTS, paths.RAW_PRICES, paths.PRICES, paths.YAHOO_INFO]
MEMO = Path("data/processed/verified_files.json")     # not in paths.py: that file is a build rule (D51)

log = logging.getLogger("verify_files")


def readable(p: Path) -> bool:
    try:
        if p.suffix == ".parquet":
            pq.read_metadata(p)
        else:
            json.loads(p.read_text(encoding="utf-8"))
        return True
    except Exception:
        return False


def files_to_check() -> list[Path]:
    out = []
    if MANIFEST.exists():
        m = pd.read_csv(MANIFEST, dtype=str)
        out += [Path(f) for f in m[(m.status == "ok") & m.file.notna()].file.unique()]
    for d in FOLDERS:
        if d.exists():
            out += sorted(d.glob("*.parquet")) + sorted(d.glob("*.json"))
    return out


def damaged(files: list[Path], memo: dict) -> tuple[list[Path], dict]:
    """The files that cannot be read, and the memo of the readable ones (path -> [size, mtime])."""
    bad, seen = [], {}
    for p in files:
        if not p.exists():
            continue                                    # a missing file is the download step's business
        st = p.stat()
        sig = [st.st_size, st.st_mtime_ns]
        if memo.get(p.as_posix()) == sig or readable(p):
            seen[p.as_posix()] = sig
        else:
            bad.append(p)
    return bad, seen


def repair(bad: list[Path]) -> None:
    """Remove each damaged file; a European report also loses its manifest rows (fetched again)."""
    m = pd.read_csv(MANIFEST, dtype=str) if MANIFEST.exists() else None
    for p in bad:
        if m is not None and m.file.eq(p.as_posix()).any():
            n = int(m.file.eq(p.as_posix()).sum())
            m = m[~m.file.eq(p.as_posix())]
            log.warning("damaged: %s - removed with its %d manifest row(s); the filing is downloaded again", p, n)
        else:
            log.warning("damaged: %s - removed; downloaded or rebuilt again by this update", p)
        p.unlink()
    if m is not None:
        write_csv(m, MANIFEST, index=False)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Find data files left damaged by a crash")
    ap.add_argument("--repair", action="store_true", help="remove damaged files so this update downloads them again")
    args = ap.parse_args(argv)
    logs.setup()
    try:
        memo = json.loads(MEMO.read_text()) if MEMO.exists() else {}
    except ValueError:
        memo = {}
    files = files_to_check()
    bad, seen = damaged(files, memo)
    MEMO.parent.mkdir(parents=True, exist_ok=True)
    write_text(MEMO, json.dumps(seen))
    log.info("%d files checked, %d damaged", len(files), len(bad))
    if not bad:
        return 0
    if args.repair:
        repair(bad)
        return 0
    for p in bad:
        log.error("damaged: %s", p)
    log.error("%d damaged files: run the update with downloads (it removes and downloads them again)", len(bad))
    return 1


if __name__ == "__main__":
    sys.exit(main())
