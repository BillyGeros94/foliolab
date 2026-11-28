"""D53: an update holds back a whole company with an error or an open warning."""
import pandas as pd

from pipeline import update


def test_rebuilt_companies_are_new_changed_or_removed():
    before = pd.Series({"A": "a", "B": "b", "C": "c"})
    after = pd.Series({"A": "a", "B": "b2", "D": "d"})
    assert update.rebuilt_companies(before, after) == {"B", "C", "D"}


def test_only_rebuilt_companies_are_held():
    issues = pd.DataFrame([("jump", "warning", "A", "2025-12-31", "revenue", "x", None),          # open
                           ("eps_scale", "error", "B", "2025-12-31", "eps_basic", "x", None),      # error
                           ("jump", "warning", "C", "2025-12-31", "revenue", "x", "a rule"),      # explained
                           ("jump", "warning", "E", "2025-12-31", "revenue", "x", None)],         # open, not rebuilt
                          columns=["check", "severity", "company_id", "fiscal_year_end", "metric", "detail", "explanation"])
    held, elsewhere = update.to_hold(issues, {"A", "B", "C"})
    assert held == {"A", "B"} and set(elsewhere.company_id) == {"E"}


def test_a_held_company_goes_back_whole():
    old = pd.DataFrame([("A", "2024-12-31", "revenue", 10.0), ("B", "2024-12-31", "revenue", 5.0)],
                       columns=["company_id", "fiscal_year_end", "metric", "value"])
    new = pd.DataFrame([("A", "2024-12-31", "revenue", 11.0), ("A", "2025-12-31", "revenue", 99.0),   # restated + new year
                        ("B", "2024-12-31", "revenue", 5.0), ("B", "2025-12-31", "revenue", 6.0),
                        ("N", "2025-12-31", "revenue", 1.0)],                                        # a new company
                       columns=["company_id", "fiscal_year_end", "metric", "value"])
    fp_old, fp_new = pd.Series({"A": "a", "B": "b"}), pd.Series({"A": "a2", "B": "b2", "N": "n"})
    dr_old = pd.DataFrame({"company_id": ["A"], "value": ["1"]})
    dr_new = pd.DataFrame({"company_id": ["A", "B"], "value": ["2", "3"]})
    fin, fp, dr = update.hold_back({"A", "N"}, new, old, fp_new, fp_old, dr_new, dr_old)
    a = fin[fin.company_id == "A"]
    assert a.value.tolist() == [10.0] and "N" not in set(fin.company_id)             # A as before; N left out
    assert fin[fin.company_id == "B"].value.tolist() == [5.0, 6.0]                    # B updated
    assert fp.to_dict() == {"A": "a", "B": "b2"}                                     # A and N rebuilt next time
    assert sorted(dr.value) == ["1", "3"]


def test_held_report_gives_the_new_figure():
    issues = pd.DataFrame([("jump", "warning", "A", "2025-12-31", "revenue", "x", None)],
                          columns=["check", "severity", "company_id", "fiscal_year_end", "metric", "detail", "explanation"])
    new = pd.DataFrame([("A", "2025-12-31", "revenue", 99.0)], columns=["company_id", "fiscal_year_end", "metric", "value"])
    r = update.held_report(issues, {"A"}, new)
    assert r.new_figure.tolist() == [99.0]


# ---- the run itself: every step recorded instead of run, every file in a temporary folder

import os  # noqa: E402
import time  # noqa: E402

import pytest  # noqa: E402

from pipeline import build_cache  # noqa: E402


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    """update.main with steps recorded (not run) and all its files under tmp_path."""
    b = tmp_path / "backup"
    files = {"FIN": tmp_path / "financials.parquet", "DROPPED": tmp_path / "dropped.csv", "ISSUES": tmp_path / "issues.csv",
             "SUMMARY": tmp_path / "summary.txt", "HELD": tmp_path / "held.csv", "HELD_FIGURES": tmp_path / "held.parquet",
             "HELD_FP": tmp_path / "held_fingerprints.csv", "HELD_DROPPED": tmp_path / "held_dropped.csv",
             "BACKUP": b, "BUILDING": b / "IN_PROGRESS", "UNI_BACKUP": b / "universe", "UNI_CHANGING": b / "universe" / "IN_PROGRESS",
             "LOCK": tmp_path / "update.lock", "MANIFEST_BEFORE": b / "esef_manifest_before.csv"}
    for k, v in files.items():
        monkeypatch.setattr(update, k, v)
    eu, sec = tmp_path / "universe.csv", tmp_path / "sec_universe.csv"
    monkeypatch.setattr(update, "UNIVERSE_FILES", [eu, tmp_path / "candidates.csv", sec])
    monkeypatch.setattr(update.paths, "UNIVERSE", eu)
    monkeypatch.setattr(update.paths, "SEC_UNIVERSE", sec)
    monkeypatch.setattr(update.paths, "ESEF_MANIFEST", tmp_path / "esef_manifest.csv")      # never the real data
    monkeypatch.setattr(update.update_report, "ROOT", tmp_path / "updates")
    monkeypatch.setattr(update, "EXTREMES_FILE", tmp_path / "extremes.txt")
    monkeypatch.setattr(build_cache, "STORE", tmp_path / "fingerprints.csv")
    monkeypatch.setattr(build_cache, "RULES_STORE", tmp_path / "rules.txt")
    monkeypatch.setattr(build_cache, "rules_fingerprint", lambda: "R1")
    (tmp_path / "rules.txt").write_text("R1")
    monkeypatch.setattr(update.logs, "setup", lambda: None)
    # the held companies' input fingerprints: from the stored ones here (never the real company list)
    monkeypatch.setattr(update, "held_fingerprints", lambda held: pd.DataFrame(
        {"company_id": sorted(held), "fingerprint": [f"in:{c}" for c in sorted(held)], "rules": "R1"}))
    calls, actions = [], {}

    def run(module, *args):
        calls.append([module, *args])
        a = actions.get(module)
        if a is not None:
            a()

    monkeypatch.setattr(update, "run", run)

    class S:
        pass
    s = S()
    s.tmp, s.calls, s.actions, s.files, s.eu, s.sec = tmp_path, calls, actions, files, eu, sec
    s.summary = lambda: files["SUMMARY"].read_text(encoding="utf-8")
    return s


def stop(msg="failed"):
    def f():
        raise update.UpdateStopped(msg)
    return f


def test_a_held_company_with_unchanged_inputs_is_not_built_again(sandbox, monkeypatch):
    """D103: A was held with inputs 'in:A'; the store still has its published fingerprint 'old'. Unchanged inputs: the
    store gets 'in:A' (the build skips A) and A's held figures stand in for a rebuild. Changed inputs, or new shared
    rules: built again as before."""
    f = sandbox.files
    pd.DataFrame({"company_id": ["A", "B"], "fingerprint": ["old", "fb"]}).to_csv(build_cache.STORE, index=False)
    pd.DataFrame({"company_id": ["A"], "fingerprint": ["in:A"], "rules": ["R1"]}).to_csv(f["HELD_FP"], index=False)
    fig = lambda cid, v: pd.DataFrame({"company_id": [cid], "fiscal_year_end": ["2024-12-31"], "metric": ["revenue"], "value": [v]})
    fig("A", 999.0).to_parquet(f["HELD_FIGURES"], index=False)
    pd.concat([fig("A", 1.0), fig("B", 2.0)]).to_parquet(f["FIN"], index=False)
    assert update.reuse_held() == {"A": "in:A"}
    assert update._fingerprints(build_cache.STORE).to_dict() == {"A": "in:A", "B": "fb"}
    assert update.take_held_figures({"A": "in:A"}, update._fingerprints(build_cache.STORE)) == 1
    got = pd.read_parquet(f["FIN"]).set_index("company_id").value.to_dict()
    assert got == {"A": 999.0, "B": 2.0}                                    # the held build's figure, B untouched
    # the build rebuilt A after all (its fingerprint is not the held one): its new figures stay
    pd.concat([fig("A", 5.0), fig("B", 2.0)]).to_parquet(f["FIN"], index=False)
    assert update.take_held_figures({"A": "in:A"}, pd.Series({"A": "in:A2", "B": "fb"})) == 0
    assert pd.read_parquet(f["FIN"]).set_index("company_id").value["A"] == 5.0
    # inputs changed since A was held: nothing reused
    pd.DataFrame({"company_id": ["A", "B"], "fingerprint": ["old", "fb"]}).to_csv(build_cache.STORE, index=False)
    monkeypatch.setattr(update, "held_fingerprints", lambda held: pd.DataFrame(
        {"company_id": ["A"], "fingerprint": ["in:A-changed"], "rules": "R1"}))
    assert update.reuse_held() == {} and update._fingerprints(build_cache.STORE)["A"] == "old"
    # the shared rules changed since: nothing reused
    pd.DataFrame({"company_id": ["A"], "fingerprint": ["in:A"], "rules": ["R0"]}).to_csv(f["HELD_FP"], index=False)
    assert update.reuse_held() == {}


def test_downloads_run_in_order_before_the_build(sandbox):
    sandbox.actions["pipeline.build_financials"] = stop("pipeline.build_financials failed (exit code 1)")
    assert update.main([]) == 1
    assert sandbox.calls == ([update.VERIFY + ["--repair"]] + update.FETCH_STEPS + [update.VERIFY]
                             + [["pipeline.build_financials", "--changed"]])
    names = [c[0] for c in sandbox.calls]
    assert names.index("pipeline.fetch_yahoo_info") > names.index("pipeline.fetch_prices")
    assert not sandbox.files["BUILDING"].exists() and not sandbox.files["LOCK"].exists()


def test_changed_rules_refuse_before_any_download(sandbox):
    (sandbox.tmp / "rules.txt").write_text("R0")
    assert update.main([]) == 1
    assert sandbox.calls == []
    assert "full rebuild is needed" in sandbox.summary()


def test_no_fetch_goes_straight_to_the_build(sandbox):
    sandbox.actions["pipeline.build_financials"] = stop()
    update.main(["--no-fetch"])
    assert sandbox.calls == [update.VERIFY, ["pipeline.build_financials", "--changed"]]     # check only: no repair


def test_failed_download_stops_before_the_build(sandbox):
    sandbox.actions["pipeline.extract_sec"] = stop("pipeline.extract_sec failed (exit code 1)")
    assert update.main([]) == 1
    assert sandbox.calls[-1] == ["pipeline.extract_sec"]
    assert "STOPPED: pipeline.extract_sec failed" in sandbox.summary()
    assert "database in use was not changed." in sandbox.summary()


def test_failed_build_puts_the_figures_back(sandbox):
    fin = sandbox.files["FIN"]
    fin.write_bytes(b"old figures")

    def bad_build():
        fin.write_bytes(b"new unchecked figures")
        raise update.UpdateStopped("pipeline.check_financials failed")
    sandbox.actions["pipeline.build_financials"] = bad_build
    assert update.main(["--no-fetch"]) == 1
    assert fin.read_bytes() == b"old figures"
    assert not sandbox.files["BUILDING"].exists()


def test_ctrl_c_during_the_build_puts_the_figures_back(sandbox):
    fin = sandbox.files["FIN"]
    fin.write_bytes(b"old figures")

    def interrupted():
        fin.write_bytes(b"half")
        raise KeyboardInterrupt
    sandbox.actions["pipeline.build_financials"] = interrupted
    assert update.main(["--no-fetch"]) == 1
    assert fin.read_bytes() == b"old figures"


def test_a_killed_update_is_undone_by_the_next(sandbox):
    # what a power cut leaves: the backup, the marker, and new unchecked figures and fingerprints
    b = sandbox.files["BACKUP"]
    b.mkdir(parents=True)
    (b / "financials.parquet").write_bytes(b"old figures")
    old_fp, new_fp = b"company_id,fingerprint\nA,old\n", b"company_id,fingerprint\nA,new\n"
    (b / "fingerprints.csv").write_bytes(old_fp)
    (b / "rules.txt").write_text("R1")              # the rules the old figures were built with (in every backup since D89)
    sandbox.files["BUILDING"].write_text("x")
    sandbox.files["FIN"].write_bytes(b"new unchecked figures")
    (sandbox.tmp / "fingerprints.csv").write_bytes(new_fp)
    (sandbox.tmp / "dropped.csv").write_bytes(b"created by the killed build")
    seen = {}

    def look():                                # the state the next update starts its build from
        seen["fin"] = sandbox.files["FIN"].read_bytes()
        seen["fp"] = (sandbox.tmp / "fingerprints.csv").read_bytes()
        seen["dropped"] = (sandbox.tmp / "dropped.csv").exists()
        raise update.UpdateStopped("stop here")
    sandbox.actions["pipeline.build_financials"] = look
    update.main(["--no-fetch"])
    assert seen == {"fin": b"old figures", "fp": old_fp, "dropped": False}
    assert "stopped during its build" in sandbox.summary()


def test_lock_refuses_a_second_update(sandbox):
    sandbox.files["LOCK"].write_text(str(os.getpid()))           # a running process holds it
    assert update.main(["--no-fetch"]) == 1
    assert sandbox.calls == []
    assert not sandbox.files["SUMMARY"].exists()                 # the running update's summary is not touched
    assert sandbox.files["LOCK"].read_text() == str(os.getpid())


def test_lock_left_by_a_crash_is_taken_over_and_released(sandbox):
    sandbox.files["LOCK"].write_text("999999999")                 # no such process
    sandbox.actions["pipeline.build_financials"] = stop()
    update.main(["--no-fetch"])
    assert sandbox.calls == [update.VERIFY, ["pipeline.build_financials", "--changed"]]
    assert not sandbox.files["LOCK"].exists()


def test_pid_alive():
    assert update.pid_alive(os.getpid())
    assert not update.pid_alive(999999999)
    assert not update.pid_alive(0)


def _eu(n, start=0):
    return pd.DataFrame({"lei": [f"L{i}" for i in range(start, start + n)], "yf_ticker": [f"T{i}" for i in range(start, start + n)]})


def _sec(rows):
    return pd.DataFrame(rows, columns=["cik", "yf_ticker", "excluded", "predecessor_of"])


def test_universe_runs_first_and_reports_changes(sandbox):
    _eu(100).to_csv(sandbox.eu, index=False)
    _sec([("1", "A", None, None), ("2", "B", None, None)]).to_csv(sandbox.sec, index=False)

    def new_list():
        e = _eu(100)
        e.loc[0, "yf_ticker"] = "NEW0"                               # ticker change
        pd.concat([e.iloc[:98], _eu(1, 500)]).to_csv(sandbox.eu, index=False)     # 2 left, 1 joined
        _sec([("1", "A", None, None), ("2", "B", "left the S&P 500 (seen 2026-11-17)", None),
              ("3", "C", None, None)]).to_csv(sandbox.sec, index=False)
    sandbox.actions["pipeline.match_universe"] = new_list
    sandbox.actions["pipeline.build_financials"] = stop()
    update.main(["--universe"])
    n = len(update.UNIVERSE_STEPS)
    assert sandbox.calls[0] == update.VERIFY + ["--repair"]
    assert sandbox.calls[1:n + 1] == update.UNIVERSE_STEPS
    assert sandbox.calls[n + 1:n + 3] == [update.FETCH_STEPS[0], update.SECOND_PASS]
    s = sandbox.summary()
    assert "universe, European: 99 companies; joined 1, left 2, ticker changed 1" in s
    assert "universe, SEC: 2 companies; joined 1, left 1, ticker changed 0" in s
    assert "ticker L0: T0 -> NEW0" in s
    assert len(pd.read_csv(sandbox.eu)) == 99                       # accepted: it stays although the build failed later
    assert not sandbox.files["UNI_CHANGING"].exists()


def test_universe_losing_many_companies_is_put_back(sandbox):
    _eu(100).to_csv(sandbox.eu, index=False)
    _sec([("1", "A", None, None)]).to_csv(sandbox.sec, index=False)
    before = sandbox.eu.read_bytes()
    sandbox.actions["pipeline.match_universe"] = lambda: _eu(60).to_csv(sandbox.eu, index=False)     # 40 gone: a bad answer
    assert update.main(["--universe"]) == 1
    assert sandbox.eu.read_bytes() == before
    assert "would leave the universe" in sandbox.summary()
    assert ["pipeline.fetch_esef_universe", "--refresh-due"] not in sandbox.calls     # stopped before any report download
    assert not sandbox.files["UNI_CHANGING"].exists()
    sandbox.calls.clear()
    sandbox.actions["pipeline.build_financials"] = stop()
    update.main(["--universe", "--accept-universe"])
    assert len(pd.read_csv(sandbox.eu)) == 60


def test_killed_while_changing_the_universe_is_put_back(sandbox):
    _eu(10).to_csv(sandbox.eu, index=False)
    update.save_universe()
    _eu(3).to_csv(sandbox.eu, index=False)                          # the kill left a half-made list
    sandbox.actions["pipeline.build_financials"] = stop()
    update.main(["--no-fetch"])
    assert len(pd.read_csv(sandbox.eu)) == 10
    assert "while changing the company list" in sandbox.summary()


def test_universe_cannot_run_without_downloads():
    with pytest.raises(SystemExit):
        update.main(["--universe", "--no-fetch"])


def test_damaged_file_stops_an_update_without_downloads(sandbox):
    sandbox.actions["pipeline.verify_files"] = stop("pipeline.verify_files failed (exit code 1)")
    assert update.main(["--no-fetch"]) == 1
    assert sandbox.calls == [update.VERIFY]                       # nothing built from a damaged file
    assert "STOPPED: pipeline.verify_files failed" in sandbox.summary()


def _clean_run(sandbox):
    """What a successful build leaves: figures, fingerprints and clean checks."""
    pd.DataFrame({"company_id": ["A"], "fiscal_year_end": ["2025-12-31"], "metric": ["revenue"],
                  "value": [1.0]}).to_parquet(sandbox.files["FIN"])
    (sandbox.tmp / "fingerprints.csv").write_text("company_id,fingerprint\nA,x\n")
    pd.DataFrame(columns=["check", "severity", "company_id", "explanation"]).to_csv(sandbox.files["ISSUES"], index=False)


def test_extremes_come_last_and_never_fail_a_published_update(sandbox):
    _clean_run(sandbox)
    assert update.main(["--no-fetch"]) == 0
    assert sandbox.calls[-3:] == [["pipeline.build_db"], update.SERVING, update.EXTREMES]
    assert "extremes to read" in sandbox.summary()
    sandbox.calls.clear()
    sandbox.actions["pipeline.extremes"] = stop("pipeline.extremes failed (exit code 1)")
    assert update.main(["--no-fetch"]) == 0                       # the database is published: still a success
    assert "extremes list not written" in sandbox.summary() and "STOPPED" not in sandbox.summary()


def test_each_update_keeps_its_folder(sandbox):
    _clean_run(sandbox)
    pd.DataFrame({"fxo_id": ["f1"], "yf_ticker": ["A"], "period_end": ["2025-12-31"], "annual_check": ["annual"],
                  "status": ["ok"]}).to_csv(sandbox.tmp / "esef_manifest.csv", index=False)
    assert update.main(["--no-fetch"]) == 0
    folders = list((sandbox.tmp / "updates").iterdir())
    assert len(folders) == 1
    d = folders[0]
    assert {"summary.txt", "changes.txt"} <= {p.name for p in d.iterdir()}
    assert f"report folder: {d}" in (d / "summary.txt").read_text(encoding="utf-8")
    assert "figures: 1 -> 1" in (d / "changes.txt").read_text(encoding="utf-8")


def test_a_failed_serving_build_is_reported_and_undoes_nothing(sandbox):
    _clean_run(sandbox)
    fin_before = sandbox.files["FIN"].read_bytes()
    sandbox.actions["pipeline.build_serving"] = stop("pipeline.build_serving failed (exit code 1)")
    assert update.main(["--no-fetch"]) == 1                       # reported as a failure
    s = sandbox.summary()
    assert "SERVING DATABASE NOT REBUILT" in s and "STOPPED" not in s
    assert sandbox.files["FIN"].read_bytes() == fin_before         # the published figures stay
    assert sandbox.calls[-1] == update.EXTREMES                    # the extremes list still runs


def test_a_stopped_build_puts_back_the_rules_mark_too(sandbox):
    """2026-11-22: a stopped full rebuild put back the figures and fingerprints but left the new rules' mark, so the
    next update saw no rule change and skipped the full rebuild, leaving old figures under the new mark."""
    rules = sandbox.tmp / "rules.txt"

    def build():
        rules.write_text("R2")                                     # the build stores the rules it ran with
        sandbox.files["FIN"].write_text("new figures")
    sandbox.actions["pipeline.build_financials"] = build
    sandbox.actions["pipeline.check_financials"] = stop("check failed")
    sandbox.files["FIN"].write_text("old figures")
    assert update.main(["--no-fetch"]) == 1
    assert rules.read_text() == "R1" and sandbox.files["FIN"].read_text() == "old figures"


def test_a_lock_whose_number_was_given_to_a_newer_program_is_taken_over(sandbox):
    """2026-11-23: a killed update's process number had been given to an Edge window: not a running update."""
    began = update.started_at(os.getpid())
    if began is None:
        return                                                    # not Windows: the start time cannot be asked
    assert abs(began - time.time()) < 24 * 3600
    lock = sandbox.files["LOCK"]
    lock.write_text(str(os.getpid()))
    assert update.holds_lock(os.getpid())                         # written after this process started: it holds it
    os.utime(lock, (began - 600, began - 600))                    # written before this process existed
    assert not update.holds_lock(os.getpid())
    update.take_lock()
    assert lock.read_text() == str(os.getpid()) and update.holds_lock(os.getpid())
