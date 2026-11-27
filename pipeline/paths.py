"""Every file and folder the pipeline reads or writes, in one place.

Modules keep their own short names (e.g. `OUT = paths.FINANCIALS`), so tests can still point a
module at a temporary file. Paths are relative to the repo root: run every step from there.

data/       downloaded and built data (git-ignored; stored on Hugging Face, D54)
reference/  reviewed rules and decisions (in git)
"""

from pathlib import Path

# ---- data/raw: downloads, as received ------------------------------------------------------------
RAW_SEC = Path("data/raw/sec")
SEC_QUARTERLY = Path("data/raw/sec/quarterly")                    # Financial Statement Data Sets
SEC_COMPANYFACTS = Path("data/raw/sec/companyfacts.zip")
SEC_TICKERS = Path("data/raw/sec/company_tickers_exchange.json")
RAW_ESEF = Path("data/raw/esef")
ESEF_INDEX = Path("data/raw/esef_index")                          # filings.xbrl.org lists per LEI
RAW_PRICES = Path("data/raw/prices")                              # also <ticker>_shares.parquet
YAHOO_INFO = Path("data/raw/yahoo")                               # <ticker>.json
FX_ZIP = Path("data/raw/ecb/eurofxref-hist.zip")
FX_IMF = Path("data/raw/fx/imf_er.xml")                            # D88: IMF monthly rates, currencies the ECB lacks
FX_FRED_TWD = Path("data/raw/fx/fred_dextaus.csv")                 # D88: the Fed's daily Taiwan dollar rate

# ---- data/processed: built from the downloads ----------------------------------------------------
ESEF_FACTS = Path("data/processed/esef_facts")                    # <LEI>/<period_end>.parquet
ESEF_MANIFEST = Path("data/processed/esef_manifest.csv")
SEC_FACTS = Path("data/processed/sec_facts")                      # <CIK>.parquet
SEC_EXTRACT_LOG = Path("data/processed/sec_extract_log.csv")
PRICES = Path("data/processed/prices")
FINANCIALS = Path("data/processed/financials.parquet")
FINGERPRINTS = Path("data/processed/build_fingerprints.csv")      # D51
FINGERPRINT_RULES = Path("data/processed/build_fingerprints_rules.txt")
FINGERPRINT_MEMO = Path("data/processed/build_fingerprint_memo.json")
UPDATE_BACKUP = Path("data/processed/update_backup")

# ---- data/reference: lists built by the pipeline --------------------------------------------------
UNIVERSE = Path("data/reference/universe.csv")                    # European companies (D35)
UNIVERSE_CANDIDATES = Path("data/reference/universe_candidates.csv")
SEC_UNIVERSE = Path("data/reference/sec_universe_candidates.csv")
ESEF_ENTITIES = Path("data/reference/esef_entities.csv")
YAHOO_EQUITIES = Path("data/reference/yahoo_equities.csv")
YAHOO_SEARCH = Path("data/reference/yahoo_search.csv")
GLEIF_INFO = Path("data/reference/gleif_info.csv")
LEI_ISINS = Path("data/reference/lei_isins.csv")
ISIN_FIGI = Path("data/reference/isin_figi.csv")
LISTINGS_BY_ISIN = Path("data/reference/listings_by_isin.csv")
PRINTED_EPS = Path("data/reference/printed_eps.csv")              # D36

# ---- data/checks: findings ------------------------------------------------------------------------
ISSUES = Path("data/checks/issues.csv")
FINANCIALS_ISSUES = Path("data/checks/financials_issues.csv")
FINANCIALS_VS_YAHOO = Path("data/checks/financials_vs_yahoo.csv")
DERIVED_REVENUE_DROPPED = Path("data/checks/derived_revenue_dropped.csv")
LINK_VERIFICATION = Path("data/checks/link_verification.csv")
LINK_VERIFICATION_YEARS = Path("data/checks/link_verification_years.csv")
CROSS_LISTINGS = Path("data/checks/cross_listings.csv")
PRICE_FLAGS = Path("data/checks/price_flags.csv")
SEC_SUPPLEMENTED = Path("data/checks/sec_supplemented_filings.csv")
SEC_QUARTER_STATS = Path("data/checks/sec_quarter_stats.csv")
SEC_STARTER_FACTS = Path("data/checks/sec_starter_facts.parquet")
UPDATE_HELD = Path("data/checks/update_held.csv")
UPDATE_HELD_FIGURES = Path("data/checks/update_held_figures.parquet")
UPDATE_SUMMARY = Path("data/checks/update_summary.txt")

# ---- the database ---------------------------------------------------------------------------------
DB = Path("data/finance.duckdb")
DUCKDB_TMP = Path("data/duckdb_tmp")                              # DuckDB spills here (4 GB laptop)

# ---- reference/: reviewed rules (in git) ----------------------------------------------------------
COMPANIES = Path("reference/companies.csv")
METRIC_MAP = Path("reference/metric_map.csv")
METRIC_MAP_OVERRIDES = Path("reference/metric_map_overrides.csv")
METRIC_DEFINITIONS = Path("reference/metric_definitions.csv")
SECTOR_REVENUE = Path("reference/sector_revenue.csv")
VALUE_FIXES = Path("reference/value_fixes.csv")
MISSING_SPLITS = Path("reference/missing_splits.csv")
ZERO_LENGTH_FLOWS = Path("reference/esef_zero_length_flows.csv")
ESEF_DIMENSION_DEFAULTS = Path("reference/esef_dimension_defaults.csv")
ESEF_DATE_SHIFTS = Path("reference/esef_date_shifts.csv")
ESEF_PARENT_ONLY = Path("reference/esef_parent_only_reports.csv")
REVIEWED_WARNINGS = Path("reference/reviewed_warnings.csv")
REVIEWED_LINKS = Path("reference/reviewed_links.csv")
EXCLUDED_COMPANIES = Path("reference/excluded_companies.csv")
MARKET_CLOSURES = Path("reference/market_closures.csv")
UNIVERSE_OVERRIDES = Path("reference/universe_overrides.csv")
SEC_COVERED_BY_ESEF = Path("reference/sec_covered_by_esef.csv")
DART_RAW = Path("data/raw/dart")                                   # D90: OpenDART answers, as received
DART_FACTS = Path("data/processed/dart_facts")                     # <corp_code>/<period_end>.parquet, ESEF layout
DART_MANIFEST = Path("data/processed/dart_manifest.csv")           # one row per report: dates, receipt, file
KR_UNIVERSE = Path("data/reference/kr_universe.csv")               # D90: KOSPI 200 x DART, on the stock code
KR_SEC_OVERLAP = Path("reference/kr_sec_overlap.csv")              # reviewed: Korean SEC filers -> stock code
EDINET_RAW = Path("data/raw/edinet")                               # phase 4: EDINET answers, as received
JAPAN_INDEX = Path("reference/japan_index.csv")                    # Nikkei 225 + TOPIX 100, reviewed (D81)
JAPAN_INDEX_RAW = Path("data/raw/japan_index")                     # the index providers' pages, as received
EDINET_FACTS = Path("data/processed/edinet_facts")                 # <edinet_code>/<period_end>.parquet, ESEF layout
EDINET_MANIFEST = Path("data/processed/edinet_manifest.csv")       # one row per company and year: the report used
JP_UNIVERSE = Path("data/reference/jp_universe.csv")               # D93: Nikkei 225 + TOPIX 100 x EDINET, on the code
MACRO_INDICATORS = Path("reference/macro_indicators.csv")          # D57: the reviewed list, with plausible ranges
MACRO_RAW = Path("data/raw/worldbank")                            # the World Bank's answers, as received
MACRO_RAW_IMF = Path("data/raw/imf_weo")                          # the IMF's answers, as received
MACRO = Path("data/processed/macro.parquet")                      # country and region statistics, long
MACRO_COUNTRIES = Path("data/processed/macro_countries.csv")      # codes and names; 'NA' is Namibia: keep_default_na=False
MACRO_FINDINGS = Path("data/checks/macro_findings.csv")           # figures outside their plausible range
JP_SEC_OVERLAP = Path("reference/jp_sec_overlap.csv")              # reviewed: Japanese SEC filers -> securities code
KOSPI200 = Path("reference/kospi200.csv")                          # D90: the KOSPI 200 list, reviewed yearly
KOSPI200_RAW = Path("data/raw/naver")                              # D90: Naver Finance's member list, as received
SEC_REVIEWED_COUNTRIES = Path("reference/sec_reviewed_countries.csv")    # D58: large businesses filing from elsewhere
