"""Japanese companies' annual securities reports from EDINET, the Financial Services Agency's filing system
(phase 4, docs/japan_plan.md).

  codes    the EDINET code list (Edinetcode.zip, public): EDINET code, listed or not, year end, English name and
           securities code of every filer; replaced on each run
  lists    one filing list per day (documents.json?type=2), kept as answered: data/raw/edinet/lists/<date>.json
  reports  each annual report of our companies as EDINET's CSV conversion (documents/<docID>?type=5): only the
           main table (jpcrp...), data/raw/edinet/reports/<edinet_code>/<docID>.csv (UTF-16, tab-separated)

A file on disk is not asked again, except the filing lists of the last 7 days (filings are still arriving). Pauses
between calls; retries with backoff on network errors and HTTP 429/5xx; stops on a key error (HTTP 401/403). The key
(EDINET_API_KEY, in .env or the environment) is never printed or logged: EDINET takes it in the address, so log lines
carry the endpoint and parameters without it.

Run from the repo root:  python -m pipeline.fetch_edinet [--codes-only] [--from 2016-01-01]
"""

import argparse
import io
import json
import logging
import os
import re
import sys
import time
import zipfile
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import requests

from pipeline import logs, paths
from pipeline.safe_write import write_bytes, write_text

API = "https://api.edinet-fsa.go.jp/api/v2"
CODE_LIST = "https://disclosure2dl.edinet-fsa.go.jp/searchdocument/codelist/Edinetcode.zip"
RAW = paths.EDINET_RAW
PAUSE = 1.0
ANNUAL = {"120", "130"}               # annual securities report and its amendment (訂正有価証券報告書)
RECENT_DAYS = 7
SEC_CODE = r"[0-9][0-9A-Z]{2}[0-9A-Z]"   # TSE codes: four characters, letters too since 2024 (285A)
USER_AGENT = "finance-agent/1.0 (portfolio project)"

log = logging.getLogger("fetch_edinet")


class EdinetStopped(RuntimeError):
    """A key or permission error: nothing more can be asked today."""


def api_key(env_file: Path = Path(".env")) -> str:
    k = os.environ.get("EDINET_API_KEY")
    if not k and env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if line.startswith("EDINET_API_KEY="):
                k = line.split("=", 1)[1].strip().strip('"').strip("'")
    if not k:
        raise EdinetStopped("EDINET_API_KEY is not set (.env)")
    return k


def get(session, endpoint: str, params: dict, key: str, sleep=time.sleep):
    """One call, retried with backoff; the key is sent to EDINET and never shown in a message."""
    for wait in (5, 20, 60, None):
        try:
            r = session.get(f"{API}/{endpoint}", params={**params, "Subscription-Key": key}, timeout=120)
            if r.status_code in (401, 403):
                raise EdinetStopped(f"{endpoint}: HTTP {r.status_code} (key or permission)")
            if r.status_code == 429 or r.status_code >= 500:
                raise requests.HTTPError(f"HTTP {r.status_code}")
            r.raise_for_status()
            return r
        except EdinetStopped:
            raise
        except requests.RequestException as e:
            msg = str(e).replace(key, "***")
            if wait is None:
                raise RuntimeError(f"{endpoint} {params}: {msg}") from None
            log.warning("%s %s: %s, retrying in %ss", endpoint, params, msg, wait)
            sleep(wait)
    raise AssertionError("unreachable")


def code_list(content: bytes) -> pd.DataFrame:
    """Edinetcode.zip -> one row per filer. The CSV (Shift-JIS) has a title line, then the header."""
    z = zipfile.ZipFile(io.BytesIO(content))
    text = z.read(z.namelist()[0]).decode("cp932")
    d = pd.read_csv(io.StringIO(text), skiprows=1, dtype=str)
    d.columns = ["edinet_code", "filer_type", "listed", "consolidated", "capital", "year_end", "name", "name_en",
                 "name_kana", "address", "industry", "sec_code5", "corporate_number"]
    d["sec_code"] = d.sec_code5.fillna("").str[:4]
    return d


def listed_codes(codes: pd.DataFrame) -> set:
    """Securities codes of listed filers (上場区分 '上場')."""
    return set(codes.sec_code[(codes.listed == "上場") & codes.sec_code.str.fullmatch(SEC_CODE)])


def fetch_code_list(session) -> pd.DataFrame:
    r = session.get(CODE_LIST, timeout=120)
    r.raise_for_status()
    RAW.mkdir(parents=True, exist_ok=True)
    write_bytes(RAW / "Edinetcode.zip", r.content)
    return code_list(r.content)


def list_wanted(path: Path, day: date, today: date) -> bool:
    return not path.exists() or (today - day).days <= RECENT_DAYS


def fetch_lists(session, key: str, start: date, end: date, sleep=time.sleep) -> int:
    """The filing list of every day from start to end (inclusive); returns the number of calls made."""
    n, today, day = 0, date.today(), start
    while day <= end:
        path = RAW / "lists" / f"{day.isoformat()}.json"
        if list_wanted(path, day, today):
            r = get(session, "documents.json", {"date": day.isoformat(), "type": 2}, key, sleep)
            path.parent.mkdir(parents=True, exist_ok=True)
            write_text(path, json.dumps(r.json(), ensure_ascii=False), encoding="utf-8")
            n += 1
            sleep(PAUSE)
            if n % 100 == 0:
                log.info("filing lists: %d asked, at %s", n, day)
        day += timedelta(days=1)
    return n


def annual_reports(lists_dir: Path, edinet_codes: set) -> pd.DataFrame:
    """Every annual report (and amendment) of our companies in the saved daily lists. A withdrawn filing
    (withdrawalStatus not '0') is left out."""
    rows = []
    for f in sorted(lists_dir.glob("*.json")):
        for x in json.loads(f.read_text(encoding="utf-8")).get("results") or []:
            if x.get("docTypeCode") in ANNUAL and x.get("edinetCode") in edinet_codes \
                    and str(x.get("withdrawalStatus", "0")) == "0" and x.get("csvFlag") == "1":
                rows.append({k: x.get(k) for k in ("docID", "edinetCode", "secCode", "docTypeCode", "periodStart",
                                                    "periodEnd", "submitDateTime", "parentDocID")})
    return pd.DataFrame(rows, columns=["docID", "edinetCode", "secCode", "docTypeCode", "periodStart", "periodEnd",
                                       "submitDateTime", "parentDocID"])


def main_table(content: bytes) -> tuple[str, bytes]:
    """The report's main CSV (jpcrp..., the securities report itself) from EDINET's ZIP; the auditor's files are not kept."""
    z = zipfile.ZipFile(io.BytesIO(content))
    names = [n for n in z.namelist() if re.search(r"/jpcrp[^/]*\.csv$", n)]
    if len(names) != 1:
        raise ValueError(f"expected one jpcrp table, found {names}")
    return names[0], z.read(names[0])


def _extracted() -> set:
    """The reports extract_edinet has read already (D106: the cloud keeps their facts, not their CSVs)."""
    from pipeline.extract_edinet import EXTRACTED
    return set(pd.read_csv(EXTRACTED, dtype=str).doc_id) if EXTRACTED.exists() else set()


def fetch_reports(session, key: str, reports: pd.DataFrame, sleep=time.sleep) -> dict:
    """A report without its main table (an amendment that only replaces the auditor's report, or a reply that is
    not a ZIP) is logged and left out; the other reports go on."""
    counts = {"saved": 0, "skipped": 0, "no_main_table": []}
    extracted = _extracted()
    for r in reports.itertuples():
        path = RAW / "reports" / r.edinetCode / f"{r.docID}.csv"
        if path.exists() or r.docID in extracted:      # D106: an extracted report is not asked for again
            counts["skipped"] += 1
            continue
        resp = get(session, f"documents/{r.docID}", {"type": 5}, key, sleep)
        try:
            _, data = main_table(resp.content)
        except (ValueError, zipfile.BadZipFile) as e:
            log.warning("%s %s (document type %s): no main table: %s", r.edinetCode, r.docID, r.docTypeCode, str(e)[:200])
            counts["no_main_table"].append(r.docID)
            sleep(PAUSE)
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        write_bytes(path, data)
        counts["saved"] += 1
        sleep(PAUSE)
    return counts


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--codes-only", action="store_true", help="only the EDINET code list")
    ap.add_argument("--lists-only", action="store_true", help="the code list and the daily filing lists, no reports")
    ap.add_argument("--from", dest="start", default="2016-04-01", help="first day of filing lists")
    args = ap.parse_args(argv)
    logs.setup()
    s = requests.Session()
    s.headers.update({"User-Agent": USER_AGENT})
    codes = fetch_code_list(s)
    log.info("EDINET code list: %d filers, %d listed with a securities code", len(codes), len(listed_codes(codes)))
    if args.codes_only:
        return 0
    if not paths.JAPAN_INDEX.exists():
        log.error("%s is missing: run python -m pipeline.fetch_japan_index first", paths.JAPAN_INDEX)
        return 1
    ours = pd.read_csv(paths.JAPAN_INDEX, dtype=str)
    by_sec = codes[codes.listed == "上場"].drop_duplicates("sec_code").set_index("sec_code").edinet_code
    wanted = {by_sec[c] for c in ours.code if c in by_sec.index}
    try:
        key = api_key()
        n = fetch_lists(s, key, date.fromisoformat(args.start), date.today(), )
        log.info("filing lists: %d asked", n)
        reps = annual_reports(RAW / "lists", wanted)
        log.info("annual reports of our %d companies: %d", len(wanted), len(reps))
        if args.lists_only:
            return 0
        log.info("reports: %s", fetch_reports(s, key, reps))
    except EdinetStopped as e:
        log.error("stopped: %s (files so far are kept; the next run continues)", e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
