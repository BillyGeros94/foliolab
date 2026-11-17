"""Safety net for refactoring: prove the pipeline's results did not change.

  python tools/regression.py save      store a reference copy of the results (data/regression/)
  python tools/regression.py compare   compare the current results with it, value by value

Compared: every figure (data/processed/financials.parquet, all columns), every check finding
(data/checks/financials_issues.csv), the dropped-revenue list, and the row count of every table
in data/finance.duckdb. Any difference is printed and the exit code is 1.
"""

import shutil
import sys
from pathlib import Path

import duckdb
import pandas as pd

REF = Path("data/regression")
FILES = {"financials": Path("data/processed/financials.parquet"),
         "issues": Path("data/checks/financials_issues.csv"),
         "dropped": Path("data/checks/derived_revenue_dropped.csv")}
DB = Path("data/finance.duckdb")
KEYS = {"financials": ["company_id", "fiscal_year_end", "metric"],
        "issues": ["check", "severity", "company_id", "fiscal_year_end", "metric", "detail"],
        "dropped": ["company_id", "fiscal_year_end", "concept"]}


def load(name: str, path: Path) -> pd.DataFrame:
    d = pd.read_parquet(path) if path.suffix == ".parquet" else pd.read_csv(path, dtype=str, keep_default_na=False)
    d = d.astype(str)
    return d.sort_values([c for c in KEYS[name] if c in d] + [c for c in d.columns if c not in KEYS[name]]).reset_index(drop=True)


def table_counts() -> dict:
    con = duckdb.connect(str(DB), read_only=True)
    names = [r[0] for r in con.execute("select table_name from information_schema.tables where table_schema='main' and table_type='BASE TABLE'").fetchall()]
    return {n: con.execute(f'select count(*) from "{n}"').fetchone()[0] for n in sorted(names)}


def save() -> int:
    REF.mkdir(parents=True, exist_ok=True)
    for name, p in FILES.items():
        shutil.copy2(p, REF / p.name)
    pd.Series(table_counts()).rename("rows").to_csv(REF / "table_counts.csv", index_label="table")
    print(f"reference saved to {REF}")
    return 0


def compare() -> int:
    bad = 0
    for name, p in FILES.items():
        a, b = load(name, REF / p.name), load(name, p)
        if list(a.columns) != list(b.columns):
            print(f"DIFF {name}: columns {list(a.columns)} -> {list(b.columns)}"); bad += 1; continue
        if not a.equals(b):
            m = a.merge(b, how="outer", indicator=True)
            print(f"DIFF {name}: {len(a)} -> {len(b)} rows; only before {int((m._merge == 'left_only').sum())}, "
                  f"only now {int((m._merge == 'right_only').sum())}")
            print(m[m._merge != "both"].head(10).to_string())
            bad += 1
        else:
            print(f"same  {name}: {len(a):,} rows")
    before = pd.read_csv(REF / "table_counts.csv").set_index("table").rows.to_dict()
    now = table_counts()
    diff = {t: (before.get(t), now.get(t)) for t in set(before) | set(now) if before.get(t) != now.get(t)}
    print("same  database table counts" if not diff else f"DIFF database tables: {diff}")
    bad += bool(diff)
    print("RESULT: identical" if not bad else f"RESULT: {bad} differences")
    return 1 if bad else 0


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    sys.exit(save() if cmd == "save" else compare() if cmd == "compare" else print(__doc__) or 2)
