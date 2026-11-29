"""Official ESEF reports that filings.xbrl.org does not have (D103): the company's own ESEF package (a .zip or .xbri
report package from its investor pages or a national archive), listed by hand in reference/esef_official.csv with the
page it came from, converted with Arelle (the open-source XBRL processor filings.xbrl.org itself uses) to xBRL-JSON,
then extracted, checked and recorded exactly like a filings.xbrl.org report: same manifest, same facts folder, same
build. So nothing downstream changes, and the report's link in the app is the official package.

A report already in the manifest for that company and year end (from either source) is skipped: filings.xbrl.org
stays the first source, and a report is never fetched twice. Downloads are untrusted: saved in their own folder and
only read by Arelle as XBRL data.

Run from the repo root:  python -m pipeline.fetch_esef_official
"""

import argparse
import hashlib
import logging
import subprocess
import sys
import time
from datetime import date
from pathlib import Path

import pandas as pd
import requests

from pipeline import logs, paths
from pipeline.extract_esef import extract
from pipeline.fetch_esef_universe import append, is_annual

REFERENCE = Path("reference/esef_official.csv")      # lei, period_end, url, page, checked
RAW_DIR = paths.RAW_ESEF
PROCESSED = paths.ESEF_FACTS
MANIFEST = paths.ESEF_MANIFEST
ARELLE_MINUTES = 30
UA = "Mozilla/5.0 (compatible; finance-data-research)"

log = logging.getLogger("fetch_esef_official")


def official_id(lei: str, period_end: str) -> str:
    """A filing id the build reads like filings.xbrl.org's (LEI-date-ESEF-...), so fixes and sources find its facts."""
    return f"{lei}-{period_end}-ESEF-OFFICIAL-0"


def download(url: str, out: Path) -> None:
    s = requests.Session()
    s.headers.update({"User-Agent": UA})
    for k in range(4):
        r = s.get(url, timeout=180)
        if r.status_code in (429, 500, 502, 503, 504):
            time.sleep(2 ** k * 3)
            continue
        r.raise_for_status()
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_suffix(out.suffix + ".part")
        tmp.write_bytes(r.content)
        tmp.replace(out)
        return
    r.raise_for_status()


def inner_package(package: Path) -> Path:
    """A zip that only wraps one report package (Danone's danurd.zip holds danurd.xbri): that package, extracted into
    its own folder beside it (a file copied out, nothing run); any other file as it is."""
    import zipfile
    if not zipfile.is_zipfile(package):
        return package
    with zipfile.ZipFile(package) as z:
        names = [n for n in z.namelist() if not n.endswith("/")]
        if len(names) != 1 or not names[0].lower().endswith((".xbri", ".zip")):
            return package
        out = package.parent / "inner" / Path(names[0]).name
        if not out.exists():
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(z.read(names[0]))
        return out


def convert(package: Path, out_json: Path) -> None:
    """Arelle: the report package to xBRL-JSON (its saveLoadableOIM plug-in, filings.xbrl.org's own output format)."""
    package = inner_package(package)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    r = subprocess.run([sys.executable, "-I", "-m", "arelle.CntlrCmdLine", "--file", str(package), "--plugins",
                        "saveLoadableOIM", "--saveLoadableOIM", str(out_json)], capture_output=True, text=True,
                       timeout=ARELLE_MINUTES * 60, stdin=subprocess.DEVNULL)
    if r.returncode != 0 or not out_json.exists():
        raise RuntimeError(f"Arelle could not convert {package.name}: {(r.stderr or r.stdout)[-300:]}")


def published(r) -> str:
    """The reviewed publication date (reference/esef_official.csv 'published'); a row without one cannot be recorded."""
    d = str(getattr(r, "published", "") or "")
    if not d or d == "nan":
        raise RuntimeError(f"no publication date for {r.lei} {r.period_end} in {REFERENCE}: the filed date sets the share basis")
    return date.fromisoformat(d[:10]).isoformat()


def todo(ref: pd.DataFrame, manifest: pd.DataFrame) -> pd.DataFrame:
    """The listed reports not yet in the manifest for their company and year end (from either source)."""
    ok = manifest[manifest.status == "ok"] if len(manifest) else manifest
    have = set(zip(ok.lei, ok.period_end)) if len(ok) else set()
    return ref[[(l, p) not in have for l, p in zip(ref.lei, ref.period_end)]]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.parse_args(argv)
    logs.setup()
    if not REFERENCE.exists():
        log.info("no %s: nothing to fetch", REFERENCE)
        return 0
    ref = pd.read_csv(REFERENCE, dtype=str).dropna(subset=["lei", "period_end", "url"])
    m = pd.read_csv(MANIFEST, dtype=str) if MANIFEST.exists() else pd.DataFrame(columns=["lei", "period_end", "status"])
    rows = todo(ref, m)
    log.info("official ESEF reports listed: %d; to fetch: %d", len(ref), len(rows))
    for r in rows.itertuples():
        known = m[(m.lei == r.lei) & (m.status == "ok")]
        prev = known.sort_values("period_end").iloc[-1] if len(known) else None
        pkg = RAW_DIR / r.lei / "official" / Path(r.url.split("?")[0]).name
        out_json = RAW_DIR / r.lei / f"{r.period_end}__official.json"
        out = PROCESSED / r.lei / f"{r.period_end}.parquet"
        row = {"yf_ticker": None if prev is None else prev.yf_ticker, "lei": r.lei,
               "country": None if prev is None else prev.country, "period_end": r.period_end, "period_end_meta": r.period_end,
               "fxo_id": official_id(r.lei, r.period_end), "filing_country": None if prev is None else prev.filing_country,
               # the report's publication date, never the day we fetched it: the filed date sets the share basis of its
               # per-share figures (D83); a fetch date made Banca Transilvania's bonus issues count as before (D104)
               "date_added": None, "json_url": r.url,
               "fy_month": str(int(r.period_end[5:7])), "fy_month_source": "official_report"}
        try:
            row["date_added"] = published(r)
            if out.exists():
                raise RuntimeError(f"{out} exists already (another report for that year end): not overwritten")
            if not pkg.exists():
                download(r.url, pkg)
            convert(pkg, out_json)
            row.update(extract(out_json, out))
            row["annual_check"] = "annual" if is_annual(out, r.period_end, r.lei) else "NOT_ANNUAL"
            row.update({"file": out.as_posix(), "status": "ok"})
            log.info("%s %s: %s facts, %s (package sha256 %s)", r.lei, r.period_end, row["facts"], row["annual_check"],
                     hashlib.sha256(pkg.read_bytes()).hexdigest()[:16])
        except Exception as e:      # noqa: BLE001 - one report's failure is recorded, the others go on
            row.update({"status": "failed", "error": str(e)[:300]})
            log.warning("%s %s: %s", r.lei, r.period_end, e)
        append(row)
    return 0


if __name__ == "__main__":
    sys.exit(main())
