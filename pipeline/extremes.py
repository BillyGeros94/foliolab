"""The extremes list: a two-minute read after each update (2026-11-18). Errors that survive every check
live at the edges - a x1000 slip or a wrong currency lands in a top 10 or a bottom 10 - so the most
extreme values are where a person looks first.

For each company's newest year: the 10 largest and 10 smallest revenue, total assets, net income and
total equity in EUR (latest ECB rates: approximate, enough to rank), and the most extreme net margin
and equity / total assets. Each line names the company, the year and the figure as reported.

Writes data/checks/update_extremes.txt. Run from the repo root:  python -m pipeline.extremes
"""

import logging
import sys
from pathlib import Path

import pandas as pd

from pipeline import logs, paths
from pipeline.safe_write import write_text

OUT = Path("data/checks/update_extremes.txt")        # not in paths.py: that file is a build rule (D51)
FIGURES = ["revenue", "total_assets", "net_income", "total_equity"]
N = 10

log = logging.getLogger("extremes")


def newest_figures(fin: pd.DataFrame, rates: dict) -> pd.DataFrame:
    """One row per company: its newest year's figures, in EUR where the currency has an ECB rate."""
    f = fin.assign(e=fin.fiscal_year_end.astype(str).str[:10], cur=fin.unit.astype(str).str.split("/").str[0])
    f = f[f.e == f.company_id.map(f.groupby("company_id").e.max())]
    f = f[f.metric.isin(FIGURES)].drop_duplicates(["company_id", "metric"])
    f = f.assign(eur=[v / rates[c] if c in rates else float("nan") for v, c in zip(f.value, f.cur)])
    eur = f.pivot(index="company_id", columns="metric", values="eur")
    raw = f.pivot(index="company_id", columns="metric", values="value").add_suffix("_reported")
    meta = f.drop_duplicates("company_id").set_index("company_id")[["e", "cur"]]
    return eur.join(raw).join(meta)


def lines(p: pd.DataFrame, names: dict) -> list[str]:
    out = []

    def row(cid, label, shown):
        return f"  {names.get(cid, cid)[:38]:38} {cid:26} {p.e[cid]}  {label}: {shown}"
    for m in FIGURES:
        if m not in p:
            continue
        x = p[p[m].notna()].sort_values(m)
        for title, part in (("largest", x.tail(N)[::-1]), ("smallest", x.head(N))):
            out.append(f"\n{m}, {title} (EUR, newest year):")
            out += [row(cid, m, f"{r[m]:,.0f} EUR ({r[m + '_reported']:,.0f} {r.cur})") for cid, r in part.iterrows()]
    ratios = {}
    if {"net_income", "revenue"} <= set(p):
        ok = p.revenue > 0
        ratios["net margin (net income / revenue)"] = (p.net_income / p.revenue)[ok]
    if {"total_equity", "total_assets"} <= set(p):
        ok = p.total_assets > 0
        ratios["equity / total assets"] = (p.total_equity / p.total_assets)[ok]
    for title, s in ratios.items():
        s = s.dropna().sort_values()
        for side, part in (("highest", s.tail(N)[::-1]), ("lowest", s.head(N))):
            out.append(f"\n{title}, {side}:")
            out += [row(cid, "ratio", f"{v:.3g}") for cid, v in part.items()]
    return out


def main() -> int:
    logs.setup()
    from pipeline.build_db import companies_frames
    from pipeline.match_universe import eur_rates
    comp = companies_frames()[0].set_index("company_id")
    p = newest_figures(pd.read_parquet(paths.FINANCIALS), eur_rates())
    text = ["EXTREMES (a two-minute read: a surviving error lands here first)"] + lines(p, comp.name.to_dict())
    OUT.parent.mkdir(parents=True, exist_ok=True)
    write_text(OUT, "\n".join(text) + "\n", encoding="utf-8")
    log.info("extremes of %d companies -> %s", len(p), OUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
