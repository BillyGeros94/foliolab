"""Stress test the Greek reader's view and the charts, without the language model (owner, 2026-11-30: "stress test
logical errors, irregular and not natural Greek, wrong Greek understanding of notation and financial terms, charts that
are not properly generated or presented").

    python tools/stress_greek.py [--calls 400] [--seed 11] [--render 0]

Three parts, nothing written to the data:
1. Understanding: Greek questions through the name resolver and the Greek measures the router is given; each case
   says which companies, countries, sectors and measures it must find.
2. The Greek view: random valid template calls on the real serving database, shown as the app shows them in Greek
   (tiles, chart title, axes, marks, trace names, categories, table headers and cells, notes, the Greek fallback
   text); every Latin-letter word that is not a name, code or allowed abbreviation is reported, and every number must
   be in Greek form (decimal comma).
3. Charts: each chart's ticks as the reader sees them (the axis range and step from plotly's own layout, formatted as
   the axis formats them): two neighbouring ticks with the same label, an axis or title without text, a trace without
   points, a value that is not finite. --render N saves N charts per template as PNG (Greek, light) to look at.
"""

import argparse
import collections
import math
import random
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent import i18n  # noqa: E402
from agent.catalog import TEMPLATES, ParamError, Values  # noqa: E402
from agent.compose import layout  # noqa: E402
from agent.data import connect  # noqa: E402
from agent.entities import Resolver  # noqa: E402
from agent.prompt import greek_measures  # noqa: E402
from agent.templates import run  # noqa: E402
from tools.stress_templates import pools, rand_params  # noqa: E402

# Latin words a Greek reader may see: codes, abbreviations, sources, units. Anything else in Latin letters that is not
# a company's name is English left untranslated.
ALLOWED = set("""
EUR USD GBP CHF SEK DKK NOK PLN JPY KRW CNY HKD CAD AUD TWD ISK CZK HUF RON BGN TRY ILS INR BRL MXN SGD ZAR NZD
P/E P/B P/S ROE EPS ESEF UKSEF SEC EDINET DART OpenDART XBRL IFRS GAAP US-GAAP J-GAAP K-IFRS IMF ECB Yahoo Finance
World Bank WEO GDP PPP ILO x pp mezzanine Fed CIK LEI ISIN
10-K 10-K/A 20-F 20-F/A 40-F 40-F/A 6-K 8-K
""".split())
LATIN_WORD = re.compile(r"[A-Za-z][A-Za-z\-/&.']*[A-Za-z]|[A-Za-z]")
ENGLISH_NUMBER = re.compile(r"\d\.\d")             # a decimal point: English number form in a Greek view


# ---- part 1: understanding --------------------------------------------------------------------------------------
# (question, expected): companies by a word of their name, countries, sectors, measures; None = not checked
UNDERSTANDING = [
    ("Πού βρίσκεται η Eurobank σε απόδοση ιδίων κεφαλαίων σε σχέση με τις άλλες ελληνικές τράπεζες;",
     {"companies": ["Eurobank"], "countries": ["GR"], "banks": True, "measures": ["roe"]}),
    ("Ποια ήταν τα καθαρά κέρδη της Εθνικής Τράπεζας το 2024;", {"companies": ["National Bank of Greece"],
                                                               "measures": ["net_income"]}),
    ("Έσοδα και καθαρό περιθώριο του ΟΤΕ από το 2021", {"companies": ["Hellenic Telecommunications"],
                                                       "measures": ["net_margin", "revenue"]}),
    ("Μερισματική απόδοση και Ρ/Ε του ΟΠΑΠ", {"companies": ["Allwyn"], "measures": ["dividend_yield", "pe"]}),
    ("Κεφαλαιοποίηση της Coca-Cola HBC", {"companies": ["Coca-Cola HBC"], "measures": ["market_value"]}),
    ("Ίδια κεφάλαια προς ενεργητικό των ελληνικών τραπεζών", {"countries": ["GR"], "banks": True,
                                                           "measures": ["equity_to_assets"]}),
    ("Υποχρεώσεις προς ίδια κεφάλαια της ΔΕΗ", {"companies": ["Public Power"], "measures": ["debt_to_equity"]}),
    ("Καθαρά έσοδα από τόκους της Τράπεζας Πειραιώς το 2024", {"companies": ["Piraeus"],
                                                            "measures": ["net_interest_income"]}),
    ("Λειτουργικά κέρδη της Motor Oil και των ΕΛΠΕ", {"companies": ["Motor Oil", "HELLENiQ"],
                                                    "measures": ["operating_income"]}),
    ("Επενδυτικές δαπάνες της Apple ως ποσοστό των εσόδων", {"companies": ["Apple"], "measures": ["capex", "revenue"]}),
    ("Ταμειακά διαθέσιμα της Microsoft", {"companies": ["Microsoft"], "measures": ["cash"]}),
    ("Κέρδη ανά μετοχή της Nvidia από το 2020", {"companies": ["NVIDIA"], "measures": ["eps_basic"]}),
    ("Κέρδη προ φόρων της Shell", {"companies": ["Shell"], "measures": ["profit_before_tax"]}),
    ("Λειτουργικές ταμειακές ροές της ASML", {"companies": ["ASML"], "measures": ["operating_cash_flow"]}),
    ("Σύνολο ενεργητικού της HSBC", {"companies": ["HSBC"], "measures": ["total_assets"]}),
    ("Δάνεια προς καταθέσεις των ιταλικών τραπεζών", {"countries": ["IT"], "banks": True,
                                                    "measures": ["loan_to_deposit"]}),
    ("Ποσοστό διανομής της Unilever", {"companies": ["Unilever"], "measures": ["payout_ratio"]}),
    ("Τιμή προς λογιστική αξία των ευρωπαϊκών τραπεζών", {"banks": True, "measures": ["pb"]}),
    ("Λειτουργικό περιθώριο των εταιρειών τεχνολογίας στις ΗΠΑ", {"countries": ["US"], "sectors": ["Technology"],
                                                                "measures": ["operating_margin"]}),
    ("Οι 10 μεγαλύτερες γερμανικές εταιρείες σε έσοδα", {"countries": ["DE"], "measures": ["revenue"]}),
    ("Πληθωρισμός στην Ελλάδα από το 2015", {"countries": ["GR"], "measures": []}),
    ("Πώς τα πήγε η Τράπεζα Κύπρου;", {"companies": ["Bank of Cyprus"], "measures": []}),
    ("Ποιες ελληνικές εταιρείες είχαν καθαρό περιθώριο πάνω από 10,5% το 2024;",
     {"countries": ["GR"], "measures": ["net_margin"]}),
    ("Έσοδα της Toyota σε γιεν", {"companies": ["Toyota"], "measures": ["revenue"]}),
    ("Η απόδοση των ιδίων κεφαλαίων της Alpha Bank σε σχέση με την Πειραιώς", {"companies": ["Alpha", "Piraeus"],
                                                                              "measures": ["roe"]}),
    ("Ποιο είναι το Ρ/Ε της Jumbo;", {"companies": ["Jumbo"], "measures": ["pe"]}),
    ("Μόχλευση της Μυτιληναίος (Metlen)", {"companies": ["Metlen"], "measures": ["debt_to_equity"]}),
    ("Κόστος κινδύνου της Eurobank", {"companies": ["Eurobank"], "measures": ["cost_of_risk"]}),
    ("Πωλήσεις της Inditex την τελευταία πενταετία", {"companies": ["Inditex"], "measures": ["revenue"]}),
    ("Καθαρές προμήθειες της Εθνικής", {"companies": ["National Bank of Greece"], "measures": ["net_fee_income"]}),
]


def understanding(con) -> list[str]:
    res, names = Resolver(con), dict(con.execute("SELECT company_id, name FROM companies").fetchall())
    out = []
    for q, want in UNDERSTANDING:
        r = res.resolve(q)
        got_names = [names.get(c, c) for c in r.companies]
        problems = []
        for w in want.get("companies", []):
            if not any(w.lower() in n.lower() for n in got_names):
                problems.append(f"company '{w}' not found (got {got_names or 'none'}"
                                f"{'; ambiguous ' + str([a['text'] for a in r.ambiguous]) if r.ambiguous else ''})")
        if "companies" in want and len(got_names) > len(want["companies"]):
            problems.append(f"extra companies {got_names}")
        for k in ("countries", "sectors"):
            for w in want.get(k, []):
                if w not in getattr(r, k):
                    problems.append(f"{k[:-1]} {w} not found (got {getattr(r, k)})")
        if want.get("banks") and not r.banks:
            problems.append("banks not read")
        if "measures" in want:
            got = sorted(x["measure"] for x in greek_measures(q))
            if got != sorted(want["measures"]):
                problems.append(f"measures {got}, want {sorted(want['measures'])}")
        out += [f"{q}\n      -> {p}" for p in problems]
    return out


# ---- part 2: the Greek view -------------------------------------------------------------------------------------
def english_words(text: str, names: list[str]) -> list[str]:
    """Latin-letter words left in a Greek text, after names and allowed codes are taken out."""
    if not isinstance(text, str) or not text:
        return []
    for n in names:
        if n and n in text:
            text = text.replace(n, " ")
    text = re.sub(r"https?://\S+", " ", text)
    return [w for w in LATIN_WORD.findall(text) if w not in ALLOWED and w.strip(".") not in ALLOWED]


def greek_view(a, vals, names_all) -> list[tuple[str, str]]:
    """(where, text) for everything the Greek reader sees of one answer, translated as the app translates it."""
    shown = []
    lay = layout(a, vals, names_all, "el")
    for t in lay.tiles:
        shown += [("tile label", t.label), ("tile value", t.value), ("tile change", t.change)]
    if lay.tiles:
        shown.append(("fallback text", i18n.fallback(lay.tiles)))
    for n in a.notes:
        shown.append(("note", i18n.note(n, "el")))
    if not a.table.empty:
        for c in a.table.columns:
            if c in ("Link",):
                continue
            shown.append(("header", i18n.header(c, "el")))
            col = a.table[c]
            if col.map(lambda v: isinstance(v, str)).any():
                for v in col.dropna().unique()[:30]:
                    if isinstance(v, str):
                        w = i18n.cell(v, "el")
                        if isinstance(w, str) and any(ch.isdigit() for ch in w) and not w.isdigit():
                            w = i18n.greek_number(w)
                        shown.append((f"cell[{c}]", w))
    return shown


def chart_texts(fig) -> list[tuple[str, str]]:
    out = []
    if fig.layout.title and fig.layout.title.text:
        out.append(("chart title", fig.layout.title.text))
    for ax in [k for k in fig.layout if str(k).startswith(("xaxis", "yaxis"))]:
        t = fig.layout[ax].title
        if t and t.text:
            out.append((f"{ax} title", t.text))
    for an in fig.layout.annotations or []:
        if an.text:
            out.append(("mark", an.text))
    for tr in fig.data:
        if getattr(tr, "name", None):
            out.append(("trace name", tr.name))
        for axis in ("x", "y"):
            v = getattr(tr, axis, None)
            if v is not None and len(v) and all(isinstance(x, str) for x in v):
                out += [(f"{axis} category", x) for x in list(v)[:30]]
    return out


# ---- part 3: chart checks -----------------------------------------------------------------------------------------
def _fmt(v: float, fmt: str | None) -> str:
    """A tick label as plotly's d3 format would write it (the formats our charts use)."""
    fmt = fmt or ""
    m = re.fullmatch(r",?\.(\d)%", fmt)
    if m:
        return f"{v * 100:.{int(m.group(1))}f}%"
    m = re.fullmatch(r",?\.(\d)f", fmt)
    if m:
        return f"{v:,.{int(m.group(1))}f}"
    return f"{v:.6g}"


def chart_problems(fig) -> list[str]:
    out = []
    if not (fig.layout.title and fig.layout.title.text):
        out.append("no title")
    if not fig.data:
        return out + ["no traces"]
    for tr in fig.data:
        for axis in ("x", "y"):
            v = getattr(tr, axis, None)
            if v is not None and len(v) and not isinstance(v[0], str):
                bad = [x for x in v if x is not None and isinstance(x, (int, float)) and not math.isfinite(x)]
                if bad:
                    out.append(f"trace '{tr.name}' has {len(bad)} non-finite {axis} values")
    try:
        full = fig.full_figure_for_development(warn=False)
    except Exception as e:                                  # noqa: BLE001
        return out + [f"could not lay out: {type(e).__name__}"]
    for ax in [k for k in full.layout if str(k).startswith(("xaxis", "yaxis"))]:
        a = full.layout[ax]
        if not a.visible or a.type not in ("linear",) or a.tickmode not in ("auto", None, "linear"):
            continue
        lo, hi = sorted(a.range)
        step = float(a.dtick) if a.dtick is not None else None
        if not step or step <= 0 or (hi - lo) / step > 60:
            continue
        start = math.ceil((lo - float(a.tick0 or 0)) / step) * step + float(a.tick0 or 0)
        ticks, x = [], start
        while x <= hi + 1e-12:
            ticks.append(x)
            x += step
        labels = [_fmt(t, a.tickformat) for t in ticks]
        dup = [labels[i] for i in range(1, len(labels)) if labels[i] == labels[i - 1]]
        if dup:
            out.append(f"{ax}: neighbouring ticks read the same ({', '.join(labels)})")
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--calls", type=int, default=400)
    ap.add_argument("--seed", type=int, default=11)
    ap.add_argument("--render", type=int, default=0, help="charts per template saved as PNG")
    ap.add_argument("--out", default="", help="folder for the PNGs")
    args = ap.parse_args(argv)
    con = connect()
    vals = Values.load(con)
    names_all = dict(con.execute("SELECT company_id, name FROM companies").fetchall())
    all_names = sorted(set(names_all.values()), key=len, reverse=True)
    i18n.keep_names(names_all.values())

    print("== 1. Greek understanding")
    u = understanding(con)
    print(f"{len(UNDERSTANDING)} questions; problems: {len(u)}")
    for x in u:
        print("  " + x)

    print("\n== 2-3. the Greek view and the charts")
    P = pools(con, vals)
    rnd = random.Random(args.seed)
    english = collections.Counter()
    english_where = collections.defaultdict(set)
    number_form, charts, crashes = [], [], []
    rendered = collections.Counter()
    out_dir = Path(args.out) if args.out else None
    answers = 0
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
        answers += 1
        try:
            view = greek_view(a, vals, names_all)
        except Exception as e:                              # noqa: BLE001
            crashes.append(f"{t} {p}: Greek view {type(e).__name__}: {e}")
            continue
        fig = None
        if a.chart is not None:
            import copy
            fig = i18n.figure(copy.deepcopy(a.chart), "el")
            view += chart_texts(fig)
        for where, text in view:
            for w in english_words(text, all_names):
                english[(where, w)] += 1
                if len(english_where[(where, w)]) < 2:
                    english_where[(where, w)].add(f"{t}: {text[:110]}")
            if where in ("tile value", "tile change", "fallback text", "note") and isinstance(text, str) \
                    and ENGLISH_NUMBER.search(re.sub(r"\d{1,2}\.\d{1,2}\.\d{4}|v\d+\.\d+|https?://\S+", "", text)):
                number_form.append(f"{t} {where}: {text[:110]}")
        if fig is not None:
            for prob in chart_problems(fig):
                charts.append(f"{t}: {prob}  [{(fig.layout.title.text or '')[:80]}]")
            if out_dir and rendered[t] < args.render:
                out_dir.mkdir(parents=True, exist_ok=True)
                fig.write_image(str(out_dir / f"{t}_{rendered[t]}.png"), width=760, height=440, scale=1)
                rendered[t] += 1
    print(f"{answers} answers shown in Greek; crashes {len(crashes)}")
    for c in crashes[:20]:
        print("  CRASH " + c)
    by_word = collections.Counter()
    for (where, w), n in english.items():
        by_word[w] += n
    print(f"\nEnglish words left in the Greek view: {len(by_word)} distinct")
    for (where, w), n in sorted(english.items(), key=lambda kv: -kv[1])[:80]:
        print(f"  {n:>4}  {where:16} {w!r:22} e.g. {sorted(english_where[(where, w)])[0]}")
    print(f"\nNumbers in English form: {len(number_form)}")
    for x in sorted(set(number_form))[:25]:
        print("  " + x)
    print(f"\nChart problems: {len(charts)}")
    for x in sorted(set(charts))[:40]:
        print("  " + x)
    return 1 if (u or crashes or english or number_form or charts) else 0


if __name__ == "__main__":
    sys.exit(main())
