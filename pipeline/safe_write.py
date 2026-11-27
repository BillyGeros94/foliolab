"""Write a file so that a crash or a power cut never leaves it half written (2026-11-17: a power cut
stopped a full rebuild). The content goes to a temporary file next to the target, is flushed to
disk, and then replaces the target in one step (os.replace). Either the old file or the complete new
one remains; the bytes written are the same as writing the target directly.
"""

import os
from pathlib import Path

import pandas as pd


def _tmp(path: Path) -> Path:
    path = Path(path)
    return path.with_name(path.name + ".tmp")


def _swap(tmp: Path, path: Path) -> None:
    with open(tmp, "rb+") as fh:          # flush the new file to disk before it replaces the old one
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def write_csv(df: pd.DataFrame, path: Path, **kwargs) -> None:
    t = _tmp(path)
    try:
        df.to_csv(t, **kwargs)
    except BaseException:
        t.unlink(missing_ok=True)
        raise
    _swap(t, path)


def write_parquet(df: pd.DataFrame, path: Path, **kwargs) -> None:
    t = _tmp(path)
    try:
        df.to_parquet(t, **kwargs)
    except BaseException:
        t.unlink(missing_ok=True)
        raise
    _swap(t, path)


def write_text(path: Path, text: str, **kwargs) -> None:
    t = _tmp(path)
    try:
        t.write_text(text, **kwargs)
    except BaseException:
        t.unlink(missing_ok=True)
        raise
    _swap(t, path)


def write_bytes(path: Path, data: bytes) -> None:
    t = _tmp(path)
    try:
        t.write_bytes(data)
    except BaseException:
        t.unlink(missing_ok=True)
        raise
    _swap(t, path)
