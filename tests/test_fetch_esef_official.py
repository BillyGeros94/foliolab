"""Official ESEF packages (D103) go through the same manifest, facts folder and checks as filings.xbrl.org's reports;
a report the manifest already has for that year end is never fetched again; one failure does not stop the others."""
import json

import pandas as pd

from pipeline import fetch_esef_official as fo
from pipeline import fetch_esef_universe as fu


def _oim(path, profit):
    """A minimal xBRL-JSON document like Arelle's saveLoadableOIM output."""
    facts = {"f1": {"value": str(profit), "decimals": -6, "dimensions": {
        "concept": "ifrs-full:ProfitLossAttributableToOwnersOfParent", "entity": "lei:X", "unit": "iso4217:EUR",
        "period": "2024-01-01T00:00:00/2025-01-01T00:00:00"}}}
    path.write_text(json.dumps({"documentInfo": {}, "facts": facts}), encoding="utf-8")


def test_an_official_package_becomes_a_manifest_row_and_facts(tmp_path, monkeypatch):
    ref, man = tmp_path / "esef_official.csv", tmp_path / "manifest.csv"
    pd.DataFrame({"lei": ["L1", "L1", "L2"], "period_end": ["2024-12-31", "2023-12-31", "2024-12-31"],
                  "url": ["https://x/L1-2024.xbri", "https://x/L1-2023.zip", "https://x/L2-2024.zip"],
                  "published": ["2025-04-16", "2024-04-17", "2025-03-01"], "page": "p", "checked": "c"}).to_csv(ref, index=False)
    for k, v in {"REFERENCE": ref, "MANIFEST": man, "RAW_DIR": tmp_path / "raw", "PROCESSED": tmp_path / "facts"}.items():
        monkeypatch.setattr(fo, k, v)
    monkeypatch.setattr(fu, "MANIFEST", man)
    monkeypatch.setattr(fo.logs, "setup", lambda: None)
    # L1 2023 is already in the manifest from filings.xbrl.org: never fetched again
    fu.append({"yf_ticker": "L1.MI", "lei": "L1", "country": "IT", "period_end": "2023-12-31", "fxo_id": "L1-2023-12-31-ESEF-IT-0",
               "filing_country": "IT", "status": "ok"})
    got = []
    monkeypatch.setattr(fo, "download", lambda url, out: (got.append(url), out.parent.mkdir(parents=True, exist_ok=True),
                                                           out.write_bytes(b"pkg")))

    def convert(pkg, out_json):
        if "L2" in pkg.name:
            raise RuntimeError("Arelle could not convert it")
        out_json.parent.mkdir(parents=True, exist_ok=True)
        _oim(out_json, 7.7e9)
    monkeypatch.setattr(fo, "convert", convert)
    monkeypatch.setattr(fo, "is_annual", lambda out, end, lei: True)
    assert fo.main([]) == 0
    assert got == ["https://x/L1-2024.xbri", "https://x/L2-2024.zip"]                # L1 2023 skipped
    m = pd.read_csv(man, dtype=str)
    r = m[(m.lei == "L1") & (m.period_end == "2024-12-31")].iloc[0]
    assert r.status == "ok" and r.fxo_id == "L1-2024-12-31-ESEF-OFFICIAL-0" and r.json_url == "https://x/L1-2024.xbri"
    assert r.yf_ticker == "L1.MI" and r.country == "IT" and r.annual_check == "annual"   # carried from its known report
    assert r.date_added == "2025-04-16"        # the report's publication date, never the fetch date: it sets the share basis
    f = pd.read_parquet(tmp_path / "facts" / "L1" / "2024-12-31.parquet")
    assert f.value.tolist() == [7.7e9]
    assert m[m.lei == "L2"].status.tolist() == ["failed"]                                  # recorded, the rest went on
    # the next run tries the failed one again, from the package already saved (not downloaded twice); the ok one is skipped
    assert fo.main([]) == 0 and len(got) == 2
    m = pd.read_csv(man, dtype=str)
    assert len(m[m.lei == "L2"]) == 1                                                       # one row per report (D103)


def test_a_zip_wrapping_one_report_package_is_unwrapped(tmp_path):
    """Danone's danurd.zip holds only danurd.xbri: Arelle is given the inner package; other files are left as they are."""
    import zipfile
    outer = tmp_path / "danurd.zip"
    with zipfile.ZipFile(outer, "w") as z:
        z.writestr("danurd.xbri", b"inner package")
    got = fo.inner_package(outer)
    assert got.name == "danurd.xbri" and got.read_bytes() == b"inner package" and got.parent.name == "inner"
    plain = tmp_path / "report.zip"
    with zipfile.ZipFile(plain, "w") as z:
        z.writestr("r/reports/r.xhtml", b"x")
        z.writestr("r/META-INF/reportPackage.json", b"{}")
    assert fo.inner_package(plain) == plain
    other = tmp_path / "report.xhtml"
    other.write_bytes(b"<html/>")
    assert fo.inner_package(other) == other


def test_the_official_id_reads_like_filings_xbrl_orgs():
    """fixes._filing_has and the sources find the facts by LEI-date-ESEF: the official id keeps that form."""
    import re
    assert re.match(r"(\w{20})-(\d{4}-\d{2}-\d{2})-ESEF", fo.official_id("2W8N8UU78PMDQKZENC08", "2024-12-31"))
