"""Yahoo's company files: data/raw/yahoo/<ticker>.json (written by fetch_yahoo_info, used only to
cross-check the filings, D19). One place for how a ticker maps to its file and how it is read.

The folder is an argument, not a constant: each step keeps its own YAHOO setting, so a test can
point one step at a temporary folder.
"""

import json
from pathlib import Path

from pipeline.companies import file_stem


def yahoo_file(folder: Path, ticker: str) -> Path:
    """The company's file (it may not exist yet)."""
    return folder / f"{file_stem(ticker)}.json"


def read_yahoo(folder: Path, ticker: str) -> dict | None:
    """The whole file as a dict, or None when the company has no Yahoo file."""
    p = yahoo_file(folder, ticker)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None
