"""Country and region statistics (D57, D81, D97): the World Bank's World Development Indicators and, where the Bank has
no series, the IMF's World Economic Outlook. Both free, official, without a key.

reference/macro_indicators.csv is the reviewed list: one row per source and indicator. World Bank: one request per
indicator, every country and the Bank's own aggregates (EU, euro area, World, ...: never our sums, rates need its weights).
IMF: one request for all its indicators. Replaced on every run, because both revise back years.

- One series, one source: for a country and an indicator the Bank's series if it has any value, else the IMF's (Taiwan;
  general government debt, which the Bank does not have). Never a mix of the two within a series.
- No forecasts (D92): the IMF's file runs years ahead and does not say where its estimates begin, so only years before
  its release year are taken; the newest of them can still be an IMF estimate.
- General government debt (IMF) and central government debt (World Bank) are two indicators: not the same thing.
- A value that is not finite, a country code that does not fit the Bank's list, or a country-year given twice stops the
  run: nothing is written. An impossible value (a negative share of GDP where the range starts at 0) is left out and
  listed; one outside its plausible range is listed and kept (a hyperinflation can be real).

Run from the repo root:  python -m pipeline.fetch_macro [--if-older DAYS]
"""

import argparse
import json
import logging
import math
import sys
import time
import xml.etree.ElementTree as ET

import pandas as pd

from pipeline import logs, paths
from pipeline.http import NETWORK_ERRORS, AccessDenied, download, make_session
from pipeline.safe_write import write_csv, write_parquet

INDICATORS, RAW, OUT = paths.MACRO_INDICATORS, paths.MACRO_RAW, paths.MACRO
COUNTRIES, FINDINGS = paths.MACRO_COUNTRIES, paths.MACRO_FINDINGS
API = "https://api.worldbank.org/v2"
IMF_API = "https://api.imf.org/external/sdmx/2.1/data/IMF.RES,WEO"
IMF_AGENT = "finance-agent/1.0 (portfolio project)"
# at the IMF, not at the World Bank (its list leaves Taiwan out)
IMF_ONLY = pd.DataFrame([{"iso3": "TWN", "iso2": "TW", "name": "Taiwan", "is_aggregate": False}])
FIRST_YEAR = 2000
PAUSE = 1.0
COLUMNS = ["iso3", "iso2", "indicator", "year", "value", "unit", "source", "code", "release"]

log = logging.getLogger("fetch_macro")


class BadMacroData(ValueError):
    """The source's answer breaks a rule that is never excused; nothing is written."""


def payload(text: str) -> tuple[dict, list]:
    """(page information, rows). The Bank reports an error as HTTP 200 with a 'message', and a cut answer as pages > 1."""
    d = json.loads(text)
    if not isinstance(d, list) or len(d) < 2 or d[1] is None:
        raise BadMacroData(f"no data in the answer: {text[:200]}")
    if int(d[0].get("pages", 1)) != 1:
        raise BadMacroData(f"the answer has {d[0]['pages']} pages, one expected")
    return d[0], d[1]


def countries(text: str) -> pd.DataFrame:
    """The Bank's own list: ISO codes, name, and whether the entry is an aggregate (no country)."""
    _, rows = payload(text)
    return pd.DataFrame([{"iso3": r["id"], "iso2": r["iso2Code"], "name": r["name"],
                          "is_aggregate": r["region"]["value"] == "Aggregates"} for r in rows])


def _checked(out: list, code: str) -> pd.DataFrame:
    d = pd.DataFrame(out, columns=COLUMNS)
    twice = d[d.duplicated(["iso3", "indicator", "year"], keep=False)]
    if len(twice):
        raise BadMacroData(f"{code}: given twice: {twice[['iso3', 'indicator', 'year']].values[:3].tolist()}")
    if d.empty:
        raise BadMacroData(f"{code}: no value for any country")
    return d


def observations(text: str, indicator: str, code: str, unit: str, known: pd.DataFrame) -> pd.DataFrame:
    """One World Bank indicator's figures. Empty years are left out, never filled."""
    page, rows = payload(text)
    # rows are identified by the Bank's two-letter code: its income groups (XD High income, ...) come without the
    # three-letter one (2026-11-23); where both are given they must agree
    iso3_of = known.set_index("iso2").iso3
    out = []
    for r in rows:
        if r["indicator"]["id"] != code:
            raise BadMacroData(f"{code}: the answer holds {r['indicator']['id']}")
        if r["value"] is None:
            continue
        iso2, given = r["country"]["id"], r["countryiso3code"]
        iso3 = iso3_of.get(iso2)
        if iso3 is None or (given and given != iso3):
            raise BadMacroData(f"{code}: country codes {iso2!r} {given!r} ({r['country']['value']}) do not fit the Bank's list")
        v = float(r["value"])
        if not math.isfinite(v):
            raise BadMacroData(f"{code} {iso3} {r['date']}: value {r['value']!r}")
        out.append({"iso3": iso3, "iso2": iso2, "indicator": indicator, "year": int(r["date"]), "value": v,
                    "unit": unit, "source": "World Bank WDI", "code": code, "release": page.get("lastupdated")})
    return _checked(out, code)


def imf_observations(xml: bytes, indicators: pd.DataFrame, known: pd.DataFrame) -> tuple[pd.DataFrame, list]:
    """The IMF's figures of years before its release year, for the countries of the list; and the IMF codes left out (its
    country groups, and territories the Bank's list does not hold)."""
    tag = lambda e: e.tag.split("}")[-1]
    root = ET.fromstring(xml)
    ds = next((e for e in root.iter() if tag(e) == "DataSet"), None)
    release = (ds.attrib.get("PUBLICATION_DATE") or "")[:10] if ds is not None else ""
    if len(release) != 10:
        raise BadMacroData("IMF: no publication date in the answer")
    by_code = indicators.set_index("code")
    iso2 = known[~known.is_aggregate].set_index("iso3").iso2
    out, left = [], set()
    for s in ds:
        if tag(s) != "Series":
            continue
        code, iso3 = s.attrib["INDICATOR"], s.attrib["COUNTRY"]
        if code not in by_code.index:
            raise BadMacroData(f"IMF: {code} was not asked for")
        if iso3 not in iso2.index:
            left.add(iso3)
            continue
        for o in s:
            year, v = int(o.attrib["TIME_PERIOD"]), o.attrib.get("OBS_VALUE")
            if v in (None, "", "NaN") or year >= int(release[:4]) or year < FIRST_YEAR:
                continue
            if not math.isfinite(float(v)):
                raise BadMacroData(f"IMF {code} {iso3} {year}: value {v!r}")
            out.append({"iso3": iso3, "iso2": iso2[iso3], "indicator": by_code.indicator[code], "year": year, "value": float(v),
                        "unit": by_code.unit[code], "source": "IMF WEO", "code": code, "release": release})
    return _checked(out, "IMF"), sorted(left)


def one_source_per_series(wb: pd.DataFrame, imf: pd.DataFrame) -> pd.DataFrame:
    """The Bank's series where it has one for the country and indicator, else the IMF's."""
    have = set(map(tuple, wb[["iso3", "indicator"]].drop_duplicates().values))
    mine = [t not in have for t in map(tuple, imf[["iso3", "indicator"]].values)]
    return pd.concat([wb, imf[mine]], ignore_index=True)


def impossible(d: pd.DataFrame, indicators: pd.DataFrame) -> pd.Series:
    """Negative where the indicator starts at 0 (a share of GDP, a rate, a count): Namibia's 2012 debt, -1.17% of GDP."""
    low = d.merge(indicators[["indicator", "low"]].drop_duplicates("indicator"), on="indicator", how="left").low.values
    return (low == 0) & (d.value < 0)


def out_of_range(d: pd.DataFrame, indicators: pd.DataFrame) -> pd.DataFrame:
    """Figures outside their indicator's plausible range, for review (listed, never changed)."""
    x = d.merge(indicators[["indicator", "low", "high"]].drop_duplicates("indicator"), on="indicator")
    return x[(x.value < x.low) | (x.value > x.high)].drop(columns=["iso2"])


def differences(wb: pd.DataFrame, imf: pd.DataFrame) -> pd.DataFrame:
    """Where both sources have a country, indicator and year: a check on both, never a mix."""
    return wb.merge(imf, on=["iso3", "indicator", "year"], suffixes=("_wb", "_imf"))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--if-older", type=int, metavar="DAYS", help="only when the figures on disk are older than this")
    args = ap.parse_args(argv)
    logs.setup()
    if args.if_older is not None and OUT.exists() and time.time() - OUT.stat().st_mtime < args.if_older * 86400:
        log.info("%s is younger than %d days: kept", OUT, args.if_older)
        return 0
    ind = pd.read_csv(INDICATORS)
    s = make_session()
    f = RAW / "countries.json"
    try:
        download(s, f"{API}/country?format=json&per_page=500", f, refresh=True)
        known = pd.concat([countries(f.read_text(encoding="utf-8-sig")), IMF_ONLY], ignore_index=True)
        if known.iso3.duplicated().any() or known.iso2.duplicated().any():
            raise BadMacroData("a country code twice in the list (does the Bank list Taiwan now?)")
        parts = []
        for r in ind[ind.source == "WB"].itertuples():
            time.sleep(PAUSE)
            f = RAW / f"{r.code}.json"
            url = f"{API}/country/all/indicator/{r.code}?format=json&per_page=20000&date={FIRST_YEAR}:{time.localtime().tm_year}"
            if download(s, url, f, refresh=True) == "missing":
                raise BadMacroData(f"{r.code}: not found at the World Bank")
            parts.append(observations(f.read_text(encoding="utf-8-sig"), r.indicator, r.code, r.unit, known))
        wb = pd.concat(parts, ignore_index=True)
        mine = ind[ind.source == "IMF"]
        f = paths.MACRO_RAW_IMF / "weo.xml"
        download(make_session(IMF_AGENT), f"{IMF_API}/.{'+'.join(mine.code)}.A?startPeriod={FIRST_YEAR}", f, refresh=True)
        imf, left = imf_observations(f.read_bytes(), mine, known)
    except (BadMacroData, ET.ParseError, ValueError, AccessDenied, *NETWORK_ERRORS) as e:
        log.error("nothing written: %s", e)
        if OUT.exists():                # the companies' update goes on with the figures on disk, each with its release date
            log.error("the macro figures of %s are kept", time.strftime("%Y-%m-%d", time.localtime(OUT.stat().st_mtime)))
            return 0
        return 1
    d = one_source_per_series(wb, imf)
    bad = impossible(d, ind)
    odd = pd.concat([d[bad].drop(columns="iso2").assign(kind="impossible: left out"),
                     out_of_range(d[~bad], ind).assign(kind="outside the plausible range: kept")], ignore_index=True)
    d = d[~bad].reset_index(drop=True)
    for p in (OUT, FINDINGS):
        p.parent.mkdir(parents=True, exist_ok=True)
    write_parquet(d, OUT, index=False)
    write_csv(known, COUNTRIES, index=False)
    write_csv(odd, FINDINGS, index=False)
    both = differences(wb, imf)
    both["gap"] = (both.value_imf - both.value_wb).abs()
    log.info("IMF codes left out (groups, territories): %s", left)
    log.info("median difference IMF - World Bank where both have the year: %s",
             both.groupby("indicator").apply(lambda g: round(float((g.gap / g.value_wb.abs().clip(lower=1e-9)).median()), 4) if g.unit_wb.iloc[0] != "%"
                                             else round(float(g.gap.median()), 3), include_groups=False).to_dict())
    log.info("done: %d figures (%s), %d indicators, %d countries, %d aggregates; %s (%s)", len(d), d.source.value_counts().to_dict(),
             d.indicator.nunique(), known[~known.is_aggregate].iso3.isin(d.iso3).sum(), known[known.is_aggregate].iso3.isin(d.iso3).sum(),
             odd.kind.value_counts().to_dict(), FINDINGS)
    return 0


if __name__ == "__main__":
    sys.exit(main())
