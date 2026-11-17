import pandas as pd
import pytest

from pipeline.safe_write import write_csv, write_parquet, write_text


def test_same_bytes_as_a_direct_write(tmp_path):
    df = pd.DataFrame({"a": [1, 2], "b": ["x", None], "c": [0.1, float("nan")]})
    df.to_csv(tmp_path / "direct.csv", index=False)
    write_csv(df, tmp_path / "safe.csv", index=False)
    assert (tmp_path / "safe.csv").read_bytes() == (tmp_path / "direct.csv").read_bytes()
    write_parquet(df, tmp_path / "safe.parquet", index=False)
    assert pd.read_parquet(tmp_path / "safe.parquet").equals(df)
    write_text(tmp_path / "t.txt", "abc")
    assert (tmp_path / "t.txt").read_text() == "abc"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["direct.csv", "safe.csv", "safe.parquet", "t.txt"]   # no .tmp left


def test_a_failed_write_keeps_the_old_file(tmp_path):
    target = tmp_path / "issues.csv"
    target.write_text("old\n")

    class Broken(pd.DataFrame):
        def to_csv(self, *a, **k):
            raise OSError("disk full")

    with pytest.raises(OSError):
        write_csv(Broken({"a": [1]}), target, index=False)
    assert target.read_text() == "old\n"
    assert [p.name for p in tmp_path.iterdir()] == ["issues.csv"]                                          # no .tmp left
