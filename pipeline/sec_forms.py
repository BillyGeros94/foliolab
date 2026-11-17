"""SEC form types the figures are read from: annual reports and their amendments.

Shared by build_financials, verify_links and checks, so all three read the same reports.
(supplement_sec and find_sec_europeans keep their own, wider lists: they look for filings,
not figures.)
"""

ANNUAL_FORMS = {"10-K", "10-K/A", "20-F", "20-F/A", "40-F"}
