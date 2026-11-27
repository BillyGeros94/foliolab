"""Corrections across a company's years: reported vs latest values, signs, scale, the balance sheet kept whole.

Part of the financials build: pipeline/build_financials.py runs the parts in order."""

import math

import pandas as pd

from pipeline.financials.common import RESTATED, _add_note, _num, _sign, eps_fits, unit_kind


NCI_CONCEPTS = ("NoncontrollingInterests", "MinorityInterest")
TOTAL_EQUITY_CONCEPTS = ("Equity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest")
PARENT_EQUITY_CONCEPTS = ("EquityAttributableToOwnersOfParent", "StockholdersEquity")


def correct_parent_equity(rows: list[dict], facts: pd.DataFrame) -> list[dict]:
    """Equity attributable to owners must be total equity minus minority interest. Some filers tag
    another line as the owners' equity (Aedas Homes 2023: 105m against total equity 970m and
    minorities 0.5m; Renta 4, SBB, Bonheur, Standard Life). The test uses the report's own three
    raw facts (owners' equity as tagged, total equity, minority interest): when the tagged figure is
    outside 0.5-1.5x of total equity and total minus minorities does not reproduce it, the figure
    is multiplied by (total - minorities) / tagged. Working with that ratio keeps every correction
    already made to the figure (a report tagged x1,000, a sign slip): raw facts alone would undo
    them (Afarak, Netcompany, Digital Bros). Done for the original and the latest figure
    separately, which can come from different reports (D37)."""
    if facts is None or facts.empty or "concept" not in facts:
        return rows
    f = facts[facts.concept.isin(NCI_CONCEPTS + TOTAL_EQUITY_CONCEPTS + PARENT_EQUITY_CONCEPTS)]
    if "dimensions" in f:
        f = f[f.dimensions.fillna("") == ""]
    if f.empty:
        return rows
    raw = {}
    for c, fid, e, v in zip(f.concept, f.filing_id, f.end, f.value):
        raw.setdefault((c, str(fid), str(e)[:10]), float(v))
    by_year, chosen_total = {}, {}
    for r in rows:
        by_year.setdefault(str(r["fiscal_year_end"])[:10], {})[r["metric"]] = r.get("value")
        if r["metric"] == "total_equity":
            for key, fkey in (("value_reported", "filing_id"), ("value_latest", "filing_id_latest")):
                v = r.get(key)
                if v is not None and pd.notna(v):
                    chosen_total[(str(r["fiscal_year_end"])[:10], str(r.get(fkey)))] = float(v)
    ni_split = {e: g["net_income"] / g["net_income_incl_minorities"] for e, g in by_year.items()
                if g.get("net_income") is not None and g.get("net_income_incl_minorities") and pd.notna(g.get("net_income"))
                and pd.notna(g.get("net_income_incl_minorities")) and g["net_income"] * g["net_income_incl_minorities"] > 0}
    for r in rows:
        if r["metric"] != "equity_parent" or "report_scale" in str(r.get("correction") or ""):
            continue    # a rescaled report can mix scales between tables (New Wave 2022): its ratios mislead
        end, concept = str(r["fiscal_year_end"])[:10], str(r.get("concept", "")).split(":")[-1]
        changed = False
        for key, fkey in (("value_reported", "filing_id"), ("value_latest", "filing_id_latest")):
            a, fid = r.get(key), str(r.get(fkey))
            p = raw.get((concept, fid, end))
            t = next((raw[(c, fid, end)] for c in TOTAL_EQUITY_CONCEPTS if (c, fid, end) in raw), None)
            # a report with no minority interest line has none (InflaRx, BlackRock Energy and Resources)
            has_n = any((c, fid, end) in raw for c in NCI_CONCEPTS)
            n = next((raw[(c, fid, end)] for c in NCI_CONCEPTS if (c, fid, end) in raw), 0.0)
            if a is None or pd.isna(a) or not p or not t:
                continue
            # the raw total must be the total equity the build chose from that report: a tag the
            # balance reconciliation rejected (Agilent: 'including minorities' -305m beside equity
            # 5.9bn; Pricer 2022 -732m beside +732m) must not rewrite the owners' figure
            ct = chosen_total.get((end, fid), by_year.get(end, {}).get("total_equity"))
            if ct is not None and pd.notna(ct) and abs(t - ct) > 0.005 * max(abs(ct), 1.0):
                continue
            if 0.5 <= p / t <= 1.5 or abs(t - n - p) <= 0.02 * abs(t):
                continue
            # without a minorities line the ratio test holds only for positive equity: with a deficit
            # the minorities can turn the sign (Masco 2023: owners -126m, minorities 224m, total 98m)
            if not has_n and not (p > 0 and t > 0):
                continue
            # minorities can sit under a company-specific tag (Heineken Holding: owners EUR 9.7bn of
            # EUR 21.9bn total, the rest Heineken N.V.'s other shareholders): without the standard
            # minorities line, only a clearly broken owners' figure (under 10% of total) is corrected
            if not has_n and 0.1 <= p / t <= 1.5:
                continue
            # nor when the year's profit shows minorities: their equity is simply under another tag
            # (Brookfield Renewable 2024: owners 3.6bn of 36.5bn, the rest Brookfield's other holders) (D91)
            if not has_n and minorities_in_profit(by_year.get(end, {})):
                continue
            # the profit split mirrors the equity split: when the owners' share of profit matches
            # the tagged owners' share of equity, the minorities are genuinely large (Heineken
            # Holding 2021: 0.44 of profit, 0.44 of equity) and the tagged figure stands
            split = ni_split.get(end)
            if split is not None and 0 < p / t < 1 and abs(split - p / t) <= 0.15:
                continue
            r[key] = a * (t - n) / p
            changed = True
        if changed:
            _add_note(r, "equity_parent = total equity - minority interest (the report's own facts)")
    return rows


def minorities_in_profit(year: dict, tol: float = 0.02) -> bool:
    """The year's income statement gives the minorities a share: net income and net income including
    minorities differ by more than 2%. Unknown (either missing) counts as no."""
    n, c = year.get("net_income"), year.get("net_income_incl_minorities")
    if n is None or c is None or pd.isna(n) or pd.isna(c):
        return False
    return abs(n - c) > tol * max(abs(c), 1.0)


def owners_equity_from_total(rows: list[dict], facts: pd.DataFrame) -> list[dict]:
    """Owners' equity taken from total equity (ifrs-full:Equity, for filers with no owners' line) is total
    equity minus the minorities' equity of the same report (D91). When the year's profit shows
    minorities and the report tags no minorities' equity, the figure is dropped: total equity would
    overstate the owners' (Brookfield Corp 2022: 142bn of which the owners' about 44bn). Works by ratio,
    (total - minorities) / total from the raw facts, so corrections already made to the figure stay."""
    targets = [r for r in rows if r.get("metric") == "equity_parent" and str(r.get("concept", "")) == "ifrs-full:Equity"]
    if not targets:
        return rows
    raw = {}
    if facts is not None and not facts.empty and "concept" in facts:
        f = facts[facts.concept.isin(NCI_CONCEPTS + ("Equity",))]
        if "dimensions" in f:
            f = f[f.dimensions.fillna("") == ""]
        for c, fid, e, v in zip(f.concept, f.filing_id, f.end, f.value):
            raw.setdefault((c, str(fid), str(e)[:10]), float(v))
    by_year = {}
    for r in rows:
        by_year.setdefault(str(r["fiscal_year_end"])[:10], {})[r["metric"]] = r.get("value")
    drop = []
    for r in targets:
        end = str(r["fiscal_year_end"])[:10]
        has_minorities = minorities_in_profit(by_year.get(end, {}))
        changed, unresolved = False, False
        for key, fkey in (("value_reported", "filing_id"), ("value_latest", "filing_id_latest")):
            a, fid = r.get(key), str(r.get(fkey))
            if a is None or pd.isna(a):
                continue
            n = next((raw[(c, fid, end)] for c in NCI_CONCEPTS if (c, fid, end) in raw), None)
            t = raw.get(("Equity", fid, end))
            if n is None or not t:
                unresolved = unresolved or has_minorities
                continue
            if n:
                r[key] = a * (t - n) / t
                changed = True
        if unresolved:
            drop.append(id(r))
            continue
        if changed:
            r["concept"] = "derived:ifrs-full:Equity-NoncontrollingInterests"
            r["derived"] = True
            _add_note(r, "owners' equity = total equity - minorities' equity of the same report (D91)")
    return [r for r in rows if id(r) not in drop]


def choose_value(rows: list[dict]) -> list[dict]:
    """The figure shown is the latest one the company published for that year: its restatement
    when a later report restated it, else the original (D23). Restated figures agree with Yahoo
    better on every metric (build 5: revenue errors 301 -> 169, net income 192 -> 134), and
    the original report can itself be wrong (Amper 2022, Nordic Financials 2024). The original
    stays in value_reported.

    A restatement changes an amount. When the later figure is the original's mirror image or zero
    where the original is not, the later report's comparative slipped (Pricer 2022 equity -732m vs
    +732m; Fast Ejendom 2023 cash 0 vs 41.9m): the original is shown. When the two differ by an
    exact power of ten, one of them slipped, and either can be the wrong one: the one shown is the
    one closer to the company's other years of that metric (Park Street 2022 net income 54.98m,
    not 54,980; Standard Chartered 2021 EPS $0.613 from the 2022 report, not 61.3 cents tagged
    as dollars in the 2021 report)."""
    others = {}
    for r in rows:
        v = r.get("value_reported")
        if v is not None and pd.notna(v) and v:
            others.setdefault(r.get("metric"), []).append((str(r.get("fiscal_year_end")), abs(float(v))))
    for r in rows:
        lat, rep = r.get("value_latest"), r.get("value_reported")
        has_lat, has_rep = lat is not None and pd.notna(lat), rep is not None and pd.notna(rep)
        kind = _slip(lat, rep) if has_lat and has_rep and rep else None
        if kind == "power_of_ten":
            ref = [v for e, v in others.get(r.get("metric"), []) if e != str(r.get("fiscal_year_end"))]
            if ref:
                med = math.log10(float(pd.Series(ref).median()))
                pick = lat if abs(math.log10(abs(lat)) - med) < abs(math.log10(abs(rep)) - med) else rep
            else:
                pick = rep
            r["value"] = pick
            _add_note(r, "power-of-ten dispute between reports: the figure in line with the company's other years shown")
        elif kind:
            r["value"] = rep
            _add_note(r, "latest_ignored: later report's figure is a slip (mirror or zero)")
        elif has_lat or has_rep:
            r["value"] = lat if has_lat else rep
        # neither: a figure the pipeline derived (D29) keeps its own value
    return rows


BALANCE_SHEET = ("total_assets", "total_liabilities", "total_equity", "temporary_equity", "equity_parent")


def _balances(vals: dict) -> bool | None:
    a, l, e = vals.get("total_assets"), vals.get("total_liabilities"), vals.get("total_equity")
    if any(v is None or pd.isna(v) for v in (a, l, e)) or not a:
        return None
    t = vals.get("temporary_equity")
    t = 0.0 if t is None or pd.isna(t) else t
    return bool(abs(a - l - t - e) <= 0.005 * abs(a))       # a plain bool: numpy's False is not False


def _original(r: dict):
    """The original report's figure. Rows the balance reconciliation rebuilt (D28) carry no
    value_reported; their value comes from one report, which is the original when the row's
    latest report is its own (Henry Schein 2016 mezzanine equity, Keurig Dr Pepper 2017 equity)."""
    rep = r.get("value_reported")
    if rep is not None and pd.notna(rep):
        return rep
    if r.get("filing_id_latest") == r.get("filing_id"):
        return r.get("value_latest")
    return None


def keep_balance_sheet_whole(rows: list[dict]) -> list[dict]:
    """A balance sheet is published whole, but choose_value takes each line's latest figure on its
    own, so one year's assets, liabilities and equity can come from different reports. Equity is
    the usual culprit: the statement of changes in equity carries it as an opening balance three
    or four years later, sometimes as a different total (CIK:1415404 2020: 17.4bn vs the balance
    sheet's 3.6bn). Final build: 162 years balanced in the original report and not as shown.
    When the original report's balance sheet adds up and the mix does not, the original report's
    balance-sheet figures are shown together."""
    years = {}
    for r in rows:
        # derived liabilities count too (FirstEnergy 2018: derived from the original report's own
        # equity); a derived row with no original figure leaves the original test undecided
        if r.get("metric") in BALANCE_SHEET:
            years.setdefault(str(r.get("fiscal_year_end")), []).append(r)
    for g in years.values():
        shown = _balances({r["metric"]: r.get("value") for r in g})
        original = _balances({r["metric"]: _original(r) for r in g})
        if shown is not None and not shown and original:
            for r in g:
                rep = _original(r)
                if rep is not None and pd.notna(rep) and r.get("value") != rep:
                    r["value"] = rep
                    _add_note(r, "balance sheet kept whole: the original report's figure (the latest figures came from different reports and did not add up)")
    return rows


def equity_sign_from_assets(rows: list[dict]) -> list[dict]:
    """choose_value keeps the original when a later report shows the mirror image (D23). For
    equity that is wrong when the original sign makes equity larger than total assets, i.e.
    negative liabilities: the later report corrected a sign slip (R8 Capital 2023: equity
    +2.43m on assets of 0.75m; the next report shows -2.43m)."""
    assets = {str(r["fiscal_year_end"]): r.get("value") for r in rows if r.get("metric") == "total_assets"}
    for r in rows:
        if r.get("metric") not in ("total_equity", "equity_parent"):
            continue
        a, v, lat = assets.get(str(r["fiscal_year_end"])), r.get("value"), r.get("value_latest")
        if a is None or pd.isna(a) or v is None or pd.isna(v) or lat is None or pd.isna(lat):
            continue
        if v > a > 0 and lat < 0 and abs(lat + v) <= 0.005 * abs(v):
            r["value"] = lat
            _add_note(r, "equity sign from the later report: the original's sign made equity exceed total assets")
            if r["metric"] == "total_equity":
                # liabilities the reconciliation derived from the wrong-signed equity follow it
                end = str(r["fiscal_year_end"])
                same = {x["metric"]: x for x in rows if str(x["fiscal_year_end"]) == end}
                tl, te = same.get("total_liabilities"), same.get("temporary_equity")
                if tl and str(tl.get("concept", "")).startswith("derived:"):
                    t = te.get("value") if te and te.get("value") is not None and pd.notna(te.get("value")) else 0.0
                    tl["value"] = a - t - lat
                    _add_note(tl, "re-derived after the equity sign was taken from the later report")
    return rows


def owners_equity_without_minorities(rows: list[dict]) -> list[dict]:
    """Companies without minorities often tag only total equity. When the year's profit shows no
    minorities' share (net income = net income including minorities within 0.5%), owners' equity
    is total equity (D46). With a minorities' share in profit nothing is derived: minorities may
    sit under a company-specific tag (Heineken Holding)."""
    ok = lambda x: x is not None and pd.notna(x)
    # owners' equity tagged 0 next to non-zero total equity is a tagging slip (BlackRock Energy and
    # Resources 2024): treated as missing
    totals = {str(r["fiscal_year_end"]): r.get("value") for r in rows if r.get("metric") == "total_equity"}
    rows = [r for r in rows if not (r.get("metric") == "equity_parent" and r.get("value") == 0
                                    and ok(totals.get(str(r["fiscal_year_end"]))) and totals[str(r["fiscal_year_end"])] != 0)]
    years = {}
    for r in rows:
        years.setdefault(str(r["fiscal_year_end"]), {})[r.get("metric")] = r
    out = list(rows)
    for g in years.values():
        t, n, c = g.get("total_equity"), g.get("net_income"), g.get("net_income_incl_minorities")
        if "equity_parent" in g or not (t and n and c) or not all(ok(x.get("value")) for x in (t, n, c)):
            continue
        if abs(n["value"] - c["value"]) > 0.005 * max(abs(c["value"]), 1.0):
            continue
        out.append({**t, "metric": "equity_parent", "concept": "derived:total_equity (no minorities' share in profit)", "derived": True,
                    "correction": (t.get("correction") + "; " if t.get("correction") else "") + "owners' equity = total equity: no minorities' share in the year's profit (D46)"})
    return out


def _slip(lat: float, rep: float) -> str | None:
    if lat == 0:
        return "zero"
    if abs(lat + rep) <= 0.005 * abs(rep):
        return "mirror"
    k = math.log10(abs(lat / rep))
    # within 5% of a power of ten: a scale slip, possibly on top of a small restatement
    # (Enervit 2022 net income 4,005 thousand later vs 4,164,907 originally)
    return "power_of_ten" if round(k) != 0 and abs(k - round(k)) < math.log10(1.05) else None


def ignore_misdated_comparatives(rows: list[dict]) -> list[dict]:
    """A later report can put a comparative in the wrong year column (Oxford Instruments' FY2024
    report dates its FY2023 balance sheet 2022-03-31; Gentian's later reports give 2024's profit
    of 45.3m for 2022 and 2023). Then year Y's "restated" latest value is exactly another year's
    own reported figure of a LATER year (1-3 years on). An exact match of such an amount is not a
    restatement: the later value is ignored and the own report's value kept (D31). Not applied to
    round numbers (under 3 significant digits) or values within 2% of the own figure: there an
    exact match can be chance (capex 25.3m reported, 25,000,000 in a later report in millions)."""
    by = {}
    for r in rows:
        by.setdefault(r["metric"], {})[r["fiscal_year_end"]] = r
    for metric, years in by.items():
        own = {y: r.get("value_reported") for y, r in years.items()
               if r.get("value_reported") is not None and pd.notna(r.get("value_reported"))}
        for y, r in years.items():
            if unit_kind(r.get("unit", "")) != "currency" or not r.get("restated"):
                continue
            lat, rep = r.get("value_latest"), r.get("value_reported")
            if not lat or abs(lat) < 1000 or rep is None or pd.isna(rep):
                continue
            if abs(lat / rep - 1) <= 0.02 if rep else True:          # a rounding of the own figure: harmless
                continue
            if len(f"{abs(lat):.0f}".rstrip("0")) < 3:                  # 25,000,000: round numbers repeat by chance
                continue
            # only a LATER year's figure, 1-3 years on: a later report dates its own column too early
            other = next((y2 for y2, v in own.items() if 0 < (y2 - y).days <= 3 * 366 + 7 and v == lat), None)
            if other is not None:
                r.update(value_latest=rep, filing_id_latest=r["filing_id"], restated=False)
                _add_note(r, f"latest value {lat:,.0f} ignored: it is {other}'s own figure (mis-dated comparative)")
    return rows


def _ni_sign_wrong(a, b, e, p) -> bool:
    """Net income `a` against including-minorities `b`, EPS `e` and profit before tax `p` of one
    filing. Opposite signs alone are not enough: minorities can earn more than the parent loses
    (AES 2023, MGM 2014, NKT's hybrid capital). With EPS: flip when EPS sides with `b`. Without
    EPS, profit before tax is the witness, but only for a near mirror image (|a/b| 0.85-1.15):
    a genuine minority share of about twice the parent's result is rare (Digital Bros, Solmate)."""
    if not (a and b) or _sign(a) != -_sign(b):
        return False
    r = abs(a / b)
    if e:
        return _sign(e) == _sign(b) and 0.5 <= r <= 1.5
    return bool(p) and _sign(p) == _sign(b) and 0.85 <= r <= 1.15


def correct_net_income_sign(rows: list[dict]) -> list[dict]:
    """A net income tag with the wrong sign (an ESEF debit/credit slip) is flipped, separately for
    the reported and the latest value, which can come from different filings (`_ni_sign_wrong`).
    Two cross-filing rules, because a filing's EPS can itself be wrong (in cents, or sign-slipped):
    - keep: the other filing gives the same net income and its own EPS agrees (Gem Diamonds 2023:
      the FY2024 report repeats -2.1m but with EPS +1.5 in cents; the FY2023 report is right);
    - flip: the other filing gives the mirror image and agrees with its own including-minorities
      figure, while this one does not (Nostrum 2022: +116m next to EPS 690, later report -116m).
    Anything else is left for check_financials."""
    by_end = {}
    for r in rows:
        by_end.setdefault(r["fiscal_year_end"], {})[r["metric"]] = r
    keys = ("value_reported", "value_latest")
    for m in by_end.values():
        ni, nic = m.get("net_income"), m.get("net_income_incl_minorities")
        eps, pbt = m.get("eps_basic"), m.get("profit_before_tax")
        if not (ni and nic) or "sign confirmed" in str(ni.get("correction") or ""):
            continue
        a = {k: (None if ni.get(k) is None or pd.isna(ni.get(k)) else float(ni[k])) for k in keys}
        b = {k: _num(nic, k) for k in keys}
        e = {k: _num(eps, k) for k in keys}
        wrong = {k: _ni_sign_wrong(a[k], b[k], e[k], _num(pbt, k)) for k in keys}
        same = lambda x, y: bool(x and y) and abs(x - y) <= 0.005 * abs(y)
        for k, o in (keys, keys[::-1]):
            if wrong[k] and not wrong[o] and same(a[k], a[o]) and e[o] and _sign(e[o]) == _sign(a[o]):
                wrong[k] = False
            elif (not wrong[k] and not wrong[o] and same(a[k], -a[o] if a[o] else None)
                  and _sign(a[o]) == _sign(b[o]) and _sign(a[k]) == -_sign(b[k] or 0)):
                wrong[k] = True
        flipped = False
        for k in keys:
            if wrong[k]:
                ni[k] = -a[k]
                flipped = True
        if flipped:
            ni["value"] = ni["value_reported"] if a["value_reported"] is not None else ni["value_latest"]
            ni["correction"] = f"{ni['correction']}; sign_flipped" if ni.get("correction") else "sign_flipped"
            continue
        # the including-minorities figure as the mirror image of a net income its EPS confirms
        # (Almirall 2021: -40.9m and +40.9m; FAES 2021: 83.2m and -83.2m): that tag slipped (D37)
        mirrored = False
        for k in keys:
            if (a[k] and b[k] and e[k] and _sign(e[k]) == _sign(a[k]) and _sign(b[k]) == -_sign(a[k])
                    and abs(a[k] + b[k]) <= 0.01 * abs(a[k])):
                nic[k] = -b[k]
                mirrored = True
        if mirrored:
            nic["value"] = nic["value_reported"] if b["value_reported"] is not None else nic["value_latest"]
            _add_note(nic, "sign_flipped (mirror of net income, EPS agrees)")
    return rows


POWERS = (10.0, 100.0, 1e3, 1e6, 0.1, 0.01, 1e-3, 1e-6)


def scale_factor(own: float, ref: float) -> float | None:
    """The power of ten that turns `own` into `ref` (within 3%), else None."""
    if not own or not ref:
        return None
    r = ref / own
    return next((k for k in POWERS if abs(r / k - 1) < 0.03), None)


def correct_report_scale(rows: list[dict], yahoo_assets: dict) -> list[dict]:
    """A report tagged with the wrong scale (amounts in thousands marked as units, or x10)
    makes EVERY amount of that report wrong - its own year AND the prior-year comparatives that
    other years take as value_latest. So the scale factor is decided per FILING, newest year
    first, and applied wherever that filing's numbers are used.

    The factor for a report is found on total assets against two references: Yahoo, and the
    same figure in a later report (itself already corrected, since newer years go first). It is
    applied only when a reference shows an exact power of ten and no reference agrees with the
    report. A report whose own EPS x shares matches its net income is internally consistent:
    then a later report alone cannot overrule it, only Yahoo can."""
    by_end = {}
    for r in rows:
        by_end.setdefault(r["fiscal_year_end"], []).append(r)
    filing_k = {}
    for end in sorted(by_end, reverse=True):
        group = by_end[end]
        ta = next((r for r in group if r["metric"] == "total_assets" and r.get("value_reported")), None)
        if ta is None:
            continue
        own, fid = ta["value_reported"], ta.get("filing_id")
        refs = {}
        later = ta.get("filing_id_latest")
        if ta.get("value_latest") and later and later != fid:
            refs["later report"] = ta["value_latest"] * filing_k.get(later, 1.0)
        y = next((v for d, v in yahoo_assets.items() if abs((pd.Timestamp(d) - pd.Timestamp(end)).days) <= 7), None)
        if y:
            refs["Yahoo"] = y
        g = {r["metric"]: r for r in group}
        if "Yahoo" not in refs and all(k in g for k in ("eps_basic", "shares_weighted_basic", "net_income")) and \
                eps_fits(g["eps_basic"]["value"], g["shares_weighted_basic"]["value"], g["net_income"]["value"]):
            continue        # the report is internally consistent; a later report alone cannot overrule it
        factors = {name: scale_factor(own, v) for name, v in refs.items()}
        found = [(n, k) for n, k in factors.items() if k]
        agrees = [n for n, v in refs.items() if abs(v / own - 1) <= 0.02]
        if not found or agrees or len({k for _, k in found}) > 1:
            continue
        k = found[0][1]
        filing_k[fid] = k
        label = f"report_scale_x{k:g} (vs {' and '.join(n for n, _ in found)})"
        for r in group:
            if r.get("value_source") == "own_report" and r.get("filing_id") == fid and unit_kind(r["unit"]) == "currency":
                r["value"] = r["value"] * k
                r["value_reported"] = r["value_reported"] * k if r.get("value_reported") is not None else None
                r["correction"] = (r.get("correction") + "; " if r.get("correction") else "") + label
    # the same filings also supplied value_latest of other years (their comparatives)
    for r in rows:
        k = filing_k.get(r.get("filing_id_latest"))
        if k and r.get("value_latest") is not None and unit_kind(r["unit"]) == "currency":
            r["value_latest"] = r["value_latest"] * k
            if r.get("filing_id_latest") != r.get("filing_id"):
                r["correction"] = (r.get("correction") + "; " if r.get("correction") else "") + f"value_latest_scale_x{k:g}"
        if r.get("value_reported") and r.get("value_latest") is not None:
            r["restated"] = bool(abs(r["value_latest"] / r["value_reported"] - 1) > RESTATED)
    return rows


def validate_derived_revenue(rows: list[dict], yahoo_revenue: dict, dropped: list) -> list[dict]:
    """Revenue summed from sub-lines (goods / services / other) is only right when those lines
    ARE the total. When a filer tags its total under a company-specific tag, the sum is a
    fragment (2-25% of the truth was seen). So a derived revenue is kept only when Yahoo
    confirms it for that year (2%), or - with no Yahoo figure that year - when the same formula
    was confirmed in another year. Everything dropped is listed for review."""
    def yahoo_for(end):
        return next((v for d, v in yahoo_revenue.items() if abs((pd.Timestamp(d) - pd.Timestamp(end)).days) <= 7), None)
    derived = [r for r in rows if r["metric"] == "revenue" and str(r.get("concept", "")).startswith("derived:")]
    confirmed = {r["concept"] for r in derived if yahoo_for(r["fiscal_year_end"]) and r["value"]
                 and abs(r["value"] / yahoo_for(r["fiscal_year_end"]) - 1) <= 0.02}
    keep = []
    for r in rows:
        if r in derived:
            y = yahoo_for(r["fiscal_year_end"])
            ok = (y and r["value"] and abs(r["value"] / y - 1) <= 0.02) or (not y and r["concept"] in confirmed)
            if not ok:
                dropped.append({"fiscal_year_end": r["fiscal_year_end"], "concept": r["concept"], "value": r["value"], "yahoo": y})
                continue
        keep.append(r)
    return keep
