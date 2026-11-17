import json
from datetime import date

import pandas as pd

from pipeline.extract_esef import extract, numeric_facts


DOC = {"facts": {
    "1": {"value": "100", "decimals": -6, "dimensions": {"concept": "ifrs-full:Assets", "entity": "e", "period": "2025-01-01T00:00:00", "unit": "iso4217:EUR"}},
    "2": {"value": "7", "dimensions": {"concept": "ifrs-full:Revenue", "entity": "e", "period": "2024-01-01T00:00:00/2025-01-01T00:00:00",
                                       "unit": "iso4217:EUR", "ifrs-full:SegmentsAxis": "x:Retail"}},
    "3": {"value": "<p>text block</p>", "dimensions": {"concept": "ifrs-full:DisclosureOfX", "entity": "e", "period": "2025-01-01T00:00:00"}},
    "4": {"value": "not a number", "dimensions": {"concept": "x:Y", "entity": "e", "period": "2025-01-01T00:00:00", "unit": "pure"}},
}}


def test_numeric_facts_keeps_numbers_and_dimensions_drops_text():
    df = numeric_facts(DOC)
    assert len(df) == 2
    assets = df[df.concept == "ifrs-full:Assets"].iloc[0]
    assert assets.end == date(2024, 12, 31) and assets.dimensions == "" and assets.decimals == "-6"
    rev = df[df.concept == "ifrs-full:Revenue"].iloc[0]
    assert json.loads(rev.dimensions) == {"ifrs-full:SegmentsAxis": "x:Retail"}
    assert (rev.start, rev.end) == (date(2024, 1, 1), date(2024, 12, 31))


def test_extract_verifies_then_deletes(tmp_path):
    src = tmp_path / "r.json"
    src.write_text(json.dumps(DOC), encoding="utf-8")
    out = tmp_path / "out" / "r.parquet"
    s = extract(src, out)
    assert not src.exists() and out.exists()
    assert s["facts"] == 2 and s["facts_nondimensional"] == 1
    assert len(pd.read_parquet(out)) == 2
