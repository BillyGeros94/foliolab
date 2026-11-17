"""The company universe: reference/companies.csv is the single list every fetch module reads."""

from pathlib import Path

import pandas as pd

from pipeline import paths

COMPANIES_CSV = paths.COMPANIES


def load_companies(path: Path = COMPANIES_CSV) -> pd.DataFrame:
    df = pd.read_csv(path, dtype=str, keep_default_na=False)
    df["fy_end_month"] = df["fy_end_month"].astype(int)
    return df


def split_ids(value: str) -> list[str]:
    """'A|B' -> ['A', 'B']: a company can have several LEIs or CIKs over time (D17)."""
    return [v for v in str(value).split("|") if v]


# Windows reserves these device names: no file may be called PRN.L.parquet, CON.json, ...
WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def file_stem(ticker: str) -> str:
    """Ticker -> safe file name stem ('PRN.L' -> '_PRN.L')."""
    return "_" + ticker if ticker.split(".")[0].upper() in WINDOWS_RESERVED else ticker


def ticker_from_stem(stem: str) -> str:
    """Inverse of file_stem."""
    return stem[1:] if stem.startswith("_") and stem[1:].split(".")[0].upper() in WINDOWS_RESERVED else stem
