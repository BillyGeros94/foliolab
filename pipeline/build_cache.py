"""Which companies an update must rebuild (D51).

A company's figures depend only on its own inputs and on the shared rules. Each build stores a
fingerprint (a hash) of both; the next update rebuilds only the companies whose fingerprint
changed, and everything when the shared rules changed.

A company's inputs, as the build reads them:
- its ESEF reports: the manifest rows of its LEIs and each report's fact file (size, modified time;
  a report's file is written once);
- its SEC facts: the annual-report rows of its CIKs' files. Not the file itself: extract_sec
  rewrites every file on each download, and quarterly facts are not read;
- its Yahoo data the build uses: industry, financial currency, yearly income and balance lines,
  splits (with reference/missing_splits.csv), and the share count up to its last fiscal year
  (shares_in_year reads 15 days past a year end; later counts change nothing);
- its ticker and sector group, and its rows in the reviewed reference files (value fixes, map
  overrides, dimension defaults, zero-length flows, printed EPS).

The shared rules: the build code (build_financials and its parts in pipeline/financials/, esef_dims,
companies, paths), the metric map, the
metric definitions, the sector revenue table, and the pandas version.
"""

import hashlib
import json
from pathlib import Path

import pandas as pd

from pipeline import logs, paths
from pipeline.hints import DateLike
from pipeline.safe_write import write_csv, write_text

STORE = paths.FINGERPRINTS
RULES_STORE = paths.FINGERPRINT_RULES
RULE_FILES = [Path("pipeline/build_financials.py"), *sorted(Path("pipeline/financials").glob("*.py")),
              Path("pipeline/esef_dims.py"), Path("pipeline/companies.py"), Path("pipeline/paths.py"),
              Path("pipeline/sec_forms.py"), Path("pipeline/yahoo_files.py"),
              paths.METRIC_MAP, paths.METRIC_DEFINITIONS, paths.SECTOR_REVENUE]
SHARES_MARGIN = pd.Timedelta(days=60)     # wider than the 15 days shares_in_year reads: more rebuilds, never fewer
MEMO = paths.FINGERPRINT_MEMO


class Memo:
    """Each file's hash, remembered with the file's size and modified time: a file not touched
    since is not read again. Only saves time; a touched file is always read and hashed anew."""

    def __init__(self, path: Path = MEMO):
        self.path = path
        try:
            self.d = json.loads(path.read_text()) if path.exists() else {}
        except ValueError:
            self.d = {}
        self.used: dict = {}

    def get(self, p: Path, extra, compute) -> str:
        if not p.exists():
            return _h(str(p), "missing")
        st = p.stat()
        k = _h(Path(p).as_posix(), st.st_size, st.st_mtime_ns, extra)   # D106: the same key on Windows and Linux
        v = self.d.get(k) or compute()
        self.used[k] = v
        return v

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        write_text(self.path, json.dumps(self.used))       # only entries for current files: no growth


def _h(*parts) -> str:
    x = hashlib.sha256()
    for p in parts:
        x.update(p if isinstance(p, bytes) else json.dumps(p, sort_keys=True, default=str).encode())
        x.update(b"\x00")
    return x.hexdigest()


def _frame_hash(df: pd.DataFrame) -> str:
    if df is None or df.empty:
        return _h("empty")
    return _h(list(df.columns), pd.util.hash_pandas_object(df.astype(str), index=False).to_numpy().tobytes())


def rules_fingerprint() -> str:
    """The shared rules: a change here means every company's figures may change (full rebuild)."""
    return _h(pd.__version__, *[f.read_bytes() if f.exists() else b"missing" for f in RULE_FILES])


def _rows_by(df: pd.DataFrame, key) -> dict:
    """key value -> the rows (as lists of strings, columns first) of a small table, grouped once:
    a pandas filter per company would cost more than all the hashing."""
    if df is None or df.empty:
        return {}
    df = df.astype(str)
    keys = key(df) if callable(key) else df[key]
    out: dict = {}
    for k, row in zip(keys, df.itertuples(index=False, name=None)):
        out.setdefault(k, [list(df.columns)]).append(list(row))
    return out


class Inputs:
    """The per-company inputs, loaded and grouped once for all companies."""

    def __init__(self, ids: pd.DataFrame):
        from pipeline.build_financials import (_FIXES, _MISSING_SPLITS, _OVERRIDES, ESEF_MANIFEST, PRINTED_EPS, ZERO_LENGTH)
        from pipeline.esef_dims import _DEFAULTS
        m = pd.read_csv(ESEF_MANIFEST, dtype=str).sort_values(["lei", "period_end", "fxo_id"])
        self.manifest = _rows_by(m, "lei")
        self.files, self.fxo = {}, {}
        for lei, f, x in zip(m.lei, m.file, m.fxo_id):
            if isinstance(f, str):
                self.files.setdefault(lei, []).append(f)
            if isinstance(x, str):
                self.fxo.setdefault(lei, set()).add(x)
        self.fixes = _rows_by(_FIXES, "company_id")
        self.overrides = _rows_by(_OVERRIDES, "company_id")
        self.dims = _rows_by(_DEFAULTS, "lei")
        self.zero = _rows_by(pd.read_csv(ZERO_LENGTH, dtype=str) if ZERO_LENGTH.exists() else None, "fxo_id")
        self.printed = _rows_by(pd.read_csv(PRINTED_EPS, dtype=str) if PRINTED_EPS.exists() else None,
                                lambda d: d.filing_id.str[:20])
        self.splits = _rows_by(_MISSING_SPLITS, "yf_ticker")
        self.ids: dict = {}
        for c, t, v in zip(ids.company_id, ids.id_type, ids.id_value):
            leis, ciks = self.ids.setdefault(c, ([], []))
            (leis if t == "LEI" else ciks if t == "CIK" else []).append(v)
        for leis, ciks in self.ids.values():
            leis.sort(); ciks.sort()
        self.memo = Memo()
        dm = pd.read_csv(paths.DART_MANIFEST, dtype=str) if paths.DART_MANIFEST.exists() else None
        self.dart_reports = _rows_by(dm.sort_values(["corp_code", "period_end"]) if dm is not None else None, "corp_code")
        self.dart: dict = {}
        for c, t, v in zip(ids.company_id, ids.id_type, ids.id_value):
            if t == "DART":
                self.dart.setdefault(c, []).append(v)
        from pipeline.financials.dart_source import DART_MAP
        self.dart_map = DART_MAP.read_text(encoding="utf-8") if DART_MAP.exists() else ""
        em = pd.read_csv(paths.EDINET_MANIFEST, dtype=str) if paths.EDINET_MANIFEST.exists() else None
        self.edinet_reports = _rows_by(em.sort_values(["edinet_code", "period_end"]) if em is not None else None, "edinet_code")
        self.edinet: dict = {}
        for c, t, v in zip(ids.company_id, ids.id_type, ids.id_value):
            if t == "EDINET":
                self.edinet.setdefault(c, []).append(v)
        from pipeline.financials.edinet_source import EDINET_MAP
        self.edinet_map = EDINET_MAP.read_text(encoding="utf-8") if EDINET_MAP.exists() else ""


def yahoo_part(inp: "Inputs", ticker: str | None) -> str:
    """The parts of Yahoo's company file the build reads."""
    from pipeline.build_db import YAHOO
    from pipeline.yahoo_files import yahoo_file
    if not ticker:
        return _h("none")
    p = yahoo_file(YAHOO, str(ticker))

    def compute():
        y = json.loads(p.read_text(encoding="utf-8"))
        info = y.get("info", {})
        return _h(info.get("industry"), info.get("financialCurrency"), y.get("income", {}), y.get("balance", {}))
    return inp.memo.get(p, "yahoo", compute)


def shares_part(inp: "Inputs", ticker: str | None, last_end: DateLike | None) -> str:
    """Splits (all of them: a later split changes earlier EPS) and the share count up to the last
    fiscal year. The price file is rewritten daily; only its split column is hashed."""
    from pipeline.build_financials import SHARES_DIR, yahoo_shares
    from pipeline.companies import file_stem
    if not ticker:
        return _h("none")
    stem = file_stem(str(ticker))

    def splits():
        d = pd.read_parquet(SHARES_DIR / f"{stem}.parquet", columns=["Stock Splits"])["Stock Splits"].fillna(0)
        d = d[d != 0]
        return _h([(str(i), float(v)) for i, v in d.items()])

    def shares():
        sh = yahoo_shares(ticker)
        sh = sh[sh.index <= pd.Timestamp(last_end) + SHARES_MARGIN] if len(sh) else sh
        return _h([(str(i), float(v)) for i, v in sh.items()])
    has_end = last_end is not None and not pd.isna(last_end)
    return _h(inp.memo.get(SHARES_DIR / f"{stem}.parquet", "splits", splits),
              inp.splits.get(str(ticker), []),
              inp.memo.get(SHARES_DIR / f"{stem}_shares.parquet", str(last_end), shares) if has_end else "")


def sec_part(inp: "Inputs", ciks: list[str]) -> str:
    """The annual-report rows the build reads; the file is rewritten on every SEC download."""
    from pipeline.build_financials import ANNUAL_FORMS, SEC_FACTS
    parts = []
    for c in sorted(ciks):
        p = SEC_FACTS / f"{c}.parquet"

        def compute(p=p):
            f = pd.read_parquet(p, filters=[("form", "in", sorted(ANNUAL_FORMS))])
            return _frame_hash(f.drop(columns=["frame"], errors="ignore"))
        parts.append(_h(c, inp.memo.get(p, "sec_annual", compute)))
    return _h(parts)


def esef_part(inp: Inputs, leis: list[str]) -> str:
    """Its reports' manifest rows, each fact file's size and modified time (a report's file is
    written once), and its rows in the dimension defaults, zero-length flows and printed EPS."""
    files = []
    for f in (f for lei in leis for f in inp.files.get(lei, [])):
        p = Path(f)
        st = p.stat() if p.exists() else None
        files.append((f, st.st_size, st.st_mtime_ns) if st else (f, "missing"))
    fx = sorted(x for lei in leis for x in inp.fxo.get(lei, ()))
    return _h([inp.manifest.get(lei, []) for lei in leis], files,
              [inp.dims.get(lei, []) for lei in leis],
              [inp.zero.get(x, []) for x in fx],
              [inp.printed.get(lei, []) for lei in leis])


def dart_part(inp: Inputs, corps: list[str]) -> str:
    """D90: its reports' manifest rows, each fact file's size and modified time, and the Korean map rows."""
    rows = [r for c in sorted(corps) for r in inp.dart_reports.get(c, [])]
    files = []
    for r in rows[1:]:
        p = Path(r[-1]) if r and r[-1].endswith(".parquet") else None
        if p is not None:                       # D106: paths written with '/', so Windows and Linux agree
            st = p.stat() if p.exists() else None
            files.append((p.as_posix(), st.st_size, st.st_mtime_ns) if st else (p.as_posix(), "missing"))
    return _h(rows, files, inp.dart_map)


def edinet_part(inp: Inputs, codes: list[str]) -> str:
    """D93: its reports' manifest rows, each fact file's size and modified time, and the Japanese map rows."""
    rows = [r for c in sorted(codes) for r in inp.edinet_reports.get(c, [])]
    files = []
    for r in rows[1:]:
        p = Path(r[-1]) if r and r[-1].endswith(".parquet") else None
        if p is not None:                       # D106: paths written with '/', so Windows and Linux agree
            st = p.stat() if p.exists() else None
            files.append((p.as_posix(), st.st_size, st.st_mtime_ns) if st else (p.as_posix(), "missing"))
    return _h(rows, files, inp.edinet_map)


def company_fingerprint(inp: Inputs, cid: str, ticker: str | None, group: str | None,
                        last_end: DateLike | None) -> str:
    """One hash of everything this company's figures are built from (see module docstring)."""
    leis, ciks = inp.ids.get(cid, ([], []))
    return _h(cid, str(ticker), str(group), leis, ciks,
              esef_part(inp, leis) if leis else "",
              sec_part(inp, ciks) if ciks else "",
              yahoo_part(inp, ticker), shares_part(inp, ticker, last_end),
              inp.fixes.get(cid, []), inp.overrides.get(cid, []),
              *([dart_part(inp, inp.dart[cid])] if cid in inp.dart else []),   # other companies' hashes unchanged
              *([edinet_part(inp, inp.edinet[cid])] if cid in inp.edinet else []))


def fingerprints(companies: pd.DataFrame, ids: pd.DataFrame, financials: pd.DataFrame | None,
                 only: set | None = None) -> pd.DataFrame:
    """company_id -> fingerprint for every company (or just `only`). `financials` gives each
    company's last fiscal year (the share-count window); a company without figures has none."""
    from pipeline.build_financials import sector_group
    inp = Inputs(ids)
    last = (financials.assign(e=pd.to_datetime(financials.fiscal_year_end.astype(str).str[:10]))
            .groupby("company_id").e.max() if financials is not None and len(financials) else pd.Series(dtype="datetime64[ns]"))
    rows = []
    for c in companies.itertuples():
        if only is not None and c.company_id not in only:
            continue
        rows.append((c.company_id, company_fingerprint(inp, c.company_id, c.yf_ticker, sector_group(c.sector, c.industry),
                                                       last.get(c.company_id))))
    if only is None:
        inp.memo.save()
    return pd.DataFrame(rows, columns=["company_id", "fingerprint"])


def plan(companies: pd.DataFrame, ids: pd.DataFrame, financials: pd.DataFrame | None) -> dict:
    """What an update must build: {"full": True} when there is no store or the shared rules
    changed; else the companies whose fingerprint changed or that are new ("changed"), and the
    ones that left the universe ("removed")."""
    if not STORE.exists() or not RULES_STORE.exists() or financials is None:
        return {"full": True, "reason": "no stored fingerprints"}
    if RULES_STORE.read_text().strip() != rules_fingerprint():
        return {"full": True, "reason": "the shared rules changed (build code, metric map, definitions or sector table)"}
    changed, removed = changed_inputs(companies, ids, financials)
    return {"full": False, "changed": changed, "removed": removed}


def changed_inputs(companies: pd.DataFrame, ids: pd.DataFrame, financials: pd.DataFrame) -> tuple[set, set]:
    """Companies whose inputs changed since their stored fingerprint, or that are new; and the
    ones that left the universe. Needs a stored fingerprint file."""
    old = pd.read_csv(STORE, dtype=str).set_index("company_id").fingerprint
    now = fingerprints(companies, ids, financials).set_index("company_id").fingerprint
    changed = {c for c, f in now.items() if old.get(c) != f}
    removed = set(old.index) - set(now.index)
    return changed, removed


def save(companies: pd.DataFrame, ids: pd.DataFrame, financials: pd.DataFrame, only: set | None = None,
         removed: set | None = None) -> int:
    """Store fingerprints after a successful build: all companies after a full build, or just the
    rebuilt ones merged into the store. Returns how many were written."""
    new = fingerprints(companies, ids, financials, only)
    if only is not None and STORE.exists():
        old = pd.read_csv(STORE, dtype=str)
        old = old[~old.company_id.isin(set(new.company_id) | (removed or set()) | (only or set()))]
        new = pd.concat([old, new], ignore_index=True)
    STORE.parent.mkdir(parents=True, exist_ok=True)
    write_csv(new.sort_values("company_id"), STORE, index=False)
    if only is None:
        write_text(RULES_STORE, rules_fingerprint())
    return len(new) if only is None else len(only)


def main(argv: list[str] | None = None) -> int:
    """--init: store fingerprints for the current financials without rebuilding them. Only valid
    right after a full build; refused if a rule or reference file is newer than the output."""
    import argparse
    import logging
    from pipeline.build_financials import (ESEF_MANIFEST, MAP_OVERRIDES, MISSING_SPLITS, OUT, PRINTED_EPS,
                                           VALUE_FIXES, ZERO_LENGTH)
    from pipeline.build_db import companies_frames
    from pipeline.esef_dims import DEFAULTS
    logs.setup()
    log = logging.getLogger("build_cache")
    ap = argparse.ArgumentParser(description="Fingerprints of what the financials were built from (D51)")
    ap.add_argument("--init", action="store_true", help="store fingerprints for the current output (after a full build)")
    ap.add_argument("--force", action="store_true",
                    help="with --init: accept files changed after the build (only once a sample rebuild has shown the same figures)")
    args = ap.parse_args(argv)
    if not args.init:
        ap.print_help()
        return 0
    built = OUT.stat().st_mtime
    newer = [str(f) for f in RULE_FILES + [ESEF_MANIFEST, MAP_OVERRIDES, MISSING_SPLITS, PRINTED_EPS, VALUE_FIXES, ZERO_LENGTH, DEFAULTS]
             if f.exists() and f.stat().st_mtime > built]
    if newer and not args.force:
        log.error("refused: changed after the last build, so the output may not match them: %s", newer)
        return 1
    if newer:
        log.warning("accepted although changed after the build (--force): %s", newer)
    companies, ids = companies_frames()
    n = save(companies, ids, pd.read_parquet(OUT))
    log.info("fingerprints stored: %d companies -> %s", n, STORE)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
