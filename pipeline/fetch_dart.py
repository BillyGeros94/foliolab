"""Korean companies' annual statements from OpenDART, the Financial Supervisory Service's filing system (D90).

  corpCode   every filer's DART code, name and 6-digit stock code (one ZIP, replaced on each run)
  statements one call per company and fiscal year: the business report's full consolidated statements
             (fnlttSinglAcntAll, reprt_code 11011, fs_div CFS), each line with its IFRS or DART account ID
  shares     shares issued and treasury shares per year (stockTotqySttus)
  company    the company record, once (company.json): its settlement month dates the statements
  statements_ofs  separate statements (fs_div OFS), only for a company with no consolidated ones in any year

Files: data/raw/dart/corpCode.zip; data/raw/dart/<kind>/<corp_code>/<year>.json, kept as answered (raw). A file on
disk is not asked again, except the two newest years while OpenDART still answers "no data" (status 013: the report
is not filed yet). Pauses between calls; retries with backoff on network errors and HTTP 429/5xx; stops on a key or
quota error (status 010, 011, 020, 901). The key (DART_API_KEY, in .env or the environment) is never printed or
logged: OpenDART takes it in the address, so log lines carry the endpoint and parameters without it.

Companies: the 6-digit stock codes in reference/kospi200.csv (D90), or --codes for a trial.
Run from the repo root:  python -m pipeline.fetch_dart [--codes 005930,000660] [--from-year 2015]
"""

import argparse
import io
import json
import logging
import os
import sys
import time
import zipfile
from datetime import date
from pathlib import Path

import pandas as pd
import requests

from pipeline import logs, paths
from pipeline.safe_write import write_bytes, write_text

API = "https://opendart.fss.or.kr/api"
RAW = paths.DART_RAW
KOSPI200 = paths.KOSPI200
FIRST_YEAR = 2015                     # OpenDART's structured statements start with fiscal 2015 (D90)
PAUSE = 0.25                          # seconds between calls: about 4 a second, far under the 20,000 a day
STOP_STATUS = {"010": "unregistered key", "011": "key not usable", "020": "daily call limit reached",
               "901": "key expired"}
NO_DATA = "013"
STOCK_CODE = r"[0-9A-Z]{6}"           # KRX short codes: six digits, and since 2024 letters too for new listings (0126Z0)

log = logging.getLogger("fetch_dart")


def api_key(env_file: Path = Path(".env")) -> str:
    key = os.environ.get("DART_API_KEY")
    if not key and env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if line.startswith("DART_API_KEY="):
                key = line.split("=", 1)[1].strip()
    if not key:
        raise RuntimeError("DART_API_KEY is not set (in .env or the environment)")
    return key


class DartStopped(Exception):
    """A key or quota error: every further call would fail the same way."""


def get(session: requests.Session, endpoint: str, params: dict, key: str, sleep=time.sleep) -> requests.Response:
    """One call with retries; the key is added here and never appears in a message."""
    shown = f"{endpoint} {params}"
    for wait in (5, 20, 60, None):
        try:
            r = session.get(f"{API}/{endpoint}", params={"crtfc_key": key, **params}, timeout=60)
            if r.status_code == 429 or r.status_code >= 500:
                raise requests.HTTPError(f"HTTP {r.status_code}")
            r.raise_for_status()
            return r
        except requests.RequestException as e:
            msg = str(e).replace(key, "***")
            if wait is None:
                raise RuntimeError(f"{shown}: {msg}") from None
            log.warning("%s: %s, retrying in %ss", shown, msg.split("?")[0], wait)
            sleep(wait)
    raise AssertionError("unreachable")


def status_of(payload: dict) -> str:
    return str(payload.get("status", ""))


def fetch_corp_codes(session: requests.Session, key: str) -> pd.DataFrame:
    """corpCode.xml (in a ZIP): DART code, name, stock code; listed companies only (a stock code)."""
    r = get(session, "corpCode.xml", {}, key)
    if r.content[:2] != b"PK":                          # an error answers with JSON or XML, not a ZIP
        raise DartStopped(f"corpCode: not a ZIP ({r.content[:120]!r})")
    RAW.mkdir(parents=True, exist_ok=True)
    write_bytes(RAW / "corpCode.zip", r.content)
    return corp_codes(RAW / "corpCode.zip")


def corp_codes(zip_path: Path) -> pd.DataFrame:
    import xml.etree.ElementTree as ET
    with zipfile.ZipFile(zip_path) as z:
        root = ET.parse(io.BytesIO(z.read(z.namelist()[0]))).getroot()
    rows = [{k: (e.findtext(k) or "").strip() for k in ("corp_code", "corp_name", "stock_code", "modify_date")}
            for e in root.iter("list")]
    d = pd.DataFrame(rows)
    return d[d.stock_code.str.fullmatch(STOCK_CODE)].reset_index(drop=True)


REFRESH_DAYS = 30


def wanted(path: Path, year: int, newest: int, now: float | None = None) -> bool:
    """Ask again when not on disk, when one of the two newest years still had no report, or when one of them was asked
    over REFRESH_DAYS ago: OpenDART serves a report's latest correction under the same year, and a saved report would
    never see it."""
    if not path.exists():
        return True
    if year < newest - 1:
        return False
    if (now or time.time()) - path.stat().st_mtime > REFRESH_DAYS * 86400:
        return True
    try:
        return status_of(json.loads(path.read_text(encoding="utf-8"))) == NO_DATA
    except ValueError:
        return True                                       # a damaged file: ask again


def fetch_company(session, key: str, corp_code: str, years: range, sleep=time.sleep) -> dict:
    counts = {"saved": 0, "skipped": 0, "no_data": 0}
    newest = years[-1]
    for year in years:
        for kind, endpoint, extra in (("statements", "fnlttSinglAcntAll.json", {"fs_div": "CFS"}),
                                      ("shares", "stockTotqySttus.json", {})):
            path = RAW / kind / corp_code / f"{year}.json"
            if not wanted(path, year, newest):
                counts["skipped"] += 1
                continue
            r = get(session, endpoint, {"corp_code": corp_code, "bsns_year": str(year), "reprt_code": "11011", **extra},
                    key, sleep)
            payload = r.json()
            st = status_of(payload)
            if st in STOP_STATUS:
                raise DartStopped(f"OpenDART status {st}: {STOP_STATUS[st]}")
            if st != NO_DATA or not path.exists():           # an empty answer never replaces a saved report
                path.parent.mkdir(parents=True, exist_ok=True)
                write_text(path, json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            else:
                path.touch()
            counts["no_data" if st == NO_DATA else "saved"] += 1
            sleep(PAUSE)
    return counts


def only_separate(corp_code: str) -> bool:
    """Every year's consolidated request answered 'no data': a company without subsidiaries (KakaoBank,
    EcoPro Materials), whose separate statements are its only accounts."""
    files = list((RAW / "statements" / corp_code).glob("*.json"))
    return bool(files) and all(status_of(json.loads(f.read_text(encoding="utf-8"))) == NO_DATA for f in files)


def fetch_separate(session, key: str, corp_code: str, years: range, sleep=time.sleep) -> dict:
    """The separate statements (fs_div OFS) of a company with no consolidated ones, to statements_ofs/."""
    counts = {"saved": 0, "skipped": 0, "no_data": 0}
    for year in years:
        path = RAW / "statements_ofs" / corp_code / f"{year}.json"
        if not wanted(path, year, years[-1]):
            counts["skipped"] += 1
            continue
        payload = get(session, "fnlttSinglAcntAll.json", {"corp_code": corp_code, "bsns_year": str(year),
                                                          "reprt_code": "11011", "fs_div": "OFS"}, key, sleep).json()
        st = status_of(payload)
        if st in STOP_STATUS:
            raise DartStopped(f"OpenDART status {st}: {STOP_STATUS[st]}")
        path.parent.mkdir(parents=True, exist_ok=True)
        write_text(path, json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        counts["no_data" if st == NO_DATA else "saved"] += 1
        sleep(PAUSE)
    return counts


def fetch_profile(session, key: str, corp_code: str, sleep=time.sleep) -> bool:
    """The company record (company.json), asked once: its settlement month (acc_mt) dates every statement,
    since a statement line carries only the period's number ("제 42 기"), and the receipt date cannot stand in:
    OpenDART serves a report's latest correction (a 2022 report received in 2026)."""
    path = RAW / "company" / f"{corp_code}.json"
    if path.exists():
        return False
    payload = get(session, "company.json", {"corp_code": corp_code}, key, sleep).json()
    st = status_of(payload)
    if st in STOP_STATUS:
        raise DartStopped(f"OpenDART status {st}: {STOP_STATUS[st]}")
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text(path, json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    sleep(PAUSE)
    return True


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--codes", help="comma-separated 6-digit stock codes (a trial); default: reference/kospi200.csv")
    ap.add_argument("--from-year", type=int, default=FIRST_YEAR)
    args = ap.parse_args(argv)
    logs.setup()
    key = api_key()
    s = requests.Session()
    s.headers.update({"User-Agent": "finance-agent/1.0 (portfolio project)"})
    try:
        corps = fetch_corp_codes(s, key)
    except DartStopped as e:
        log.error("stopped: %s", e)
        return 1
    log.info("corpCode: %d listed filers", len(corps))
    if args.codes:
        codes = [c.strip() for c in args.codes.split(",") if c.strip()]
    elif KOSPI200.exists():
        codes = pd.read_csv(KOSPI200, dtype=str).stock_code.tolist()
    else:
        log.error("no company list: %s is missing (D90) and no --codes given", KOSPI200)
        return 1
    by_stock = corps.set_index("stock_code")
    missing = [c for c in codes if c not in by_stock.index]
    if missing:
        log.warning("not in corpCode (not listed, or a wrong code): %s", missing)
    years = range(args.from_year, date.today().year)
    total = {"saved": 0, "skipped": 0, "no_data": 0}
    try:
        for i, code in enumerate([c for c in codes if c in by_stock.index], 1):
            c = by_stock.loc[code]
            fetch_profile(s, key, c.corp_code)
            got = fetch_company(s, key, c.corp_code, years)
            if only_separate(c.corp_code):
                log.info("%s %s: no consolidated statements; separate ones: %s", code, c.corp_code,
                         fetch_separate(s, key, c.corp_code, years))
            total = {k: total[k] + got[k] for k in total}
            log.info("%d/%d %s %s: %s", i, len(codes), code, c.corp_code, got)
    except DartStopped as e:
        log.error("stopped: %s (files so far are kept; the next run continues)", e)
        return 1
    log.info("done: %s", total)
    return 0


if __name__ == "__main__":
    sys.exit(main())
