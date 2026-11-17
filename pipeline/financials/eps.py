"""Earnings per share and share counts (D33, D36, D48).

Part of the financials build: pipeline/build_financials.py runs the parts in order."""

import math

import pandas as pd

from pipeline.financials.common import _add_note, _num, _refresh_value, _sign, currency_of, eps_fits, log
from pipeline.financials.yahoo import shares_in_year, split_factors
from pipeline.hints import DateLike


SHARE_FACTORS = ((1e3, "shares_x1000"), (1e6, "shares_x1000000"), (1e-3, "shares_div1000"), (1e-6, "shares_div1000000"))


def correct_share_scale(rows: list[dict]) -> list[dict]:
    """Filers sometimes tag share counts in thousands or millions as if they were units (or the
    reverse), or EPS in cents. Then EPS x shares / net income is off by an exact power of ten.
    Only cases where exactly ONE factor makes the three agree (25%: the factors are 100x apart, and net
    income may include preference dividends) are corrected, and every
    correction is recorded in `correction`. Runs after correct_report_scale, so net income is
    already on the right scale."""
    by_key = {}
    for r in rows:
        r.setdefault("correction", "")
        by_key.setdefault(r["fiscal_year_end"], {})[r["metric"]] = r
    for end, m in by_key.items():
        eps, sh, ni = m.get("eps_basic"), m.get("shares_weighted_basic"), m.get("net_income")
        if not (eps and sh and ni):
            continue
        # one filing at a time (D31): shares from a later report next to EPS from the own report
        # hid Atrium Ljungberg's shares in thousands (a 5:1 split in between)
        for key in ("value_reported", "value_latest"):
            s = sh.get(key)
            if s is None or pd.isna(s):
                # no share count in this filing: if the other filing's three figures agree, its share
                # count is trusted and only this filing's EPS can be off (5493008GYHJL9PWTC395 2023:
                # own EPS 1,060, the later report 1.06 with matching shares and net income)
                o = "value_latest" if key == "value_reported" else "value_reported"
                so, eo, no = sh.get(o), _num(eps, o), _num(ni, o)
                e, n = eps.get(key), _num(ni, key)
                if so is None or pd.isna(so) or e is None or pd.isna(e) or not (eo and no and n) \
                        or not eps_fits(eo, so, no) or eps_fits(e, so, n):
                    continue
                fixes = [(k, label) for k, label in ((0.01, "eps_in_cents_div100"), (0.001, "eps_div1000"))
                         if eps_fits(e * k, so, n, tol=0.05)]
                if len(fixes) == 1:
                    k, label = fixes[0]
                    eps[key] = e * k
                    _add_note(eps, f"{label} ({key}; shares from the other filing)")
                continue
            e, n = _num(eps, key), _num(ni, key)
            if e is not None and s == e:           # Altareit 2022: the EPS figure tagged as the share count
                sh[key] = None
                _add_note(sh, f"{key}: shares_tag_held_eps (dropped)")
                continue
            if not (e and n) or eps_fits(e, s, n):
                continue
            # 50%: net income can include preferred or hybrid dividends (Fifth Third 2009: TARP;
            # Genova: hybrid bonds); the factors are 1000x apart, so one still stands out
            fixes = [(sh, k, label) for k, label in SHARE_FACTORS if eps_fits(e, s * k, n, tol=0.5)]
            fixes += [(eps, k, label) for k, label in ((0.01, "eps_in_cents_div100"),) if eps_fits(e * k, s, n, tol=0.5)]
            if len(fixes) != 1:
                continue
            row, k, label = fixes[0]
            if row.get(key) is not None and pd.notna(row[key]):
                row[key] = row[key] * k
            if label not in row["correction"]:
                _add_note(row, label)
        for r in (sh, eps):
            _refresh_value(r)
    return [r for r in rows if r.get("value") is not None and not (isinstance(r["value"], float) and pd.isna(r["value"]))
            or r["metric"] != "shares_weighted_basic"]


def derived_net_income_by_eps(rows: list[dict]) -> list[dict]:
    """A derived net income (profit - minorities' share) can disagree between the original and the
    latest report because one of them tags the minorities' share with the wrong sign, and either
    can be the wrong one (Freeport 2017: the original's $2,373m is wrong, the later report's
    $1,817m matches EPS $1.25 x 1,447m shares; 2019: the original's -$239m is right). EPS is
    stated separately, so EPS x shares decides: the candidate within 5% of it is shown."""
    years = {}
    for r in rows:
        years.setdefault(str(r["fiscal_year_end"]), {})[r.get("metric")] = r
    ok = lambda x: x is not None and pd.notna(x)
    for g in years.values():
        n, e, s = g.get("net_income"), g.get("eps_basic"), g.get("shares_weighted_basic")
        if not (n and e and s) or not str(n.get("concept", "")).startswith("derived:"):
            continue
        rep, lat = n.get("value_reported"), n.get("value_latest")
        if not (ok(rep) and ok(lat) and ok(e.get("value")) and ok(s.get("value"))) or abs(rep - lat) <= 0.02 * abs(rep):
            continue
        target = e["value"] * s["value"]
        fit = [v for v in (lat, rep) if abs(v - target) <= 0.05 * abs(target)]
        if len(fit) == 1 and n.get("value") != fit[0]:
            n["value"] = fit[0]
            _add_note(n, "derived net income: the original and the later report disagree; the one matching EPS x shares shown")
    return rows


def per_share_slips(rows: list[dict]) -> list[dict]:
    """Two per-share tagging slips. A share count of 0 is not a count (Tarczynski 2021-22: EPS
    8.43 on PLN 95.6m profit): dropped. EPS tagged without its minus sign: when EPS x shares is
    the mirror of net income and every profit line of the year (net income, including minorities,
    before tax) is on net income's side, EPS takes net income's sign (Bally's Intralot 2025,
    Wiener Privatbank 2025; PLC 2022 tags diluted EPS -0.61 next to basic +0.61)."""
    rows = [r for r in rows if not (r.get("metric") == "shares_weighted_basic" and r.get("value") == 0)]
    years = {}
    for r in rows:
        years.setdefault(str(r["fiscal_year_end"]), {})[r.get("metric")] = r
    ok = lambda x: x is not None and pd.notna(x)
    for g in years.values():
        e, s, n = g.get("eps_basic"), g.get("shares_weighted_basic"), g.get("net_income")
        if not (e and s and n) or not all(ok(x.get("value")) for x in (e, s, n)) or not n["value"]:
            continue
        ni = n["value"]
        if abs(e["value"] * s["value"] + ni) > 0.05 * abs(ni):
            continue
        others = [g[m]["value"] for m in ("net_income_incl_minorities", "profit_before_tax") if m in g and ok(g[m].get("value")) and g[m]["value"]]
        if any(_sign(v) != _sign(ni) for v in others):
            continue
        for m in ("eps_basic", "eps_diluted"):
            r = g.get(m)
            if r and ok(r.get("value")) and r["value"] and _sign(r["value"]) != _sign(ni):
                r["value"] = -r["value"]
                _add_note(r, "sign_flipped: EPS tagged without its sign (EPS x shares is the mirror of net income; every profit line agrees)")
    return rows


def _shown_report(r: dict):
    """The report a shown figure comes from: the latest report's when it shows the latest value."""
    v, lat = r.get("value"), r.get("value_latest")
    return r.get("filing_id_latest") if lat is not None and pd.notna(lat) and v == lat else r.get("filing_id")


def keep_per_share_basis_whole(rows: list[dict]) -> list[dict]:
    """EPS and the share count shown for a year can come from different reports, and so on
    different bases when a split or reverse split came in between (Viridien 2023: EPS 1.81 from
    the report after its 1:100 reverse split, 713m shares from the report before; AQ Group 2023:
    EPS before its 5:1 split, shares after). When EPS x shares misses net income by more than 5%
    and one report's own pair (the latest's, else the original's) reconciles, that pair is shown."""
    years = {}
    for r in rows:
        if r.get("metric") in ("eps_basic", "eps_diluted", "shares_weighted_basic", "net_income"):
            years.setdefault(str(r["fiscal_year_end"]), {})[r["metric"]] = r
    ok = lambda x: x is not None and pd.notna(x)
    for g in years.values():
        e, s, n, d = g.get("eps_basic"), g.get("shares_weighted_basic"), g.get("net_income"), g.get("eps_diluted")
        if not (e and s and n) or not all(ok(x) for x in (e.get("value"), s.get("value"), n.get("value"))) or not n["value"]:
            continue
        # EPS is printed rounded (to the cent): half a cent per share is within the fit
        fits = lambda ev, sv: abs(ev * sv - n["value"]) <= max(0.05 * abs(n["value"]), 0.005 * abs(sv))
        if fits(e["value"], s["value"]):
            continue
        # only a pair mixed from two reports: one report's own pair can differ from net income for
        # good reasons (Genius Sports 2020: EPS on the loss to common after preferred items)
        if _shown_report(e) == _shown_report(s):
            continue
        for src, fid in (("value_latest", "filing_id_latest"), ("value_reported", "filing_id")):
            ev, sv = e.get(src), s.get(src)
            if ok(ev) and ok(sv) and e.get(fid) == s.get(fid) and fits(ev, sv):
                note = f"per-share basis kept whole: EPS and shares from one report ({'latest' if src == 'value_latest' else 'original'})"
                pairs = [(e, ev), (s, sv)] + ([(d, d.get(src))] if d and ok(d.get(src)) else [])
                for r, v in pairs:
                    if r.get("value") != v:
                        r["value"] = v
                        _add_note(r, note)
                break
    return rows


EPS_FACTORS = ((100, "eps_in_pence_div100"), (1000, "eps_div1000"), (1e5, "eps_div100000"), (1e6, "eps_div1000000"),
               (1e8, "eps_div100000000"), (0.01, "eps_x100"), (0.001, "eps_x1000"))


def correct_eps_vs_yahoo(rows: list[dict], yahoo_eps: dict) -> list[dict]:
    """EPS in a filing WITHOUT a share count cannot be checked by correct_share_scale. Filers tag
    EPS on the wrong scale: pence as pounds (Aviva 2024: 23.6 for 23.6p), thousandths (Brunello
    Cucinelli 2025: 1,986.5), millions (NatWest, Vodafone), or 100x too small (TotalEnergies 2022).
    A figure is rescaled only when exactly one factor makes it agree (10%) with Yahoo's basic EPS
    of the same year in the same currency; without that, net income / EPS against Yahoo's basic
    average share count (25%), and then only downwards (D33).

    Yahoo adjusts past EPS for later share consolidations, a filing does not: a 1-for-100 reverse
    split looks exactly like EPS 100x too small. So EPS is raised only when the company's own
    years that agree with Yahoo show the share count the raised figure implies (within 1.5x);
    after a reverse split those years do not exist. A year Yahoo does not cover gets one narrow
    fallback: a GBP figure 100x too large against Yahoo's share count of a year at most two away
    (Travis Perkins 2021: 120.3 for 120.3p)."""
    if not yahoo_eps:
        return rows
    by_end = {}
    for r in rows:
        by_end.setdefault(r["fiscal_year_end"], {})[r["metric"]] = r
    ydates = {pd.Timestamp(d): v for d, v in yahoo_eps.items()}

    def yahoo_year(end):
        return next((v for d, v in ydates.items() if abs((d - pd.Timestamp(end)).days) <= 7), None)

    def figures(m, key):
        e, n = _num(m["eps_basic"], key) if m.get("eps_basic") else None, _num(m["net_income"], key) if m.get("net_income") else None
        return (e, n) if e and n else (None, None)
    # share counts implied by the company's years whose EPS agrees with Yahoo as it stands
    confirmed = []
    for end, m in by_end.items():
        y = yahoo_year(end)
        e, n = figures(m, "value_reported")
        if y and e and y.get("Basic EPS") and y.get("currency") == currency_of(m["eps_basic"].get("unit", ""))                 and abs(e / y["Basic EPS"] - 1) <= 0.10:
            confirmed.append(abs(n / e))
    own = float(pd.Series(confirmed).median()) if confirmed else None
    for end, m in by_end.items():
        ni = m.get("net_income")
        if m.get("shares_weighted_basic"):
            continue
        t = pd.Timestamp(end)
        y = yahoo_year(end)
        near = None
        if y is None:
            close = sorted((abs((d - t).days), d) for d, v in ydates.items() if v.get("Basic Average Shares"))
            near = ydates[close[0][1]] if close and close[0][0] <= 2 * 366 + 7 else None
            if near is None:
                continue
        for metric, ykey in (("eps_basic", "Basic EPS"), ("eps_diluted", "Diluted EPS")):
            r = m.get(metric)
            if not r:
                continue
            for key in ("value_reported", "value_latest"):
                e = r.get(key)
                if e is None or pd.isna(e) or e == 0:
                    continue
                n = _num(ni, key) if ni else None
                if y is not None:
                    yeps, ysh = y.get(ykey) or y.get("Basic EPS"), y.get("Basic Average Shares")
                    if y.get("currency") != currency_of(r.get("unit", "")):
                        yeps = None         # Yahoo's EPS in another currency: only the share count can tell
                    factors, src = EPS_FACTORS, "vs Yahoo"
                    if not yeps:
                        factors = [f for f in EPS_FACTORS if f[0] > 1]
                else:
                    if currency_of(r.get("unit", "")) != "GBP":
                        continue
                    yeps, ysh = None, near.get("Basic Average Shares")
                    factors, src = EPS_FACTORS[:1], "vs Yahoo's share count of a nearby year"

                def fits(k):
                    if yeps:
                        return abs(e / k / yeps - 1) <= 0.10
                    return bool(n and ysh) and abs(abs(n / (e / k)) / ysh - 1) <= 0.25
                if fits(1):
                    continue
                found = [(k, label) for k, label in factors if fits(k)]
                if len(found) != 1:
                    continue
                k, label = found[0]
                if k < 1 and not (own and n and 1 / 1.5 <= abs(n / (e / k)) / own <= 1.5):
                    continue                # could be a later reverse split: Yahoo's EPS is adjusted for it
                r[key] = e / k
                if label not in r["correction"]:
                    _add_note(r, f"{label} ({src})")
            _refresh_value(r)
    return rows
EPS_SHARE_FACTORS = (100, 1000, 1e4, 1e5, 1e6, 1e8, 0.01, 0.001, 1e-4, 1e-5, 1e-6)


def correct_eps_vs_shares(rows: list[dict], shares: pd.Series) -> list[dict]:
    """EPS of a year without the filing's own share count, checked against the shares the company
    actually had that year (Yahoo, unadjusted). Net income / EPS within 1.6x of it: right. Exactly
    one power of ten making it fit: a unit slip, rescaled (Energean 2021-23 tagged cents / 100,
    Smith & Nephew 2021 59.8 cents as dollars, SSP pence as pounds). A real split moves the share
    count with it, so it is not mistaken for a slip (Tesla before 2020, DIA before 2024) (D37)."""
    if shares is None or shares.empty:
        return rows
    by_end = {}
    for r in rows:
        by_end.setdefault(r["fiscal_year_end"], {})[r["metric"]] = r
    for end, m in by_end.items():
        ni = m.get("net_income")
        if not ni or m.get("shares_weighted_basic"):
            continue
        sh = shares_in_year(shares, end)
        if not sh:
            continue
        for metric in ("eps_basic", "eps_diluted"):
            r = m.get(metric)
            if not r:
                continue
            changed = False
            for key in ("value_reported", "value_latest"):
                e, n = r.get(key), _num(ni, key)
                if e is None or pd.isna(e) or not e or not n:
                    continue
                fit = lambda k: 1 / 1.6 <= abs(n / (e / k)) / sh <= 1.6
                if fit(1):
                    continue
                found = [k for k in EPS_SHARE_FACTORS if fit(k)]
                if len(found) == 1:
                    r[key] = e / found[0]
                    changed = True
            if changed:
                _add_note(r, "eps_rescaled_vs_share_count (Yahoo shares that year)")
                _refresh_value(r)
    return rows


def share_counts(m: dict, end: DateLike, shares: pd.Series | None, splits: pd.Series | None) -> list[float]:
    """The share counts a year's EPS can imply: the filing's own weighted average; else Yahoo's
    count that year under each later split (a later report restates EPS per new share)."""
    s = _num(m.get("shares_weighted_basic"), "value") if m.get("shares_weighted_basic") else None
    if s:
        return [abs(s)]
    sh = shares_in_year(shares, end)
    return [sh * k for k in split_factors(splits, end)] if sh else []


def _fits(ni, eps, counts: list[float], band: float = 1.6) -> bool:
    return bool(ni and eps and any(1 / band <= abs(ni / eps) / c <= band for c in counts))


def _scale_row(r: dict, k: float, note: str) -> None:
    for key in ("value", "value_reported", "value_latest"):
        if r.get(key) is not None and pd.notna(r.get(key)):
            r[key] = r[key] / k
    _add_note(r, note)


def diluted_eps_plausible(d: float, b: float) -> bool:
    """Diluted EPS within 0.4-1.05x of basic, or one cent from it (rounding: 0.03 against 0.02)."""
    return bool(b) and (0.4 <= d / b <= 1.05 or abs(d - b) <= 0.01)


def diluted_eps_slips(rows: list[dict], shares: pd.Series | None = None, splits: pd.Series | None = None,
                      yahoo: dict | None = None) -> list[dict]:
    """Diluted EPS is basic EPS over slightly more shares: between 0.4x and 1.05x of it in practice.
    No other step tests it, and filers slip on it alone: 0 where the line is blank, 100x (cents),
    the opposite sign, even the share count in the EPS line (Altareit 2021: 1,748,440). With the
    figure that fits net income / shares as the anchor: a power-of-ten gap rescales the other one,
    an exact sign flip takes the anchor's sign; a zero, or a gap of 10x or more that is not a power
    of ten, drops diluted EPS. Neither fitting: diluted EPS is dropped, basic left to the checks.
    What remains outside 0.4-1.05x of basic is kept only when Yahoo shows the same diluted EPS
    (2%): US two-class shares and SPAC warrants can do it, an unconfirmed figure is not shown (D48)."""
    ydates = {pd.Timestamp(x): v for x, v in (yahoo or {}).items()}
    by_end = {}
    for r in rows:
        by_end.setdefault(r["fiscal_year_end"], {})[r["metric"]] = r
    drop = set()
    for end, m in by_end.items():
        b, d = m.get("eps_basic"), m.get("eps_diluted")
        if not b or not d or not b.get("value") or d.get("value") is None or pd.isna(d.get("value")):
            continue
        bv, dv = b["value"], d["value"]
        if dv == 0:
            drop.add(id(d)); continue
        r = dv / bv
        lg = math.log10(abs(r))
        power = abs(lg - round(lg)) < 0.01 and round(lg) != 0
        flip = r < 0 and abs(abs(r) - 1) < 0.02
        if not (power or flip or abs(r) >= 10 or abs(r) <= 0.1):
            if not diluted_eps_plausible(dv, bv):
                y = next((v for x, v in ydates.items() if abs((x - pd.Timestamp(end)).days) <= 7), {})
                yd = y.get("Diluted EPS")
                if not (yd and y.get("currency") == currency_of(d.get("unit", "")) and abs(dv / yd - 1) <= 0.02):
                    drop.add(id(d))
            continue
        ni = _num(m.get("net_income"), "value")
        counts = share_counts(m, end, shares, splits)
        b_ok, d_ok = _fits(ni, bv, counts), _fits(ni, dv, counts)
        if flip and ni:
            for x in (b, d):
                if _sign(x["value"]) != _sign(ni):
                    _scale_row(x, -1, "eps_sign: diluted and basic EPS differ only in sign; net income's sign kept")
        elif power and b_ok != d_ok:
            k = 10 ** round(lg)
            if b_ok:
                _scale_row(d, k, f"eps_diluted_rescaled: x1e{round(lg)} against basic EPS and the share count")
            else:
                _scale_row(b, 1 / k, f"eps_basic_rescaled: x1e{-round(lg)} against diluted EPS and the share count")
        else:
            drop.add(id(d))
    if drop:
        log.info("diluted EPS dropped (zero, a slip that cannot be undone, or implausible and unconfirmed): %d", len(drop))
    return [r for r in rows if id(r) not in drop]


def validate_derived_eps(rows: list[dict], shares: pd.Series | None = None, splits: pd.Series | None = None,
                         yahoo: dict | None = None) -> list[dict]:
    """A derived EPS (continuing + discontinued, D46) is kept only when it is proved: Yahoo's EPS
    of the year (same currency, within 2%), or the sign of net income and net income / EPS within
    1.6x of the share count (the filing's own, else Yahoo's that year under later splits, else the
    company's nearest proved years). Yahoo's figure goes first: preference dividends make
    ordinary EPS miss net income / shares (Emilshus 2023: profit 33m, EPS -0.09). Derived figures
    are ours, so they must be proved; a tagged one is the company's and goes to the checks (D48)."""
    ydates = {pd.Timestamp(d): v for d, v in (yahoo or {}).items()}

    def yahoo_value(r, end, line):
        """The figure (shown, original or restated) that Yahoo confirms, else None."""
        y = next((v for d, v in ydates.items() if abs((d - pd.Timestamp(end)).days) <= 7), None)
        yv = (y or {}).get(line)
        if not yv or y.get("currency") != currency_of(r.get("unit", "")):
            return None
        for key in ("value", "value_latest", "value_reported"):
            v = r.get(key)
            if v is not None and pd.notna(v) and v and abs(v / yv - 1) <= 0.02:
                return key
        return None
    by_end = {}
    for r in rows:
        by_end.setdefault(r["fiscal_year_end"], {})[r["metric"]] = r
    # share counts of the company's proved years: a tagged EPS, or a derived one proved by a share count
    proved = {}
    for end, m in by_end.items():
        e, n = m.get("eps_basic"), _num(m.get("net_income"), "value")
        if not (e and n and e.get("value")):
            continue
        derived = str(e.get("concept", "")).startswith("derived:")
        if not derived or (_sign(e["value"]) == _sign(n) and _fits(n, e["value"], share_counts(m, end, shares, splits))):
            proved[end] = abs(n / e["value"])
    drop = set()
    for end, m in by_end.items():
        ni = _num(m.get("net_income"), "value")
        counts = share_counts(m, end, shares, splits)
        others = [y for y in proved if y != end]
        if not counts and others:
            near = sorted(others, key=lambda y: abs((pd.Timestamp(y) - pd.Timestamp(end)).days))[:3]
            counts = [float(pd.Series([proved[y] for y in near]).median())]
        for metric in ("eps_basic", "eps_diluted"):
            r = m.get(metric)
            if not r or not str(r.get("concept", "")).startswith("derived:"):
                continue
            key = yahoo_value(r, end, "Basic EPS" if metric == "eps_basic" else "Diluted EPS")
            if key:
                if key != "value":
                    r["value"] = r[key]
                    _add_note(r, f"derived EPS: the {'restated' if key == 'value_latest' else 'original'} figure, the one Yahoo shows")
                continue
            v = r.get("value")
            if not ni or not v or _sign(v) != _sign(ni) or not _fits(ni, v, counts):
                drop.add(id(r))
                log.info("%s %s derived from its parts dropped: %s does not fit net income %s and shares %s",
                         end, metric, v, ni, [round(c) for c in counts])
    return [r for r in rows if id(r) not in drop]
