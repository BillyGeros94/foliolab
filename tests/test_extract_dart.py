"""OpenDART statements as ESEF-layout facts (D90): concepts, dates, units, what is left out."""
from datetime import date

from pipeline import extract_dart as ed


def line(sj, account_id, cur, prior, detail="-", name="x"):
    return {"sj_div": sj, "account_id": account_id, "account_nm": name, "account_detail": detail,
            "thstrm_amount": cur, "frmtrm_amount": prior, "bfefrmtrm_amount": "999", "currency": "KRW"}


ROWS = [
    line("BS", "ifrs-full_Assets", "514,531,948,000,000", "455,905,980,000,000"),
    line("CIS", "ifrs-full_Revenue", "300870903000000", "258935494000000"),
    line("IS", "ifrs-full_Revenue", "300870903000000", "258935494000000"),          # IS and CIS both: one fact
    line("CIS", "dart_OperatingIncomeLoss", "32725961000000", "6566976000000"),
    line("CIS", "ifrs_BasicEarningsLossPerShare", "4950", "2131"),                      # the older prefix
    line("CF", "ifrs-full_CashFlowsFromUsedInOperatingActivities", "72982621000000", ""),  # no comparative
    line("BS", "-표준계정코드 미사용-", "123", "456", name="기타"),                     # no standard code: out
    line("SCE", "ifrs-full_Equity", "1", "2"),                                          # equity statement: out
    line("BS", "ifrs-full_Equity", "10", "9", detail="지배기업의 소유주에게 귀속되는 자본 [member]"),
]


def test_concepts_dates_and_units():
    f = ed.report_facts(ROWS, date(2024, 12, 31))
    assert set(f.columns) == set(ed.COLUMNS)
    rev = f[f.concept == "ifrs-full:Revenue"].sort_values("end")
    assert len(rev) == 2 and list(rev.value) == [258935494000000.0, 300870903000000.0]
    assert rev.iloc[1].start == date(2024, 1, 1) and rev.iloc[0].start == date(2023, 1, 1)
    assets = f[f.concept == "ifrs-full:Assets"]
    assert set(assets.end) == {date(2024, 12, 31), date(2023, 12, 31)} and assets.start.isna().all()
    assert assets.value.max() == 514531948000000.0                           # thousands separators read
    eps = f[f.concept == "ifrs-full:BasicEarningsLossPerShare"]
    assert set(eps.unit) == {"iso4217:KRW/xbrli:shares"} and 4950.0 in set(eps.value)
    assert set(f[f.concept == "dart:OperatingIncomeLoss"].unit) == {"iso4217:KRW"}
    assert len(f[f.concept == "ifrs-full:CashFlowsFromUsedInOperatingActivities"]) == 1
    assert not (f.value == 999).any()                                         # two years back: not used (D49)
    assert not (f.value.isin([123.0, 456.0, 1.0, 2.0])).any()                 # no code, equity statement: out
    member = f[f.dimensions != ""]
    assert list(member.concept.unique()) == ["ifrs-full:Equity"]               # kept, but dimensional


def test_eps_without_a_standard_code_by_the_strict_caption_rule():
    r = lambda c: ed.eps_by_caption(c)
    assert r("보통주 기본주당이익") == "ifrs-full:BasicEarningsLossPerShare"
    assert r("보통주 희석주당이익") == "ifrs-full:DilutedEarningsLossPerShare"
    assert r("보통주 기본 및 희석주당이익 (단위: 원)") == "ifrs-full:BasicAndDilutedEarningsLossPerShare"
    assert r("(3) 기본/희석주당순이익") == "ifrs-full:BasicAndDilutedEarningsLossPerShare"
    for never in ("우선주 기본주당이익", "구형우선주 기본/희석주당순이익", "보통주기본주당계속영업이익(손실)",
                  "중단영업기본주당손익", "(3) 주당이익", "지배기업지분에 대한 주당순이익", "우선주기본주당분기순이익"):
        assert r(never) is None, never
    no_code = "-표준계정코드 미사용-"
    rows = [line("CIS", no_code, "4,100", "3,900", name="보통주 기본주당이익"),
            line("CIS", no_code, "4,150", "3,950", name="우선주 기본주당이익")]
    f = ed.report_facts(rows, date(2024, 12, 31))
    assert sorted(f.value) == [3900.0, 4100.0] and set(f.concept) == {"ifrs-full:BasicEarningsLossPerShare"}
    coded = ed.report_facts(rows + [line("CIS", "ifrs-full_BasicEarningsLossPerShare", "4,000", "3,800")], date(2024, 12, 31))
    assert sorted(coded.value) == [3800.0, 4000.0]                            # a coded line: captions not read


def test_year_end_from_the_settlement_month():
    assert ed.year_end(2024, 12) == date(2024, 12, 31)
    assert ed.year_end(2024, 3) == date(2024, 3, 31)
    f = ed.report_facts([line("IS", "ifrs-full_Revenue", "5", "4")], date(2024, 3, 31))
    assert set(zip(f.start, f.end)) == {(date(2023, 4, 1), date(2024, 3, 31)), (date(2022, 4, 1), date(2023, 3, 31))}


def test_owners_share_from_uncoded_lines_only_when_it_adds_up_to_profit():
    end = date(2022, 12, 31)
    rows = [line("CIS", "ifrs-full_ProfitLoss", "27820456953", "1413648089227"),
            line("CIS", ed.NO_CODE, "61593615422", "1333701079296", name="지배기업의 소유주"),
            line("CIS", ed.NO_CODE, "-33773158469", "79947009931", name="비지배지분"),
            line("CIS", "ifrs-full_ComprehensiveIncome", "297842087905", "1832818766705"),
            line("CIS", ed.NO_CODE, "279627081565", "1680397689551", name="지배기업의 소유주"),   # the comprehensive split
            line("CIS", ed.NO_CODE, "18215006340", "152421077154", name="비지배지분")]
    f = ed.report_facts(rows, end)
    cur = f[f.end == end].set_index("concept").value
    assert cur[ed.OWNERS] == 61593615422 and cur[ed.MINORITIES] == -33773158469
    wrong = rows[:1] + [line("CIS", ed.NO_CODE, "61593615000", "1", name="지배기업의 소유주"), rows[2]]  # off by 422 won
    assert ed.OWNERS not in set(ed.report_facts(wrong, end).concept)
    coded = rows + [line("CIS", "ifrs-full_ProfitLossAttributableToOwnersOfParent", "1", "1")]
    assert ed.owners_split(coded) == {}


def test_outflows_are_positive():
    end = date(2024, 12, 31)
    f = ed.report_facts([line("CF", "ifrs-full_DividendsPaidClassifiedAsFinancingActivities", "-189275000000", "372665000000"),
                         line("CF", "ifrs-full_ProceedsFromSalesOfPropertyPlantAndEquipment", "-5", "5")], end)
    assert set(f[f.concept.str.contains("DividendsPaid")].value) == {189275000000, 372665000000}
    assert -5 in set(f[f.concept.str.contains("Proceeds")].value)                # not an outflow element: as printed


def test_eps_in_the_statements_unit_is_divided():
    def report(year, ni, eps):
        e = date(year, 12, 31)
        return e, ed.report_facts([line("CIS", "ifrs-full_ProfitLossAttributableToOwnersOfParent", ni, ni),
                                   line("CIS", "ifrs-full_BasicEarningsLossPerShare", eps, eps)], e)
    reports = dict([report(2015, "944189000000", "5371000000"), report(2017, "2000000000000", "11400"),
                    report(2018, "1800000000000", "10260"), report(2019, "1100000000000", "6260")])
    assert ed.eps_unit_slips(reports) == {date(2015, 12, 31): 1e6}
    assert ed.eps_unit_slips(dict(list(reports.items())[:2])) == {}                  # too few reports to judge


def test_eps_unit_rule_allows_share_drift_and_uses_profit_without_minorities():
    def report(year, ni, eps):
        e = date(year, 12, 31)
        return e, ed.report_facts([line("CIS", "ifrs-full_ProfitLoss", ni, ni),
                                   line("CIS", "ifrs-full_BasicEarningsLossPerShare", eps, eps)], e)
    # Hyundai Rotem: 85m shares in 2015, about 109m later; the 2015 EPS in thousands
    reports = dict([report(2015, "-306193700000", "-3602000"), report(2021, "66508110000", "609"),
                    report(2022, "197797500000", "1812"), report(2023, "161027800000", "1475")])
    assert ed.eps_unit_slips(reports) == {date(2015, 12, 31): 1e3}


def test_owners_split_must_add_up_in_the_comparative_too():
    """Samsung Electro-Mechanics 2016: the continuing-operations split equals the profit split this year, but its
    comparative is 2015's continuing figure (312.8bn), not 2015's owners' profit (11.2bn)."""
    end = date(2016, 12, 31)
    rows = [line("CIS", "ifrs_ProfitLoss", "22914358716", "20643329453"),
            line("CIS", "ifrs_ProfitLossFromContinuingOperations", "22914358716", "322228195526"),
            line("CIS", ed.NO_CODE, "14707365760", "312773326119", name="지배기업 소유주지분"),
            line("CIS", ed.NO_CODE, "8206992956", "9454869407", name="비지배지분"),
            line("CIS", ed.NO_CODE, "14707365760", "11188460046", name="지배기업 소유주지분"),
            line("CIS", ed.NO_CODE, "8206992956", "9454869407", name="비지배지분")]
    f = ed.report_facts(rows, end)
    owners = f[f.concept == ed.OWNERS].set_index("end").value
    assert owners[end] == 14707365760 and owners[date(2015, 12, 31)] == 11188460046
