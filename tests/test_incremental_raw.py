"""D106: the cloud update keeps no EDINET report CSVs and no SEC quarterly ZIPs. Their steps work from what they
recorded, with the same result as with the raw files, and never mix facts of older code with newer."""
import json
import zipfile
from datetime import date

import pandas as pd

from pipeline import extract_edinet as ee
from pipeline import fetch_edinet as fe
from pipeline import paths
from pipeline import supplement_sec as ss
from tests.test_extract_edinet import BANK, HEAD


def _csv(end: str, start: str) -> bytes:
    dei = [("jpdei_cor:AccountingStandardsDEI", "FilingDateInstant", "", "Japan GAAP"),
           ("jpdei_cor:WhetherConsolidatedFinancialStatementsArePreparedDEI", "FilingDateInstant", "", "true"),
           ("jpdei_cor:CurrentFiscalYearStartDateDEI", "FilingDateInstant", "", start),
           ("jpdei_cor:CurrentFiscalYearEndDateDEI", "FilingDateInstant", "", end),
           ("jpdei_cor:PreviousFiscalYearStartDateDEI", "FilingDateInstant", "", "2020-04-01"),
           ("jpdei_cor:PreviousFiscalYearEndDateDEI", "FilingDateInstant", "", "2021-03-31")]
    lines = [HEAD] + [f'"{e}"\t""\t"{c}"\t""\t""\t""\t"{u}"\t""\t"{v}"' for e, c, u, v in dei + BANK]
    return "\n".join(lines).encode("utf-16")


def _edinet(tmp_path, monkeypatch):
    raw = tmp_path / "raw"
    for k, v in {"EDINET_RAW": raw, "EDINET_FACTS": tmp_path / "facts", "EDINET_MANIFEST": tmp_path / "manifest.csv"}.items():
        monkeypatch.setattr(paths, k, v)
    monkeypatch.setattr(ee, "EXTRACTED", tmp_path / "extracted.csv")
    monkeypatch.setattr(ee.logs, "setup", lambda: None)
    (raw / "lists").mkdir(parents=True)
    return raw


def _report(raw, day, doc, end, start, submitted, kind="120"):
    p = raw / "lists" / f"{day}.json"
    old = json.loads(p.read_text(encoding="utf-8"))["results"] if p.exists() else []
    old.append({"docID": doc, "edinetCode": "E1", "secCode": "83060", "docTypeCode": kind, "periodStart": start,
                "periodEnd": end, "submitDateTime": submitted, "parentDocID": None, "withdrawalStatus": "0", "csvFlag": "1"})
    p.write_text(json.dumps({"results": old}), encoding="utf-8")
    f = raw / "reports" / "E1" / f"{doc}.csv"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(_csv(end, start))
    return f


def test_edinet_reads_only_new_reports_and_works_without_the_old_csvs(tmp_path, monkeypatch):
    raw = _edinet(tmp_path, monkeypatch)
    s1 = _report(raw, "2024-06-25", "S1", "2024-03-31", "2023-04-01", "2024-06-25 15:00")
    assert ee.main([]) == 0
    first = pd.read_csv(paths.EDINET_MANIFEST, dtype=str)
    f1 = tmp_path / "facts" / "E1" / "2024-03-31.parquet"
    stamp_before = f1.stat().st_mtime_ns
    s1.unlink()                                                        # the cloud: the old CSV is not kept
    _report(raw, "2025-06-24", "S2", "2025-03-31", "2024-04-01", "2025-06-24 15:00")
    read = []
    real = ee.read_table
    monkeypatch.setattr(ee, "read_table", lambda b: (read.append(1), real(b))[1])
    assert ee.main([]) == 0
    assert len(read) == 1                                              # only S2 read
    m = pd.read_csv(paths.EDINET_MANIFEST, dtype=str)
    assert list(m.doc_id) == ["S1", "S2"] and f1.stat().st_mtime_ns == stamp_before
    assert m.iloc[[0]].reset_index(drop=True).equals(first)            # S1's row exactly as before
    # an amendment of FY2025 replaces S2; an older report of a year never overwrites a later one
    _report(raw, "2025-09-01", "S3", "2025-03-31", "2024-04-01", "2025-09-01 10:00", kind="130")
    assert ee.main([]) == 0
    assert list(pd.read_csv(paths.EDINET_MANIFEST, dtype=str).doc_id) == ["S1", "S3"]
    # fetch_edinet does not ask again for a report already extracted
    assert {"S1", "S2", "S3"} <= fe._extracted()


def test_new_extraction_code_without_the_csvs_stops(tmp_path, monkeypatch):
    raw = _edinet(tmp_path, monkeypatch)
    s1 = _report(raw, "2024-06-25", "S1", "2024-03-31", "2023-04-01", "2024-06-25 15:00")
    assert ee.main([]) == 0
    s1.unlink()
    monkeypatch.setattr(ee, "code_stamp", lambda: "another")
    assert ee.main([]) == 1                                            # never older code's facts beside newer
    s1.write_bytes(_csv("2024-03-31", "2023-04-01"))                   # with the CSV here: everything again
    assert ee.main([]) == 0


def _quarter(path, adsh="0001-25-1", cik="320193"):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("sub.txt", "adsh\tcik\tname\tform\tperiod\tfy\tfp\tfiled\n"
                              f"{adsh}\t{cik}\tACME\t10-K\t20241231\t2024\tFY\t20250220\n")
        z.writestr("num.txt", "adsh\ttag\tversion\tddate\tqtrs\tuom\tsegments\tcoreg\tvalue\n"
                              f"{adsh}\tRevenues\tus-gaap/2024\t20241231\t4\tUSD\t\t\t1000\n"
                              f"{adsh}\tAssets\tus-gaap/2024\t20241231\t0\tUSD\t\t\t5000\n")


def _sec(tmp_path, monkeypatch, tag):
    facts, q = tmp_path / tag / "sec_facts", tmp_path / tag / "quarterly"
    facts.mkdir(parents=True)
    q.mkdir()
    for k, v in {"FACTS": facts, "QUARTERLY": q, "CACHE": tmp_path / tag / "cache.parquet",
                 "SCANNED": tmp_path / tag / "scanned.csv"}.items():
        monkeypatch.setattr(ss, k, v)
    monkeypatch.setattr(ss.paths, "SEC_SUPPLEMENTED", tmp_path / tag / "supplemented.csv")
    monkeypatch.setattr(ss, "UNIVERSE", tmp_path / "universe.csv")
    monkeypatch.setattr(ss.logs, "setup", lambda: None)
    pd.DataFrame({"cik": ["320193"], "excluded": [None]}).to_csv(tmp_path / "universe.csv", index=False)
    return facts, q


def test_an_old_filing_from_the_cache_and_a_new_quarter_keep_the_order_of_the_zips(tmp_path, monkeypatch):
    """The cloud reads the new quarter's ZIP and the older filings from the cache: the facts file must be the one the
    laptop makes with every ZIP (the row order is part of the fingerprint)."""
    base = pd.DataFrame({"cik": ["320193"], "taxonomy": ["us-gaap"], "concept": ["Revenues"], "unit": ["USD"],
                         "start": [date(2022, 1, 1)], "end": [date(2022, 12, 31)], "value": [800.0], "accn": ["0001-23-1"],
                         "fy": [2022], "fp": ["FY"], "form": ["10-K"], "filed": [date(2023, 2, 20)], "frame": [None],
                         "origin": "companyfacts", "date_approx": False})
    facts, q = _sec(tmp_path, monkeypatch, "laptop")
    base.to_parquet(facts / "320193.parquet", index=False)
    _quarter(q / "2024q1.zip", adsh="0001-24-9")
    _quarter(q / "2025q1.zip", adsh="0001-25-1")
    assert ss.main() == 0
    laptop = pd.read_parquet(facts / "320193.parquet")
    facts, q = _sec(tmp_path, monkeypatch, "cloud")
    base.to_parquet(facts / "320193.parquet", index=False)
    _quarter(q / "2024q1.zip", adsh="0001-24-9")
    assert ss.main() == 0                                              # an update before 2025q1 existed
    base.to_parquet(facts / "320193.parquet", index=False)              # extract_sec writes the company again
    (q / "2024q1.zip").unlink()
    _quarter(q / "2025q1.zip", adsh="0001-25-1")                        # the new quarter arrives; the old ZIP is gone
    assert ss.main() == 0
    pd.testing.assert_frame_equal(pd.read_parquet(facts / "320193.parquet"), laptop)


def test_sec_supplement_is_the_same_from_the_cache(tmp_path, monkeypatch):
    facts, q = tmp_path / "sec_facts", tmp_path / "quarterly"
    facts.mkdir()
    q.mkdir()
    for k, v in {"FACTS": facts, "QUARTERLY": q, "CACHE": tmp_path / "cache.parquet",
                 "SCANNED": tmp_path / "scanned.csv"}.items():
        monkeypatch.setattr(ss, k, v)
    monkeypatch.setattr(ss.paths, "SEC_SUPPLEMENTED", tmp_path / "supplemented.csv")
    monkeypatch.setattr(ss, "UNIVERSE", tmp_path / "universe.csv")
    monkeypatch.setattr(ss.logs, "setup", lambda: None)
    pd.DataFrame({"cik": ["320193"], "excluded": [None]}).to_csv(tmp_path / "universe.csv", index=False)
    base = pd.DataFrame({"cik": ["320193"], "taxonomy": ["us-gaap"], "concept": ["Revenues"], "unit": ["USD"],
                         "start": [date(2023, 1, 1)], "end": [date(2023, 12, 31)], "value": [900.0], "accn": ["0001-24-1"],
                         "fy": [2023.0], "fp": ["FY"], "form": ["10-K"], "filed": [date(2024, 2, 20)], "frame": [None],
                         "origin": "companyfacts", "date_approx": False})
    base.to_parquet(facts / "320193.parquet", index=False)
    _quarter(q / "2025q1.zip")
    assert ss.main() == 0
    with_zip = pd.read_parquet(facts / "320193.parquet")
    assert set(with_zip.accn) == {"0001-24-1", "0001-25-1"} and ss.scanned() == {"2025q1.zip"}
    # the next update: extract_sec writes the company again from companyfacts, the ZIP is gone (the cloud)
    base.to_parquet(facts / "320193.parquet", index=False)
    (q / "2025q1.zip").unlink()
    assert ss.main() == 0
    from_cache = pd.read_parquet(facts / "320193.parquet")
    pd.testing.assert_frame_equal(from_cache, with_zip)                # the same facts, the same types
    # and fetch_sec's update asks only for quarters not read yet
    from pipeline import fetch_sec
    asked = []
    monkeypatch.setattr(fetch_sec, "sec_session", lambda ua: None)
    monkeypatch.setattr(fetch_sec, "user_agent_from_env", lambda: "x")
    monkeypatch.setattr(fetch_sec, "download", lambda s, url, dest, refresh=False: (asked.append(dest.name), "skipped")[1])
    monkeypatch.setattr(fetch_sec, "RAW_DIR", tmp_path / "raw_sec")
    fetch_sec.main(["--start", "2024q4", "--end", "2025q2", "--companyfacts", "--refresh"])
    assert "2025q1.zip" not in asked and {"2024q4.zip", "2025q2.zip", "companyfacts.zip"} <= set(asked)
