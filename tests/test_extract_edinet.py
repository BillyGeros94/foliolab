"""EDINET reports as ESEF-layout facts (D93): taxonomies, dates from the cover data, consolidated only, derived lines."""
from datetime import date

import pandas as pd

from pipeline import extract_edinet as ee

HEAD = '"要素ID"\t"項目名"\t"コンテキストID"\t"相対年度"\t"連結・個別"\t"期間・時点"\t"ユニットID"\t"単位"\t"値"'


def table(rows, standard="Japan GAAP", consolidated="true", start="2024-04-01", end="2025-03-31",
          pstart="2023-04-01", pend="2024-03-31"):
    dei = [("jpdei_cor:AccountingStandardsDEI", "FilingDateInstant", "", standard),
           ("jpdei_cor:WhetherConsolidatedFinancialStatementsArePreparedDEI", "FilingDateInstant", "", consolidated),
           ("jpdei_cor:CurrentFiscalYearStartDateDEI", "FilingDateInstant", "", start),
           ("jpdei_cor:CurrentFiscalYearEndDateDEI", "FilingDateInstant", "", end),
           ("jpdei_cor:PreviousFiscalYearStartDateDEI", "FilingDateInstant", "", pstart),
           ("jpdei_cor:PreviousFiscalYearEndDateDEI", "FilingDateInstant", "", pend),
           ("jpdei_cor:EDINETCodeDEI", "FilingDateInstant", "", "E03606")]
    lines = [HEAD] + [f'"{e}"\t""\t"{c}"\t""\t""\t""\t"{u}"\t""\t"{v}"' for e, c, u, v in dei + rows]
    return ee.read_table("\n".join(lines).encode("utf-16"))


BANK = [("jppfs_cor:OrdinaryIncomeBNK", "CurrentYearDuration", "JPY", "13630000000000"),
        ("jppfs_cor:OrdinaryIncome", "CurrentYearDuration", "JPY", "2669483000000"),          # ordinary PROFIT
        ("jppfs_cor:ProfitLossAttributableToOwnersOfParent", "CurrentYearDuration", "JPY", "1862946000000"),
        ("jppfs_cor:ProfitLossAttributableToOwnersOfParent", "Prior1YearDuration", "JPY", "1490781000000"),
        ("jppfs_cor:ProfitLossAttributableToOwnersOfParent", "Prior2YearDuration", "JPY", "1116496000000"),  # not used
        ("jppfs_cor:NetAssets", "CurrentYearInstant", "JPY", "21728132000000"),
        ("jppfs_cor:SubscriptionRightsToShares", "CurrentYearInstant", "JPY", "11000000"),
        ("jppfs_cor:NonControllingInterests", "CurrentYearInstant", "JPY", "1207746000000"),
        ("jppfs_cor:ShareholdersEquity", "CurrentYearInstant", "JPY", "16260498000000"),
        ("jppfs_cor:Assets", "CurrentYearInstant_NonConsolidatedMember", "JPY", "9000"),       # separate: dimensional
        ("jppfs_cor:PurchaseOfPropertyPlantAndEquipmentInvCF", "CurrentYearDuration", "JPY", "-134196000000"),
        ("jpcrp_cor:BasicEarningsLossPerShareSummaryOfBusinessResults", "CurrentYearDuration", "JPYPerShares", "160.01"),
        ("jpcrp_cor:DilutedEarningsPerShareSummaryOfBusinessResults", "CurrentYearDuration", "JPYPerShares", "－"),
        ("jpcrp_cor:EquityToAssetRatioSummaryOfBusinessResults", "CurrentYearInstant", "pure", "0.0496"),
        ("jpcrp_cor:BusinessDescriptionTextBlock", "FilingDateInstant", "", "text")]


def test_japan_gaap_bank_facts_dates_and_derived_lines():
    f, c = ee.report_facts(table(BANK))
    assert c["standard"] == "Japan GAAP" and c["current"] == (date(2024, 4, 1), date(2025, 3, 31))
    plain = f[f.dimensions == ""].set_index(["concept", "end"]).value
    cur, prev = date(2025, 3, 31), date(2024, 3, 31)
    assert plain[("jppfs:OrdinaryIncomeBNK", cur)] == 13630000000000
    assert plain[("jppfs:ProfitLossAttributableToOwnersOfParent", prev)] == 1490781000000
    assert not (f.value == 1116496000000).any()                                 # three years back: not used (D49)
    assert plain[("jpderived:EquityAttributableToOwnersOfParent", cur)] == 21728132000000 - 11000000 - 1207746000000
    assert plain[("jpderived:PurchaseOfPropertyPlantAndEquipment", cur)] == 134196000000   # a positive payment
    assert plain[("jppfs:PurchaseOfPropertyPlantAndEquipmentInvCF", cur)] == -134196000000  # the reported fact kept
    assert plain[("jpsum:BasicEarningsLossPerShare", cur)] == 160.01
    assert "jpsum:DilutedEarningsPerShare" not in set(f.concept)                # '－': no figure
    assert "jpsum:EquityToAssetRatio" not in set(f.concept)                     # a ratio: not a figure we use
    sep = f[f.concept == "jppfs:Assets"]
    assert len(sep) == 1 and sep.dimensions.iloc[0] != ""                       # separate accounts: dimensional
    eps = f[f.concept == "jpsum:BasicEarningsLossPerShare"]
    assert set(eps.unit) == {"iso4217:JPY/xbrli:shares"}
    dur = f[(f.concept == "jppfs:OrdinaryIncomeBNK")]
    assert dur.start.iloc[0] == date(2024, 4, 1)


def test_ifrs_suffix_and_taxonomy_never_ifrs_full():
    rows = [("jpigp_cor:OperatingProfitLossIFRS", "CurrentYearDuration", "JPY", "4795586000000"),
            ("jpigp_cor:BasicAndDilutedEarningsLossPerShareIFRS", "CurrentYearDuration", "JPYPerShares", "359.56"),
            ("jpigp_cor:DividendsPaidToOwnersOfParentFinCFIFRS", "CurrentYearDuration", "JPY", "-1132329000000"),
            ("jpcrp030000-asr_E02144-000:OperatingRevenuesIFRSKeyFinancialData", "CurrentYearDuration", "JPY", "48036704000000"),
            ("jpcrp_cor:ProfitLossAttributableToOwnersOfParentIFRSSummaryOfBusinessResults", "CurrentYearDuration", "JPY", "4765086000000")]
    f, c = ee.report_facts(table(rows, standard="IFRS"))
    concepts = set(f.concept)
    assert {"jpigp:OperatingProfitLoss", "jpigp:BasicAndDilutedEarningsLossPerShare",
            "jpext:OperatingRevenuesIFRSKeyFinancialData", "jpsum:ProfitLossAttributableToOwnersOfParent",
            "jpderived:DividendsPaidToOwnersOfParent"} <= concepts
    assert not any(x.startswith("ifrs-full:") for x in concepts)
    assert "jpderived:EquityAttributableToOwnersOfParent" not in concepts        # the J-GAAP rule only


def test_a_company_without_consolidated_statements_gives_its_separate_ones():
    rows = [("jppfs_cor:NetSales", "CurrentYearDuration_NonConsolidatedMember", "JPY", "500"),
            ("jppfs_cor:NetSales", "CurrentYearDuration_SomeSegmentMember", "JPY", "200")]
    f, _ = ee.report_facts(table(rows, consolidated="false"))
    plain = f[f.dimensions == ""]
    assert list(plain.value) == [500.0]


def test_a_nine_month_transition_year_keeps_its_own_dates():
    rows = [("jppfs_cor:NetSales", "CurrentYearDuration", "JPY", "750")]
    f, _ = ee.report_facts(table(rows, start="2024-04-01", end="2024-12-31", pstart="2023-04-01", pend="2024-03-31"))
    r = f.iloc[0]
    assert (r.start, r.end) == (date(2024, 4, 1), date(2024, 12, 31))


def test_the_japan_map_names_the_bank_revenue_and_never_ordinary_profit():
    m = pd.read_csv("reference/metric_map_edinet.csv")
    rev = set(zip(m[m.metric == "revenue"].taxonomy, m[m.metric == "revenue"].concept))
    assert ("jppfs", "OrdinaryIncomeBNK") in rev and ("jppfs", "OrdinaryIncome") not in set(zip(m.taxonomy, m.concept))
    assert not (m.taxonomy == "ifrs-full").any()
    assert ("jppfs", "ShareholdersEquity") not in set(zip(m.taxonomy, m.concept))


def test_toyotas_own_capex_line_becomes_positive_capex():
    rows = [("jpcrp030000-asr_E02144-000:AdditionsToFixedAssetsExcludingEquipmentLeasedToOthersInvCFIFRS",
             "CurrentYearDuration", "JPY", "-2148192000000"),
            ("jpcrp030000-asr_E02144-000:AdditionsToEquipmentLeasedToOthersInvCFIFRS", "CurrentYearDuration", "JPY", "-2766352000000")]
    f, _ = ee.report_facts(table(rows, standard="IFRS", start="2025-04-01", end="2026-03-31", pstart="2024-04-01", pend="2025-03-31"))
    capex = f[f.concept == "jpderived:PurchaseOfPropertyPlantAndEquipment"]
    assert list(capex.value) == [2148192000000]                    # the leased vehicles are not capex
    assert "jpext:AdditionsToFixedAssetsExcludingEquipmentLeasedToOthersInvCFIFRS" in set(f.concept)   # the reported fact kept


def test_an_amendment_replaces_the_report_of_the_same_year_end():
    m = pd.DataFrame([{"edinet_code": "E1", "period_end": "2023-03-31", "doc_id": "S2", "submitted": "2024-06-26 15:30"},
                      {"edinet_code": "E1", "period_end": "2023-03-31", "doc_id": "S1", "submitted": "2023-06-23 16:00"},
                      {"edinet_code": "E1", "period_end": "2024-03-31", "doc_id": "S3", "submitted": "2024-06-25 15:00"}])
    assert list(ee.latest_per_year(m).doc_id) == ["S2", "S3"]


def test_the_summary_is_read_in_the_reports_own_standard():
    """MS&AD FY2026: the summary gives both standards for the same date; MUFG-type reports have one."""
    s = "SummaryOfBusinessResults"
    rows = [(f"jpcrp_cor:ProfitLossAttributableToOwnersOfParentIFRS{s}", "CurrentYearDuration", "JPY", "510612000000"),
            (f"jpcrp_cor:ProfitLossAttributableToOwnersOfParent{s}", "CurrentYearDuration", "JPY", "787339000000"),
            (f"jpcrp_cor:NetSales{s}", "CurrentYearDuration", "JPY", "7000000000000"),
            (f"jpcrp_cor:NetSales{s}", "Prior1YearDuration", "JPY", "6500000000000")]
    get = lambda std: ee.report_facts(table(rows, standard=std, start="2025-04-01", end="2026-03-31", pstart="2024-04-01", pend="2025-03-31"))[0]
    f = get("IFRS")
    assert list(f[f.concept == "jpsum:ProfitLossAttributableToOwnersOfParent"].value) == [510612000000]
    assert list(f[f.concept == "jpsum:NetSales"].end) == [date(2025, 3, 31)]        # no IFRS line for that date: kept
    g = get("Japan GAAP")
    assert list(g[g.concept == "jpsum:ProfitLossAttributableToOwnersOfParent"].value) == [787339000000]
    assert "variant" not in f.columns


def test_capex_in_one_line_with_intangibles_and_never_fixed_assets_alone():
    f, _ = ee.report_facts(table([("jppfs_cor:PurchaseOfPropertyPlantAndEquipmentAndIntangibleAssetsInvCF", "CurrentYearDuration", "JPY", "-323200000000"),
                                  ("jppfs_cor:PurchaseOfNoncurrentAssetsInvCF", "CurrentYearDuration", "JPY", "-131800000000")]))
    d = f[f.concept.str.startswith("jpderived:Purchase")]
    assert list(d.value) == [323200000000] and d.concept.iloc[0].endswith("AndIntangibleAssets")


def test_bank_net_interest_income_and_net_loans():
    rows = [("jppfs_cor:InterestIncomeOIBNK", "CurrentYearDuration", "JPY", "8724000000000"),
            ("jppfs_cor:InterestExpensesOEBNK", "CurrentYearDuration", "JPY", "5718000000000"),
            ("jppfs_cor:LoansAndBillsDiscountedAssetsBNK", "CurrentYearInstant", "JPY", "133799000000000"),
            ("jppfs_cor:AllowanceForLoanLossesAssetsBNK", "CurrentYearInstant", "JPY", "-1230000000000")]
    f, _ = ee.report_facts(table(rows))
    v = f.set_index("concept").value
    assert v["jpderived:NetInterestIncome"] == 3006000000000 and v["jpderived:NetLoans"] == 132569000000000
    g, _ = ee.report_facts(table(rows[:1]))                       # no expense line: nothing derived
    assert "jpderived:NetInterestIncome" not in set(g.concept)
