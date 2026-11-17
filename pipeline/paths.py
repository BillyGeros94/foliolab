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
