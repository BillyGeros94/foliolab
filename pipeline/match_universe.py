"""Step 3 of building the universe: match companies that file reports (LEIs from
filings.xbrl.org) to listed shares (Yahoo tickers), then apply the universe rules.

- One row per company (LEI). A company that files in several countries (AstraZeneca in
  the UK and Sweden) appears once, under its LEGAL country from GLEIF.
- Companies legally based outside our countries (Samsung, Toyota filing in London) are dropped.
- Names are compared after removing legal forms and accents, using the filed name plus
  GLEIF's legal, English and transliterated names (covers Greek names).
- A company may be listed outside its home country (Airbus: Dutch, listed in Paris), so all
  our exchanges are searched; the home exchange wins ties; among share classes the most
  traded one wins (Volvo B over Volvo A).

Rules (docs/decisions.md D35), in this order:
  1. a reviewed override (reference/universe_overrides.csv)            -> 'override'
  2. one home listing of ordinary shares found by ISIN (find_listings_by_isin) -> 'isin'
  3. a name match scoring >= 0.90 (exact name if listed abroad)          -> 'auto'
  a name match of 0.75-0.90 is 'review' and stays out; no size limit (D34).

Output: data/reference/universe_candidates.csv (every filer, with score and status) and
data/reference/universe.csv (statuses override, isin, auto).

Run from the repo root:  python -m pipeline.match_universe
"""

import logging
import re
import sys
import time
import unicodedata
import zipfile
from collections import defaultdict
from difflib import SequenceMatcher
from pathlib import Path

import pandas as pd

from pipeline import logs, paths
from pipeline.hints import Session, Sleep
from pipeline.http import get_json, make_session
from pipeline.safe_write import write_csv

ENTITIES = paths.ESEF_ENTITIES
LISTINGS = paths.YAHOO_EQUITIES
SEARCHED = paths.YAHOO_SEARCH     # extra listings the screener missed
GLEIF_CACHE = paths.GLEIF_INFO
FX_ZIP = paths.FX_ZIP
OUT = paths.UNIVERSE_CANDIDATES

TOP = {"GB", "FR", "IT", "ES", "NL", "BE", "SE", "FI", "DK", "NO", "GR", "DE", "CH"}
SMALLER = {"PL", "PT", "AT", "LU", "CZ", "HU", "RO", "HR", "SI", "SK", "EE", "LV", "LT", "CY", "MT", "IS", "IE"}
# registered offshore but European-listed (Glencore and WPP in Jersey, insurers in Bermuda):
# they take the country of the European exchange where their shares trade
OFFSHORE = {"JE", "GG", "IM", "BM", "KY", "VG", "GI", "MH", "CW", "MU"}
AUTO, REVIEW = 0.90, 0.75
HOME_BONUS = 0.02

# Frankfurt, Vienna and Zurich list thousands of FOREIGN shares (Tesla, McDonald's): a company
# may match there only if it is from that country
FOREIGN_HEAVY = {"de", "at", "ch"}
OVERRIDES = paths.UNIVERSE_OVERRIDES
BY_ISIN = paths.LISTINGS_BY_ISIN
UNIVERSE = paths.UNIVERSE
IN_UNIVERSE = ("auto", "override", "isin")
# the home exchange of each market (Yahoo suffix): an ISIN listing abroad does not replace a home one
HOME_SUFFIX = {"GB": ".L", "FR": ".PA", "IT": ".MI", "ES": ".MC", "NL": ".AS", "BE": ".BR", "SE": ".ST", "FI": ".HE",
               "DK": ".CO", "NO": ".OL", "GR": ".AT", "PL": ".WA", "PT": ".LS", "AT": ".VI", "CZ": ".PR", "HU": ".BD",
               "RO": ".RO", "IS": ".IC", "EE": ".TL", "LV": ".RG", "LT": ".VS", "DE": ".DE", "CH": ".SW", "IE": ".IR"}

LEGAL_FORMS = r"\b(plc|p l c|public limited company|limited|ltd|s a|sa|s p a|spa|n v|nv|se|ag|ab|publ|asa|as|a s|oyj|oy|" \
              r"sab|s a b|s a a|s c a|sca|bv|b v|group|holdings?|the|company|co|corp|corporation|incorporated|inc|" \
              r"societe anonyme|sociedad anonima|societe europeenne|(societe )?en commandite par actions|o n|" \
              r"anonymi|anonymos|anonimi|etaireia|etairia|abee|a b e e|aebe|a e b e|s a i c|" \
              r"aktiebolag|aktiengesellschaft|aktieselskab|allmennaksjeselskap|osakeyhtio|julkinen|societa per azioni|" \
              r"groep|groupe|gruppo|grupo|gruppe|koncern|in breve|s e|sas|s a s|ae|a e|nyrt|s r o|a g|kgaa|spolka akcyjna|grupa|dd|d d|hf|" \
              r"nyilvanosan mukodo reszvenytarsasag|nyilvanosan mukodo|reszvenytarsasag|akciova spolecnost|akciova spolocnost|" \
              r"akcine bendrove|akciju sabiedriba|aktsiaselts|dionicko drustvo|delniska druzba|societate pe actiuni|" \
              r"sociedade aberta|sociedade anonima|naamloze vennootschap|julkinen osakeyhtio)\b"
# the legal forms written in full too (2026-11-18): 'MBH Bank Nyilvanosan Mukodo Reszvenytarsasag' matched DM-KER's
# listing at 0.907 on the spelled-out Hungarian 'Nyrt' alone

log = logging.getLogger("match_universe")


def normalise(name: str) -> str:
    """Lower-case, strip accents and punctuation, drop legal forms: 'Tesco PLC' -> 'tesco'."""
    s = unicodedata.normalize("NFKD", str(name)).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    s = re.sub(LEGAL_FORMS, " ", s)
    return re.sub(r"\s+", " ", s).strip()


def score(a: str, b: str) -> float:
    """Similarity of two normalised names (0-1): the better of sequence and token overlap."""
    if not a or not b:
        return 0.0
    seq = SequenceMatcher(None, a, b).ratio()
    ta, tb = set(a.split()), set(b.split())
    tokens = len(ta & tb) / max(len(ta), len(tb))      # must cover BOTH names: 'tesla' != 'ericsson nikola tesla'
    return max(seq, tokens * 0.95)          # token overlap alone is slightly less trusted


def gleif_info(leis: list[str], session: Session, sleep: Sleep = time.sleep) -> pd.DataFrame:
    """Per LEI: legal country and every known name (one row per name). Cached."""
    cached = pd.read_csv(GLEIF_CACHE, dtype=str) if GLEIF_CACHE.exists() else pd.DataFrame(columns=["lei", "legal_country", "alt_name"])
    todo = sorted(set(leis) - set(cached.lei))
    rows = []
    for i in range(0, len(todo), 100):
        batch = ",".join(todo[i:i + 100])
        d = get_json(session, f"https://api.gleif.org/api/v1/lei-records?filter%5Blei%5D={batch}&page%5Bsize%5D=100", sleep=sleep)
        for r in (d or {}).get("data", []):
            e = r["attributes"]["entity"]
            names = [e["legalName"]["name"]] + [n["name"] for n in e.get("otherNames") or []] \
                + [n["name"] for n in e.get("transliteratedOtherNames") or []]
            rows += [{"lei": r["id"], "legal_country": e["legalAddress"]["country"], "alt_name": n} for n in names if n]
        sleep(1.5)
    out = pd.concat([cached, pd.DataFrame(rows)], ignore_index=True)
    GLEIF_CACHE.parent.mkdir(parents=True, exist_ok=True)
    write_csv(out, GLEIF_CACHE, index=False)
    return out


def eur_rates() -> dict[str, float]:
    """Latest ECB rate per currency (units per EUR), for MARKET CAPS: Yahoo quotes London shares
    in pence (GBp) but gives their market cap in pounds (ABF: 14.36bn = GBP 14.36bn), so GBp
    caps convert at the GBP rate. (Until 2026-11-15 they were divided by 100 once too often.)"""
    z = zipfile.ZipFile(FX_ZIP)
    fx = pd.read_csv(z.open(z.namelist()[0]))
    last = fx.iloc[0].drop("Date").dropna()
    rates = {c.strip(): float(v) for c, v in last.items() if str(v).strip() not in ("", "N/A")}
    rates["EUR"] = 1.0
    if "GBP" in rates:
        rates["GBp"] = rates["GBX"] = rates["GBP"]
    return rates


def one_row_per_lei(entities: pd.DataFrame, info: pd.DataFrame) -> pd.DataFrame:
    """Collapse companies filing in several countries; attach legal country and group."""
    g = entities.groupby("lei")
    e = g.agg(filing_name=("name", "first"), filing_countries=("country", lambda c: ",".join(sorted(set(c)))),
              year_ends=("year_ends", "max"), first_period=("first_period", "min"),
              last_period=("last_period", "max")).reset_index()
    legal = info.drop_duplicates("lei").set_index("lei").legal_country
    e["country"] = e.lei.map(legal).fillna(e.filing_countries.str.split(",").str[0])
    e["group"] = e.country.map(group_of)
    return e


def group_of(country: str) -> str:
    if country in TOP:
        return "top"
    if country in SMALLER:
        return "smaller"
    return "offshore" if country in OFFSHORE else "outside"


class ListingIndex:
    """Listings indexed by name token, so each company is compared only with listings
    that share at least one word (thousands of comparisons instead of millions)."""

    def __init__(self, listings: pd.DataFrame):
        self.df = listings.reset_index(drop=True)
        self.by_token = defaultdict(set)
        for i, n in enumerate(self.df.norm):
            for t in n.split():
                self.by_token[t].add(i)

    def candidates(self, norm_names: list[str]) -> pd.DataFrame:
        idx = set().union(*(self.by_token.get(t, set()) for n in norm_names for t in n.split())) if norm_names else set()
        return self.df.loc[sorted(idx)]


def best_listing(names: list[str], cands: pd.DataFrame, home: str) -> tuple[pd.Series | None, float]:
    """Best-matching listing; the home exchange gets a small bonus; among equally good
    matches (share classes, dual listings) the most traded line wins."""
    norm_names = [n for n in {normalise(x) for x in names} if n]
    if not cands.empty:
        cands = cands[~cands.region.isin(FOREIGN_HEAVY) | (cands.region == home.lower())]
    if cands.empty or not norm_names:
        return None, 0.0
    raw = cands.norm.map(lambda ln: max(score(n, ln) for n in norm_names))
    adj = raw + (cands.region == home.lower()) * HOME_BONUS
    top = adj.max()
    if raw.max() < REVIEW:
        return None, float(raw.max())
    tied = cands[adj >= top - 0.02].assign(home=lambda d: d.region == home.lower(),
                                            vol=lambda d: d.avg_volume.fillna(0))
    hit = tied.sort_values(["home", "vol"], ascending=False).iloc[0]
    return hit, float(raw.loc[hit.name])


def load_overrides(path: Path = OVERRIDES) -> pd.DataFrame:
    """Reviewed decisions: this LEI is this ticker (blank ticker = no listing)."""
    if not path.exists():
        return pd.DataFrame(columns=["lei", "yf_ticker", "note"])
    return pd.read_csv(path, dtype=str, keep_default_na=False)


def resolve_duplicates(out: pd.DataFrame) -> pd.DataFrame:
    """One listing claimed by several LEIs.
    - Years that do not overlap: the same company re-registered (Greek banks 2025: holding
      company until FY2024, the bank from FY2025). Keep all; flag 'successor' for review.
    - Years that overlap: a parent and a subsidiary. The best score keeps the listing."""
    out = out.sort_values("score", ascending=False, na_position="last").copy()
    out["successor_of"] = None
    for ticker, g in out[out.yf_ticker.notna() & ~out.overridden].groupby("yf_ticker"):
        if len(g) < 2:
            continue
        g = g.sort_values("first_period")
        non_overlapping = all(a < b for a, b in zip(g.last_period[:-1], g.first_period[1:]))
        if non_overlapping:
            out.loc[g.index[1:], "successor_of"] = g.lei.iloc[0]
        else:
            losers = g.sort_values("score", ascending=False).index[1:]
            out.loc[losers, ["yf_ticker", "listing_name", "currency", "market_cap_eur"]] = None
    return out


# whole words only: Bonduelle, NOTE AB and Prefab are companies ("Notes" is left to the % and date patterns)
NOT_SHARES = r"%|\bFRN\b|\bPIBS\b|\bPRF\b|\bPref(?:erence|erred)?\s+(?:shares?|stock)\b|\bBonds?\b|\d{2}/\d{2}"


def ordinary_shares_only(listings: pd.DataFrame) -> pd.DataFrame:
    """Drop lines that are not a company's ordinary shares: London's 0XXX lines for
    foreign shares, symbols that are bond codes (ISINs), and names of bonds, notes,
    preference shares or PIBS (building societies have no shares at all)."""
    sym, name = listings.symbol.astype(str), listings.name.astype(str)
    bad = sym.str.match(r"^0[A-Z0-9]{3}\.L$") | sym.str.match(r"^[A-Z]{2}\d{9,10}\.")         | name.str.contains(NOT_SHARES, case=False, regex=True)
    return listings[~bad]


def match(entities: pd.DataFrame, listings: pd.DataFrame, info: pd.DataFrame, rates: dict,
          overrides: pd.DataFrame | None = None, by_isin: pd.DataFrame | None = None) -> pd.DataFrame:
    listings = ordinary_shares_only(listings.copy())
    listings["norm"] = listings.name.map(normalise)
    listings["market_cap_eur"] = listings.market_cap / listings.currency.map(rates)
    if "avg_volume" not in listings:
        listings["avg_volume"] = 0
    index = ListingIndex(listings)
    names = info.groupby("lei").alt_name.apply(list).to_dict()
    companies = one_row_per_lei(entities, info)
    ov_all = overrides if overrides is not None else pd.DataFrame(columns=["lei", "yf_ticker", "reject_ticker", "note"])
    if "reject_ticker" not in ov_all:
        ov_all = ov_all.assign(reject_ticker="")
    rejected = ov_all[ov_all.reject_ticker != ""].groupby("lei").reject_ticker.apply(set).to_dict()
    rows = []
    for e in companies.itertuples():
        row = e._asdict()
        row.pop("Index")
        all_names = [e.filing_name] + names.get(e.lei, [])
        if re.search(r"building society", str(e.filing_name), re.I):
            rows.append(row)                     # mutuals: no shares exist; their listed lines are bonds/PIBS
            continue
        if e.group != "outside":
            cands = index.candidates([normalise(n) for n in all_names])
            if e.lei in rejected:                                  # reviewed: "not this ticker"
                cands = cands[~cands.symbol.isin(rejected[e.lei])]
            hit, sc = best_listing(all_names, cands, e.country)
            row["score"] = round(sc, 3)
            if hit is not None and e.group == "offshore":
                row["country"] = hit.region.upper()          # Jersey company listed in London -> GB
                row["group"] = group_of(row["country"])
            row["cross_border"] = hit is not None and hit.region.upper() != row["country"]
            if hit is not None:
                row.update({"yf_ticker": hit.symbol, "listing_name": hit["name"], "currency": hit.currency,
                            "market_cap_eur": hit.market_cap_eur})
        rows.append(row)
    out = pd.DataFrame(rows)
    for col in ["yf_ticker", "listing_name", "currency", "market_cap_eur", "score", "cross_border"]:
        if col not in out:
            out[col] = None

    # reviewed overrides win over name matching
    # forcing rows: a ticker, or explicitly no listing (both columns blank); reject-only rows do not force
    ov = ov_all[(ov_all.yf_ticker != "") | (ov_all.reject_ticker == "")].set_index("lei")
    by_symbol = listings.set_index("symbol")
    out["overridden"] = out.lei.isin(ov.index)
    for i in out.index[out.overridden]:
        t = ov.loc[out.at[i, "lei"], "yf_ticker"]
        if t and t in by_symbol.index:
            l = by_symbol.loc[t]
            out.loc[i, ["yf_ticker", "listing_name", "currency", "market_cap_eur", "score"]] = [t, l["name"], l.currency, l.market_cap_eur, 1.0]
        elif t:
            # a reviewed ticker missing from the Yahoo screener lists (VERBUND's VER.VI) is still the
            # answer; dropping it silently would turn a reviewed listing into 'no listing'
            log.warning("override %s: %s is not in the Yahoo listings; kept as reviewed", out.at[i, "lei"], t)
            out.loc[i, ["yf_ticker", "listing_name", "currency", "market_cap_eur", "score"]] = [t, None, None, None, 1.0]
        else:
            out.loc[i, ["yf_ticker", "listing_name", "currency", "market_cap_eur"]] = None
    # listings found by identifiers (LEI -> ISIN -> exchange ticker, D35) win over name matching
    out["by_isin"] = False
    if by_isin is not None and len(by_isin):
        isin = by_isin.drop_duplicates("lei").set_index("lei").yf_ticker
        for i in out.index[~out.overridden & out.lei.isin(isin.index)]:
            t = isin[out.at[i, "lei"]]
            home = HOME_SUFFIX.get(out.at[i, "country"])
            cur = out.at[i, "yf_ticker"]
            # Yahoo lists some home lines under old codes (AIB A5G.IR, Kerry KRZ.IR) that OpenFIGI does not
            # give, so the ISIN step finds only a foreign line: a confident home name match then stays
            if home and not str(t).endswith(home) and isinstance(cur, str) and cur.endswith(home)                     and (out.at[i, "score"] or 0) >= AUTO:
                continue
            l = by_symbol.loc[t] if t in by_symbol.index else None
            out.loc[i, ["yf_ticker", "listing_name", "currency", "market_cap_eur", "score"]] =                 [t, None if l is None else l["name"], None if l is None else l.currency,
                 None if l is None else l.market_cap_eur, 1.0]
            out.at[i, "by_isin"] = True
    claimed = set(out.loc[out.overridden | out.by_isin, "yf_ticker"].dropna())
    taken = ~out.overridden & ~out.by_isin & out.yf_ticker.isin(claimed)    # an override or an ISIN took this listing
    out.loc[taken, ["yf_ticker", "listing_name", "currency", "market_cap_eur"]] = None

    out = resolve_duplicates(out)
    out["status"] = "no_listing"
    out.loc[out.yf_ticker.notna() & (out.score >= REVIEW), "status"] = "review"
    out.loc[out.yf_ticker.notna() & (out.score >= AUTO), "status"] = "auto"
    # listed outside the home country: only an exact name match is trusted without review
    out.loc[(out.status == "auto") & out.cross_border.fillna(False).astype(bool) & (out.score < 1.0), "status"] = "review"
    out.loc[(out.status == "auto") & out.successor_of.notna(), "status"] = "review"
    out.loc[out.by_isin & out.yf_ticker.notna(), "status"] = "isin"
    out.loc[out.overridden & out.yf_ticker.notna(), "status"] = "override"
    out.loc[out.overridden & out.yf_ticker.isna(), "status"] = "no_listing"
    # no size limit (D34): smaller economies are taken like the top ones
    out.loc[out.group.isin(["outside", "offshore"]), "status"] = "outside"
    return out.sort_values(["country", "market_cap_eur"], ascending=[True, False])


def main() -> int:
    logs.setup()
    entities, listings = pd.read_csv(ENTITIES), pd.read_csv(LISTINGS)
    if SEARCHED.exists():
        extra = pd.read_csv(SEARCHED).dropna(subset=["symbol"])[["region", "symbol", "name"]]
        listings = pd.concat([listings, extra[~extra.symbol.isin(listings.symbol)].drop_duplicates("symbol")], ignore_index=True)
    info = gleif_info(entities.lei.tolist(), make_session())
    by_isin = pd.read_csv(BY_ISIN, dtype=str) if BY_ISIN.exists() else None
    out = match(entities, listings, info, eur_rates(), load_overrides(), by_isin)
    write_csv(out, OUT, index=False)
    # the universe (D35): reviewed overrides, listings found by ISIN, name matches scoring >= 0.90
    uni = out[out.status.isin(IN_UNIVERSE)]
    write_csv(uni, UNIVERSE, index=False)
    log.info("universe: %d companies -> %s", len(uni), UNIVERSE)
    summary = out.pivot_table(index="country", columns="status", values="lei", aggfunc="count", fill_value=0)
    log.info("by country and status:\n%s", summary.to_string())
    log.info("done: %d companies -> %s", len(out), OUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
