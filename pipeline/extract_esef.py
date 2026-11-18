"""Extract every numeric fact of a filings.xbrl.org JSON report into a compact Parquet file,
verify it, and only then delete the JSON (D22). Nothing is lost: segment breakdowns are kept
with their dimensions; text blocks (the bulk of the JSON) are not numbers and are dropped.

Output: data/processed/esef_facts/<LEI>/<period_end>.parquet with columns
  concept, period_type, start, end, unit, value, decimals, dimensions (JSON text or empty)
The JSON can always be downloaded again (its URL and SHA-256 are in the manifest).
"""

import json
from pathlib import Path

import pandas as pd

from pipeline import paths
from pipeline.parse_esef import CORE_KEYS, parse_period
from pipeline.safe_write import write_parquet

PROCESSED = paths.ESEF_FACTS


def numeric_facts(doc: dict) -> pd.DataFrame:
    rows = []
    for f in doc.get("facts", {}).values():
        dims = f.get("dimensions", {})
        if dims.get("unit") is None or "period" not in dims:
            continue
        try:
            value = float(f.get("value"))           # some facts have no value at all (Borregaard 2025)
        except (TypeError, ValueError):
            continue
        ptype, start, end = parse_period(dims["period"])
        extra = {k: v for k, v in dims.items() if k not in CORE_KEYS}
        rows.append({"concept": dims["concept"], "period_type": ptype, "start": start, "end": end,
                     "unit": dims["unit"], "value": value,
                     "decimals": None if f.get("decimals") is None else str(f.get("decimals")),
                     "dimensions": json.dumps(extra, sort_keys=True, ensure_ascii=False) if extra else ""})
    return pd.DataFrame(rows, columns=["concept", "period_type", "start", "end", "unit", "value", "decimals", "dimensions"])


def extract(json_path: Path, out_path: Path, delete_json: bool = True) -> dict:
    """Write the Parquet file, re-read it, check the fact count and a value checksum,
    then delete the JSON. Returns a summary row for the manifest."""
    with open(json_path, encoding="utf-8") as fh:
        doc = json.load(fh)
    df = numeric_facts(doc)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    write_parquet(df, out_path, index=False)
    back = pd.read_parquet(out_path)
    ok = len(back) == len(df) and abs(back.value.sum() - df.value.sum()) <= 1e-6 * max(1.0, abs(df.value.sum()))
    if not ok:
        out_path.unlink(missing_ok=True)
        raise RuntimeError(f"verification failed for {json_path}: {len(df)} facts written, {len(back)} read back")
    summary = {"facts": len(df), "facts_nondimensional": int((df.dimensions == "").sum()),
               "json_mb": round(json_path.stat().st_size / 1e6, 2), "parquet_kb": round(out_path.stat().st_size / 1e3, 1)}
    if delete_json:
        json_path.unlink()
    return summary
