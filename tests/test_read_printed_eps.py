from pipeline.read_printed_eps import eps_facts, printed_number


def test_printed_number_reads_the_decimal_mark_from_the_text():
    assert printed_number("7,82", "ixt:num-comma-decimal") == 7.82
    assert printed_number("0.0859", "ixt:num-comma-decimal") == 0.0859      # Unibios: format misdeclared
    assert printed_number("0,123", "ixt:num-dot-decimal") == 0.123
    assert printed_number("1,234.5") == 1234.5 and printed_number("1.234,5") == 1234.5
    assert printed_number("1,234", "ixt:num-dot-decimal") == 1234          # ambiguous: format decides
    assert printed_number("1,234", "ixt:num-comma-decimal") == 1.234
    assert printed_number("(23.6)") == 23.6 and printed_number("–") is None


PAGE = """
<xbrli:context id="c1"><xbrli:entity/><xbrli:period><xbrli:startDate>2021-01-01</xbrli:startDate>
<xbrli:endDate>2021-12-31</xbrli:endDate></xbrli:period></xbrli:context>
<xbrli:context id="c2"><xbrli:entity><xbrli:segment>x</xbrli:segment></xbrli:entity><xbrli:period>
<xbrli:endDate>2021-12-31</xbrli:endDate></xbrli:period></xbrli:context>
<td><ix:nonFraction name="ifrs-full:BasicEarningsLossPerShare" contextRef="c1" unitRef="u" decimals="2"
 scale="3" format="ixt:num-comma-decimal">7,82</ix:nonFraction></td>
<td><ix:nonFraction name="ifrs-full:BasicEarningsLossPerShare" contextRef="c2" unitRef="u" decimals="2"
 format="ixt:num-comma-decimal">1,00</ix:nonFraction></td>
<td><ix:nonFraction name="ifrs-full:Revenue" contextRef="c1" unitRef="u" scale="6">3 025,0</ix:nonFraction></td>
"""


def test_eps_facts_keeps_non_dimensional_eps_only():
    out = eps_facts(PAGE, "F1")
    assert out == [{"filing_id": "F1", "end": "2021-12-31", "concept": "BasicEarningsLossPerShare", "text": "7,82",
                    "scale": 3, "format": "ixt:num-comma-decimal", "sign": "", "printed": 7.82}]
