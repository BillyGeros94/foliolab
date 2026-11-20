import pandas as pd

from pipeline.match_universe import best_listing, match, normalise, score


def test_normalise_drops_legal_forms_and_accents():
    assert normalise("Tesco PLC") == "tesco"
    assert normalise("IBERDROLA, S.A.") == "iberdrola"
    assert normalise("Société Générale S.A.") == "societe generale"
    assert normalise("Volvo AB (publ)") == "volvo"


def test_score_same_company_different_spelling():
    assert score(normalise("NOVO NORDISK A/S"), normalise("Novo Nordisk A/S")) == 1.0
    assert score(normalise("HSBC HOLDINGS PLC"), normalise("HSBC Holdings plc")) == 1.0
    assert score(normalise("Tesco PLC"), normalise("Unilever PLC")) < 0.5


def listings(*rows):
    df = pd.DataFrame(rows, columns=["region", "symbol", "name", "market_cap", "currency", "avg_volume"])
    df["norm"] = df.name.map(normalise)
    return df


def test_most_traded_share_class_wins():
    lst = listings(("se", "VOLV-A.ST", "AB Volvo (publ)", 4e11, "SEK", 1e5), ("se", "VOLV-B.ST", "AB Volvo (publ)", 4e11, "SEK", 3e6))
    hit, sc = best_listing(["AB VOLVO"], lst, "SE")
    assert hit.symbol == "VOLV-B.ST" and sc == 1.0


def test_home_exchange_wins_a_dual_listing():
    lst = listings(("nl", "SHELL.AS", "Shell plc", 2e11, "EUR", 5e6), ("gb", "SHEL.L", "Shell plc", 2e11, "GBp", 1e7))
    assert best_listing(["SHELL PLC"], lst, "GB")[0].symbol == "SHEL.L"


def test_listing_abroad_is_found():
    lst = listings(("fr", "AIR.PA", "Airbus SE", 1.4e11, "EUR", 1e6))
    assert best_listing(["AIRBUS SE"], lst, "NL")[0].symbol == "AIR.PA"


def test_greek_company_matches_through_english_alternative_name():
    lst = listings(("gr", "ETE.AT", "National Bank of Greece S.A.", 1.5e10, "EUR", 1e6))
    assert best_listing(["ΕΘΝΙΚΗ ΤΡΑΠΕΖΑ ΤΗΣ ΕΛΛΑΔΟΣ Α.Ε."], lst, "GR")[0] is None
    hit, _ = best_listing(["ΕΘΝΙΚΗ ΤΡΑΠΕΖΑ ΤΗΣ ΕΛΛΑΔΟΣ Α.Ε.", "NATIONAL BANK OF GREECE S.A."], lst, "GR")
    assert hit.symbol == "ETE.AT"


def test_match_rules():
    entities = pd.DataFrame([
        ("L1", "PKO BANK POLSKI SA", "PL", 5, "2021", "2025"),
        ("L2", "TINY POLSKA SA", "PL", 5, "2021", "2025"),
        ("L3", "ASTRAZENECA PLC", "GB", 5, "2021", "2025"),
        ("L3", "ASTRAZENECA PLC", "SE", 5, "2021", "2025"),        # same company, filed in two countries
        ("L4", "SAMSUNG ELECTRONICS CO LTD", "GB", 3, "2023", "2025"),
    ], columns=["lei", "name", "country", "year_ends", "first_period", "last_period"])
    info = pd.DataFrame([("L1", "PL", "PKO BANK POLSKI SA"), ("L2", "PL", "TINY POLSKA SA"),
                         ("L3", "GB", "ASTRAZENECA PLC"), ("L4", "KR", "SAMSUNG ELECTRONICS CO LTD")],
                        columns=["lei", "legal_country", "alt_name"])
    lst = pd.DataFrame([("pl", "PKO.WA", "PKO Bank Polski SA", 8e10, "PLN", 1e6), ("pl", "TNY.WA", "Tiny Polska SA", 1e8, "PLN", 1e3),
                        ("gb", "AZN.L", "AstraZeneca PLC", 2e10, "GBp", 2e6), ("se", "AZN.ST", "AstraZeneca PLC", 2.6e11, "SEK", 3e5)],
                       columns=["region", "symbol", "name", "market_cap", "currency", "avg_volume"])
    out = match(entities, lst, info, {"PLN": 4.25, "EUR": 1.0, "GBp": 85.0, "SEK": 11.0}).set_index("lei")
    assert len(out) == 4                                       # AstraZeneca once
    assert out.loc["L1", "status"] == "auto"                   # ~EUR 19bn
    assert out.loc["L2", "status"] == "auto"                   # no size limit (D34)
    assert out.loc["L3", "yf_ticker"] == "AZN.L" and out.loc["L3", "country"] == "GB"
    assert out.loc["L4", "status"] == "outside"


def test_one_shared_word_is_not_a_match():
    assert score(normalise("ERICSSON NIKOLA TESLA d.d."), normalise("Tesla, Inc.")) < 0.75
    assert score(normalise("BLACKROCK WORLD MINING TRUST PLC"), normalise("BlackRock, Inc.")) < 0.75


def test_jersey_company_listed_in_london_counts_as_uk():
    entities = pd.DataFrame([("J1", "GLENCORE PLC", "GB", 5, "2021", "2025")],
                            columns=["lei", "name", "country", "year_ends", "first_period", "last_period"])
    info = pd.DataFrame([("J1", "JE", "GLENCORE PLC")], columns=["lei", "legal_country", "alt_name"])
    lst = pd.DataFrame([("gb", "GLEN.L", "Glencore plc", 5e9, "GBp", 3e7)],
                       columns=["region", "symbol", "name", "market_cap", "currency", "avg_volume"])
    out = match(entities, lst, info, {"GBp": 85.0}).iloc[0]
    assert (out.country, out.group, out.status, out.yf_ticker) == ("GB", "top", "auto", "GLEN.L")


ENT_COLS = ["lei", "name", "country", "year_ends", "first_period", "last_period"]
LST_COLS = ["region", "symbol", "name", "market_cap", "currency", "avg_volume"]


def test_successor_lei_is_kept_and_flagged_for_review():
    entities = pd.DataFrame([("OLD", "EUROBANK HOLDINGS", "GR", 4, "2021-12-31", "2024-12-31"),
                             ("NEW", "EUROBANK SA", "GR", 1, "2025-12-31", "2025-12-31")], columns=ENT_COLS)
    info = pd.DataFrame([("OLD", "GR", "EUROBANK HOLDINGS"), ("NEW", "GR", "EUROBANK SA")], columns=["lei", "legal_country", "alt_name"])
    lst = pd.DataFrame([("gr", "EUROB.AT", "Eurobank S.A.", 1.7e10, "EUR", 1e6)], columns=LST_COLS)
    out = match(entities, lst, info, {"EUR": 1.0}).set_index("lei")
    assert (out.yf_ticker == "EUROB.AT").all()
    assert out.loc["NEW", "successor_of"] == "OLD" and out.loc["NEW", "status"] == "review"


def test_override_wins_and_can_remove_a_listing():
    entities = pd.DataFrame([("P", "PIRAEUS FINANCIAL HOLDINGS", "GR", 4, "2021-12-31", "2024-12-31"),
                             ("H", "HELLENIC BANK", "CY", 4, "2021-12-31", "2024-12-31")], columns=ENT_COLS)
    info = pd.DataFrame([("P", "GR", "PIRAEUS FINANCIAL HOLDINGS"), ("H", "CY", "HELLENIC BANK")], columns=["lei", "legal_country", "alt_name"])
    lst = pd.DataFrame([("gr", "TPEIR.AT", "Piraeus Bank S.A.", 1.2e10, "EUR", 1e6),
                        ("gb", "MFX.L", "Manx Financial Group PLC", 1e7, "GBp", 1e3)], columns=LST_COLS)
    ov = pd.DataFrame([("P", "TPEIR.AT", "renamed"), ("H", "", "acquired")], columns=["lei", "yf_ticker", "note"])
    out = match(entities, lst, info, {"EUR": 1.0, "GBp": 85.0}, ov).set_index("lei")
    assert out.loc["P", "yf_ticker"] == "TPEIR.AT" and out.loc["P", "status"] == "override"
    assert out.loc["H", "status"] == "no_listing"


def test_override_to_a_ticker_missing_from_the_listings_is_kept():
    entities = pd.DataFrame([("V", "VERBUND AG", "AT", 6, "2020-12-31", "2025-12-31")], columns=ENT_COLS)
    info = pd.DataFrame([("V", "AT", "VERBUND AG")], columns=["lei", "legal_country", "alt_name"])
    lst = pd.DataFrame([("cz", "VER.PR", "VERBUND AG", 6e11, "CZK", 1e3)], columns=LST_COLS)
    ov = pd.DataFrame([("V", "VER.VI", "VER.PR", "home line")], columns=["lei", "yf_ticker", "reject_ticker", "note"])
    out = match(entities, lst, info, {"CZK": 25.0}, ov).iloc[0]
    assert out.yf_ticker == "VER.VI" and out.status == "override"


def test_reject_means_not_this_ticker_and_another_can_match():
    entities = pd.DataFrame([("K", "KBC GROEP", "BE", 5, "2021-12-31", "2025-12-31")], columns=ENT_COLS)
    info = pd.DataFrame([("K", "BE", "KBC GROEP")], columns=["lei", "legal_country", "alt_name"])
    lst = pd.DataFrame([("fr", "EXPL.PA", "EPC Groupe", 6e8, "EUR", 1e3), ("be", "KBC.BR", "KBC Group NV", 4.6e10, "EUR", 1e6)],
                       columns=LST_COLS)
    ov = pd.DataFrame([("K", "", "EXPL.PA", "review: wrong company")], columns=["lei", "yf_ticker", "reject_ticker", "note"])
    out = match(entities, lst, info, {"EUR": 1.0}, ov).iloc[0]
    assert out.yf_ticker == "KBC.BR" and out.status == "auto"


def test_group_in_other_languages_is_removed():
    assert normalise("KBC GROEP") == normalise("KBC Group NV") == "kbc"
    assert normalise("Gruppo Mutuionline") == normalise("MutuiOnline Group") == "mutuionline"


def test_search_helpers():
    from pipeline.search_listings import latin_name, region_of
    assert latin_name(["ΕΘΝΙΚΗ ΤΡΑΠΕΖΑ", "NATIONAL BANK OF GREECE S.A."]) == "NATIONAL BANK OF GREECE S.A."
    assert region_of("KBC.BR") == "be" and region_of("KDB.F") is None and region_of("KBCSY") is None


def test_only_ordinary_shares_are_listings():
    from pipeline.match_universe import ordinary_shares_only
    lst = pd.DataFrame({"symbol": ["CVBP.L", "HOIN04-PRO.OL", "0R4W.L", "BE0172505399.BR", "KBC.BR", "3IN.L"],
                        "name": ["COVENTRY BUILDING SOCIETY 12 1/8% PIBS", "Hospitality Invest AS 25/29 FRN", "Multitude AG",
                                 "BNP Paribas Fortis SA/NV", "KBC Group NV", "3i Infrastructure plc"]})
    assert ordinary_shares_only(lst).symbol.tolist() == ["KBC.BR", "3IN.L"]
    words = pd.DataFrame({"symbol": ["A.OL", "B.L", "C.L", "BON.PA", "NOTE.ST", "PREH.RO"],
                          "name": ["Storebrand Bank ASA PERP FRN", "RCB BONDS PLC GREENSLEEVES STEP", "X plc Pref Shares",
                                   "Bonduelle SCA", "NOTE AB (publ)", "Prefab S.A."]})
    assert ordinary_shares_only(words).symbol.tolist() == ["BON.PA", "NOTE.ST", "PREH.RO"]   # whole words only


def test_building_societies_have_no_shares():
    entities = pd.DataFrame([("B", "COVENTRY BUILDING SOCIETY", "GB", 5, "2021-12-31", "2025-12-31")], columns=ENT_COLS)
    info = pd.DataFrame([("B", "GB", "COVENTRY BUILDING SOCIETY")], columns=["lei", "legal_country", "alt_name"])
    lst = pd.DataFrame([("gb", "CVBP.L", "Coventry Building Society", 1e9, "GBp", 1e3)], columns=LST_COLS)
    assert match(entities, lst, info, {"GBp": 85.0}).iloc[0].status == "no_listing"


def test_gbp_market_caps_are_in_pounds(monkeypatch):
    # Yahoo: ABF quoted in pence, market cap 14.36bn in POUNDS - GBp converts at the GBP rate
    import io, zipfile
    from pipeline import match_universe as mu
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("eurofxref-hist.csv", "Date,USD,GBP,\n2026-11-13,1.16,0.88,\n")
    buf.seek(0)
    monkeypatch.setattr(mu, "FX_ZIP", buf)
    r = mu.eur_rates()
    assert r["GBp"] == r["GBP"] == 0.88 and r["EUR"] == 1.0


def test_isin_listing_abroad_does_not_replace_a_home_name_match():
    entities = pd.DataFrame([("I1", "AIB GROUP PUBLIC LIMITED COMPANY", "IE", 5, "2021", "2025"),
                             ("I2", "JUVENTUS FOOTBALL CLUB SPA", "IT", 5, "2021", "2025")],
                            columns=["lei", "name", "country", "year_ends", "first_period", "last_period"])
    info = pd.DataFrame([("I1", "IE", "AIB GROUP PLC"), ("I2", "IT", "JUVENTUS FC")], columns=["lei", "legal_country", "alt_name"])
    lst = pd.DataFrame([("ie", "A5G.IR", "AIB Group plc", 1e10, "EUR", 1e6), ("gb", "AIBG.L", "AIB Group plc", 9e9, "EUR", 1e3),
                        ("it", "JUVE.MI", "Juventus Football Club S.p.A.", 1e9, "EUR", 1e6)],
                       columns=["region", "symbol", "name", "market_cap", "currency", "avg_volume"])
    by_isin = pd.DataFrame([("I1", "IE00BF0L3536", "AIBG", "LN", "AIBG.L"), ("I2", "IT0005572778", "JUVE", "IM", "JUVE.MI")],
                           columns=["lei", "isin", "figi_ticker", "exch_code", "yf_ticker"])
    out = match(entities, lst, info, {"EUR": 1.0}, by_isin=by_isin).set_index("lei")
    assert out.loc["I1", "yf_ticker"] == "A5G.IR"              # home Dublin line kept, not London
    assert out.loc["I2", "yf_ticker"] == "JUVE.MI" and out.loc["I2", "status"] == "isin"
