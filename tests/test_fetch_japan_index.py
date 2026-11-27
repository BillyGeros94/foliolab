"""Nikkei 225 + TOPIX 100 lists (phase 4): parsed from the providers' pages, joined on the code, checked."""
import pandas as pd

from pipeline import fetch_japan_index as fj

PAGE = """
<h3 class="idx-section-subheading">Electric Machinery</h3>
<table class="table idx-extend"><thead><tr><th>Code</th><th>Company Name</th></tr></thead><tbody>
  <tr>
     <td>285A</td>
     <td>KIOXIA HOLDINGS CORP.</td>
  </tr>
  <tr><td>6758</td><td>SONY GROUP CORP.</td></tr>
</tbody></table>
<h3 class="idx-section-subheading">Automobiles &amp; Auto parts</h3>
<table class="table idx-extend"><tbody><tr><td>7203</td><td>TOYOTA MOTOR CORP.</td></tr></tbody></table>
<h3 class="card-title">FAQ</h3>
"""

TOPIX = ("Date,Issue,Code,Sector,Component Weight (TOPIX),New Index Series Code\n"
         '20260930,"TOYOTA MOTOR CORPORATION",7203,"Transportation Equipment",3.1%,TOPIX Core30\n'
         '20260930,"KAPPA・CREATE CO.,LTD.",7421,"Retail Trade",0.01%,TOPIX Small 1\n'
         '20260930,"Recruit Holdings Co.,Ltd.",6098,"Services",1.2%,TOPIX Large70\n').encode("cp932")


def test_nikkei_page_parsed_by_sector_with_letter_codes():
    n = fj.nikkei_members(PAGE)
    assert list(n.code) == ["285A", "6758", "7203"]
    assert n.set_index("code").nikkei_sector["7203"] == "Automobiles & Auto parts"


def test_topix100_is_core30_and_large70_from_the_shift_jis_file():
    t, as_of = fj.topix100_members(TOPIX)
    assert set(t.code) == {"7203", "6098"} and as_of == "20260930"


def test_combined_on_the_code_and_checked():
    n, (t, _) = fj.nikkei_members(PAGE), fj.topix100_members(TOPIX)
    d = fj.combine(n, t, "x")
    assert set(d.code) == {"285A", "6758", "7203", "6098"}
    r = d.set_index("code")
    assert r.nikkei225["7203"] and r.topix100["7203"] and not r.nikkei225["6098"] and not r.topix100["6758"]
    listed = {"285A", "6758", "7203", "6098"}
    bad = fj.problems(n, t, listed)
    assert any("Nikkei 225: 3 members" in b for b in bad) and any("TOPIX 100: 2 members" in b for b in bad)
    assert not any("EDINET" in b for b in bad)
    assert any("7203" in b for b in fj.problems(n, t, listed - {"7203"}))
    weird = pd.DataFrame({"code": ["72031"], "name": ["x"], "nikkei_sector": ["y"]})      # five characters
    assert any("not TSE codes" in b for b in fj.problems(weird, t, listed))
