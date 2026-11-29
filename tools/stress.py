"""Stress test of pipeline.update on a full copy of the repo and data (never the real one).

  robocopy <repo> <sandbox> /E /COPY:DAT /DCOPY:T /XD .venv __pycache__ .pytest_cache   (keeps file times:
                                                                                          the fingerprints use them)
  python tools/stress.py <sandbox> <scenario>

Scenarios (each prints PASS or FAIL with the reason; exit code 1 on FAIL):
  idle     nothing new: two updates without downloads change nothing (figures, fingerprints, database)
  kill     an update killed during the build, the checks and the database build: the next one recovers,
           and ends with exactly the figures of an update that was never killed
  lock     a second update started while one runs is refused, and the first one finishes
  badfig   a figure planted 1000x too large in one company's newest report: that company is held
           back whole (D53), the others are updated
  corrupt  a fact file cut in half: the update stops cleanly, nothing is published
  network  no network at all: the update stops cleanly, in minutes, the database untouched
The real update with downloads is run by hand in the sandbox:  python -m pipeline.update
"""

import hashlib
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import duckdb
import pandas as pd

FIN = Path("data/processed/financials.parquet")
FP = Path("data/processed/build_fingerprints.csv")
DB = Path("data/finance.duckdb")
SUMMARY = Path("data/checks/update_summary.txt")
MANIFEST = Path("data/processed/esef_manifest.csv")


def h(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()[:16] if p.exists() else "missing"


def db_counts() -> dict:
    con = duckdb.connect(str(DB), read_only=True)
    names = [r[0] for r in con.execute("select table_name from information_schema.tables where table_schema='main' "
                                       "and table_type='BASE TABLE'").fetchall()]
    out = {n: con.execute(f'select count(*) from "{n}"').fetchone()[0] for n in sorted(names)}
    con.close()
    return out


def state() -> dict:
    return {"financials": h(FIN), "fingerprints": h(FP), "db": db_counts()}


def env(**extra) -> dict:
    e = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONPATH=".")
    e.update(extra)
    return e


def update(*args, timeout=None, **extra) -> tuple[int, str]:
    r = subprocess.run([sys.executable, "-m", "pipeline.update", *args], stdin=subprocess.DEVNULL, capture_output=True,
                       text=True, encoding="utf-8", errors="replace", env=env(**extra), timeout=timeout)
    return r.returncode, r.stdout + r.stderr


def summary() -> str:
    return SUMMARY.read_text(encoding="utf-8") if SUMMARY.exists() else ""


HELD = Path("data/checks/update_held.csv")


def counts(s: str) -> tuple[int, int]:
    """(companies rebuilt, companies held back) from an update's summary. Held companies are rebuilt by every update
    (a new review or fix may let them in: D53), so 'nothing new' is rebuilt == held, not rebuilt == 0
    (2026-11-28: 180 small SEC filers held since D99 made the old expectation fail)."""
    def num(prefix):
        line = next((ln for ln in s.splitlines() if ln.startswith(prefix)), "")
        m = re.search(r"(\d[\d,]*)\s*(?:->|$)", line.split(":", 1)[-1]) if line else None
        return int(m.group(1).replace(",", "")) if m else 0
    return num("companies rebuilt"), num("companies held back")


def held_ids() -> set:
    """The companies the last update held back (its report)."""
    return set(pd.read_csv(HELD, dtype=str).company_id) if HELD.exists() and HELD.stat().st_size else set()


def published(s: str) -> int:
    """Companies rebuilt and published (not held back)."""
    rebuilt, held = counts(s)
    return rebuilt - held


def touch_companies(n: int) -> list[str]:
    """Make n ESEF companies 'changed' without changing a value: a new modified time on their newest
    fact file (the fingerprint reads size and time). Returns their LEIs."""
    m = pd.read_csv(MANIFEST, dtype=str)
    m = m[(m.status == "ok") & (m.annual_check == "annual")].sort_values("period_end")
    picks = m.drop_duplicates("lei", keep="last").sample(n, random_state=11)
    now = time.time()
    for f in picks.file:
        os.utime(f, (now, now))
    return picks.lei.tolist()


def kill_tree(pid: int) -> None:
    subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True) if sys.platform == "win32" \
        else os.killpg(os.getpgid(pid), 9)


def running(module: str) -> bool:
    """Is a python process running this pipeline module? (Windows: from the process list.)"""
    r = subprocess.run(["powershell", "-NoProfile", "-Command",
                        "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | ForEach-Object { $_.CommandLine }"],
                       capture_output=True, text=True)
    return any(f"-m {module}" in line for line in r.stdout.splitlines())


def result(ok: bool, why: str) -> int:
    print(("PASS  " if ok else "FAIL  ") + why)
    return 0 if ok else 1


# ---- scenarios

def idle() -> int:
    """The first update may refresh data_issues (the database of 2026-11-17 was built before the
    source checks were rerun); everything else must stay, and the second update must change nothing."""
    before = state()
    runs, held = [], []
    for i in (1, 2):
        code, out = update("--no-fetch")
        if code != 0 or published(summary()) != 0:
            return result(False, f"run {i}: exit {code}; published {published(summary())}\n{summary()}")
        runs.append(state())
        held.append(held_ids())
    if held[0] != held[1]:
        return result(False, f"the held companies changed between two idle updates: {sorted(held[0] ^ held[1])[:10]}")

    def strip(s):
        return {**s, "db": {k: v for k, v in s["db"].items() if k != "data_issues"}}
    ok = strip(before) == strip(runs[0]) and runs[0] == runs[1]
    return result(ok, f"two idle updates: figures, fingerprints, database row counts unchanged; second run = first\n"
                      f"before {before}\nrun 1  {runs[0]}\nrun 2  {runs[1]}")


def kill() -> int:
    leis = touch_companies(40)
    print(f"40 companies marked changed: {leis[:5]} ...")
    for phase in ("pipeline.build_financials", "pipeline.check_financials", "pipeline.build_db"):
        before = state()
        p = subprocess.Popen([sys.executable, "-m", "pipeline.update", "--no-fetch"], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env())
        t = time.time()
        while not running(phase):
            # 2 h: an update now runs the checks twice (again after holding companies back), about 30 min each on the
            # 4 GB laptop; the old 1 h let the third phase time out with the update still working (2026-11-29)
            if p.poll() is not None or time.time() - t > 7200:
                return result(False, f"{phase} never started (update exit {p.returncode})")
            time.sleep(2)
        time.sleep(20)                                   # well inside the step
        kill_tree(p.pid)
        p.wait()
        time.sleep(3)
        try:
            db_ok = db_counts() == before["db"]          # the database in use: whole and unchanged
        except Exception as e:
            return result(False, f"killed during {phase}: the database cannot be read: {e}")
        if not db_ok:
            return result(False, f"killed during {phase}: the database changed")
        print(f"killed during {phase}: database whole and unchanged")
    code, out = update("--no-fetch")
    s = summary()
    if code != 0:
        return result(False, f"the update after the kills failed: exit {code}\n{s}")
    if "stopped during its build" not in s:
        return result(False, f"no recovery reported\n{s}")
    rebuilt = next((ln for ln in s.splitlines() if ln.startswith("companies rebuilt")), "")
    code2, _ = update("--no-fetch")
    again = summary()
    ok = code2 == 0 and published(again) == 0
    from_tool = subprocess.run([sys.executable, "tools/regression.py", "compare"], capture_output=True, text=True, env=env())
    same = "RESULT: identical" in from_tool.stdout
    return result(ok and same, f"recovered after 3 kills ({rebuilt}); next update rebuilt nothing: {ok}; "
                               f"figures equal to the frozen reference: {same}\n{from_tool.stdout[-600:]}")


def lock() -> int:
    touch_companies(10)
    p = subprocess.Popen([sys.executable, "-m", "pipeline.update", "--no-fetch"], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env())
    t = time.time()
    while not Path("data/update.lock").exists():
        if time.time() - t > 120:
            return result(False, "the first update never took the lock")
        time.sleep(1)
    time.sleep(5)
    code, out = update("--no-fetch")
    refused = code == 1 and "UPDATE NOT STARTED: another update is running" in out
    p.wait()
    first_ok = p.returncode == 0 and published(summary()) == 10
    return result(refused and first_ok and not Path("data/update.lock").exists(),
                  f"second refused: {refused}; first finished with 10 rebuilt: {first_ok}; lock released\n{out[-300:]}")


def badfig() -> int:
    m = pd.read_csv(MANIFEST, dtype=str)
    a = m[(m.status == "ok") & (m.annual_check == "annual") & m.yf_ticker.notna()]
    last = a.sort_values("period_end").drop_duplicates("lei", keep="last")
    fin = pd.read_parquet(FIN, columns=["company_id", "metric", "fiscal_year_end"])
    for r in last.sample(frac=1, random_state=5).itertuples():
        f = pd.read_parquet(r.file)
        rev = (f.concept == "ifrs-full:Revenue") & (f.dimensions.fillna("") == "") & (pd.to_datetime(f.end).astype(str) == r.period_end)
        if rev.sum() and (fin.company_id == f"LEI:{r.lei}").any():
            break
    else:
        return result(False, "no company to plant a figure in")
    print(f"planting Revenue x1000 in {r.yf_ticker} ({r.lei}) {r.period_end}: {r.file}")
    old_fin = pd.read_parquet(FIN)
    orig, st = Path(r.file).read_bytes(), os.stat(r.file)
    f.loc[rev, "value"] = f.loc[rev, "value"].astype(float) * 1000
    f.to_parquet(r.file, index=False)
    code, out = update("--no-fetch")
    s = summary()
    Path(r.file).write_bytes(orig)                       # put back, with its time: the held company matches again
    os.utime(r.file, ns=(st.st_atime_ns, st.st_mtime_ns))
    held = f"LEI:{r.lei}" in s and "held back for review" in s
    new_fin = pd.read_parquet(FIN)
    cid = f"LEI:{r.lei}"
    same_company = new_fin[new_fin.company_id == cid].sort_values(["fiscal_year_end", "metric"]).reset_index(drop=True) \
        .equals(old_fin[old_fin.company_id == cid].sort_values(["fiscal_year_end", "metric"]).reset_index(drop=True))
    return result(code == 0 and held and same_company,
                  f"exit {code}; held back: {held}; its published figures unchanged: {same_company}\n{s[-1500:]}")


def corrupt() -> int:
    before = state()
    m = pd.read_csv(MANIFEST, dtype=str)
    f = Path(m[(m.status == "ok") & (m.annual_check == "annual")].file.iloc[100])
    b, st = f.read_bytes(), os.stat(f)
    f.write_bytes(b[: len(b) // 2])
    print(f"cut in half: {f}")
    code, out = update("--no-fetch")
    s = summary()
    after = state()
    f.write_bytes(b)                                     # put it back, with its time, for the next scenarios
    os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))
    ok = code == 1 and "STOPPED" in s and after["db"] == before["db"] and after["financials"] == before["financials"]
    return result(ok, f"exit {code}; database and figures unchanged: {after == before}\n{s[-800:]}")


def network() -> int:
    before = state()
    t = time.time()
    try:
        code, out = update(timeout=1800, HTTPS_PROXY="http://127.0.0.1:9", HTTP_PROXY="http://127.0.0.1:9")
    except subprocess.TimeoutExpired:
        return result(False, "with no network the update was still running after 30 minutes")
    took = (time.time() - t) / 60
    s = summary()
    ok = code == 1 and "STOPPED" in s and state() == before
    return result(ok, f"exit {code} after {took:.1f} min; database and figures unchanged: {state() == before}\n{s[-800:]}")


SCENARIOS = {"idle": idle, "kill": kill, "lock": lock, "badfig": badfig, "corrupt": corrupt, "network": network}


def main() -> int:
    if len(sys.argv) != 3 or sys.argv[2] not in SCENARIOS:
        print(__doc__)
        return 2
    sandbox = Path(sys.argv[1]).resolve()
    if sandbox == Path(__file__).resolve().parents[1]:
        print("refused: this is the real repo; give the sandbox copy")
        return 2
    os.chdir(sandbox)
    return SCENARIOS[sys.argv[2]]()


if __name__ == "__main__":
    sys.exit(main())
