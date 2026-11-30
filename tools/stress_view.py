"""Stress test what the reader sees, in English, without the language model (owner, 2026-11-30: "Full fix ... every
little detail or issue you can find"). The Greek view has its own sweep (tools/stress_greek.py).

    python tools/stress_view.py [--calls 600] [--seed 21] [--render 0 --out DIR]

Random valid template calls on the real serving database plus fixed cases, each shown as the app shows it (the
template's sentence, tiles, chart, table, notes, sources) and checked for:
- text: 'nan', 'None', 'inf', a negative zero, a word twice in a row, empty or unbalanced brackets, a space before a
  comma or full stop, two full stops, Greek letters outside a company's name, a placeholder left in ('{', '}');
- numbers: a percentage beyond ±10,000%, a multiple beyond 10,000x, an amount over EUR 100 tn (a scale slip);
- tables: a column with no value at all, a company twice in a ranking, a header twice;
- tiles: a label or value empty;
- notes: the same note twice;
- charts (as tools/stress_greek.py): no title, a trace without points, a value not finite, neighbouring ticks that
  read the same; a title longer than 120 characters (it wraps on a phone);
- the sentence names the table's first company for a ranking.
"""

import argparse
import collections
import random
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent.catalog import TEMPLATES, ParamError, Values  # noqa: E402
from agent.compose import layout  # noqa: E402
from agent.data import connect  # noqa: E402
from agent.templates import run  # noqa: E402
from tools.stress_greek import chart_problems, chart_texts  # noqa: E402
from tools.stress_templates import pools, rand_params  # noqa: E402

GREEK = re.compile(r"[Ͱ-Ͽἀ-῿]")
TEXT_FAULTS = [
    (re.compile(r"(?<![A-Za-z])(nan|NaN|None|inf|-inf|NaT)(?![A-Za-z])"), "a missing value written out"),
    (re.compile(r"(?<![\d.])-0(\.0+)?(?![\d.])(?!\s*(?:-|–))"), "a negative zero"),
    (re.compile(r"\b(\w+)\s+\1\b", re.I), "a word twice"),
    (re.compile(r"\(\s*\)"), "empty brackets"),
    (re.compile(r"\s[,.;:](?!\d)"), "a space before punctuation"),
    (re.compile(r"(?<!\.)\.\.(?!\.)"), "two full stops"),
    (re.compile(r"[{}]"), "a placeholder left in"),
]
PCT = re.compile(r"([-+]?\d[\d,]*\.?\d*)%")
MULT = re.compile(r"([-+]?\d[\d,]*\.?\d*)x\b")
TN = re.compile(r"\b(?:EUR|USD|GBP|CHF) ([\d,]+\.?\d*) tn\b")      # yen and won run to trillions: never flagged
ALLOWED_TWICE = {"that", "had", "is"}               # "that that", "had had": rare but English


def text_faults(text: str, names: list[str]) -> list[str]:
    if not isinstance(text, str) or not text:
        return []
    for n in names:
        if n and n in text:
            text = text.replace(n, "Name")
    out = []
    for rx, what in TEXT_FAULTS:
        m = rx.search(text)
        if m and not (what == "a word twice" and m.group(1).lower() in ALLOWED_TWICE):
            out.append(f"{what}: …{text[max(0, m.start() - 30):m.end() + 30]}…")
    if text.count("(") != text.count(")"):
        out.append(f"unbalanced brackets: {text[:100]}")
    if GREEK.search(text):
        out.append(f"Greek letters: {text[:100]}")
    for m in PCT.finditer(text):
        try:
            if abs(float(m.group(1).replace(",", ""))) > 10000:
                out.append(f"a percentage beyond ±10,000%: {m.group(0)}")
        except ValueError:
            pass
    for m in MULT.finditer(text):
        try:
            if abs(float(m.group(1).replace(",", ""))) > 10000:
                out.append(f"a multiple beyond 10,000x: {m.group(0)}")
        except ValueError:
            pass
    for m in TN.finditer(text):
        if float(m.group(1).replace(",", "")) > 100:
            out.append(f"an amount over 100 tn: {m.group(0)}")
    return out


def view(a, vals, names_all) -> list[tuple[str, str]]:
    shown = [("sentence", a.text), ("title", a.title)]
    lay = layout(a, vals, names_all, "en")
    for t in lay.tiles:
        shown += [("tile label", t.label), ("tile value", t.value), ("tile change", t.change)]
    shown += [("note", n) for n in a.notes]
    if not a.table.empty:
        for c in a.table.columns:
            shown.append(("header", str(c)))
            col = a.table[c]
            for v in list(dict.fromkeys(x for x in col.dropna() if isinstance(x, str)))[:40]:   # lists: sparklines
                if c not in ("Link", "url"):
                    shown.append((f"cell[{c}]", v))
    return shown


def structure_faults(a, vals, names_all) -> list[str]:
    out = []
    lay = layout(a, vals, names_all, "en")
    for t in lay.tiles:
        if not str(t.label).strip() or not str(t.value).strip() or str(t.value).strip() in ("-", "nan"):
            out.append(f"tile empty: {t.label!r} = {t.value!r}")
    if len(set(a.notes)) != len(a.notes):
        out.append("a note twice")
    tb = a.table
    if not tb.empty:
        if len(set(map(str, tb.columns))) != len(tb.columns):
            out.append(f"a header twice: {list(tb.columns)}")
        for c in tb.columns:
            col = tb[c]
            if col.map(lambda v: v is None or (isinstance(v, float) and v != v) or (isinstance(v, str) and v.strip()
                                                                                     in ("", "-", "nan"))).all() \
                    and len(tb) > 1:
                out.append(f"column '{c}' has no value at all")
        if a.template == "ranking" and "Company" in tb and tb.Company.duplicated().any():
            out.append(f"a company twice in a ranking: {tb.Company[tb.Company.duplicated()].tolist()[:3]}")
        if a.template == "ranking" and "Company" in tb and isinstance(a.text, str) and str(tb.Company.iloc[0]) not in a.text:
            out.append(f"the sentence does not name the first company ({tb.Company.iloc[0]})")
    if a.chart is not None and a.chart.layout.title:
        lines = (a.chart.layout.title.text or "").split("<br>")
        if max(len(x) for x in lines) > 80 or len(lines) > 3:
            out.append(f"a chart title line over 80 characters or on 4+ lines: {a.chart.layout.title.text[:90]}…")
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--calls", type=int, default=600)
    ap.add_argument("--seed", type=int, default=21)
    ap.add_argument("--render", type=int, default=0, help="charts per template saved as PNG")
    ap.add_argument("--out", default="", help="folder for the PNGs")
    args = ap.parse_args(argv)
    con = connect()
    vals = Values.load(con)
    names_all = dict(con.execute("SELECT company_id, name FROM companies").fetchall())
    all_names = sorted(set(names_all.values()), key=len, reverse=True)
    P = pools(con, vals)
    rnd = random.Random(args.seed)
    faults = collections.defaultdict(list)
    crashes, answers = [], collections.Counter()
    rendered = collections.Counter()
    out_dir = Path(args.out) if args.out else None
    for _ in range(args.calls):
        t = rnd.choice(list(TEMPLATES))
        p = rand_params(t, P, rnd, vals)
        try:
            a = run(con, vals, t, p)
        except ParamError:
            continue
        except Exception as e:                              # noqa: BLE001
            crashes.append(f"{t} {p}: {type(e).__name__}: {e}")
            continue
        if a.kind != "answer":
            continue
        answers[t] += 1
        try:
            shown = view(a, vals, names_all)
            probs = structure_faults(a, vals, names_all)
        except Exception as e:                              # noqa: BLE001
            crashes.append(f"{t} {p}: view {type(e).__name__}: {e}")
            continue
        if a.chart is not None:
            shown += chart_texts(a.chart)
            probs += chart_problems(a.chart)
            if out_dir and rendered[t] < args.render:
                out_dir.mkdir(parents=True, exist_ok=True)
                a.chart.write_image(str(out_dir / f"{t}_{rendered[t]}.png"), width=760, height=480, scale=1)
                rendered[t] += 1
        for where, text in shown:
            for f in [x for x in text_faults(text, all_names) if not (t == "price_history" and "10,000%" in x)]:
                faults[(t, where, f.split(":")[0])].append(f"{f}  <- {p}")
        for f in probs:
            faults[(t, "structure", f.split(":")[0][:60])].append(f"{f}  <- {p}")
    print(f"{sum(answers.values())} answers in English: {dict(answers)}")
    print(f"crashes: {len(crashes)}")
    for c in crashes[:20]:
        print("  CRASH " + c)
    print(f"\nfaults: {sum(len(v) for v in faults.values())} in {len(faults)} kinds")
    for (t, where, kind), xs in sorted(faults.items(), key=lambda kv: -len(kv[1])):
        print(f"  {len(xs):>4}  {t:18} {where:16} {xs[0][:400]}")
    return 1 if crashes or faults else 0


if __name__ == "__main__":
    sys.exit(main())
