# FolioLab

Ask **Folio** about listed companies and economies in plain English, and get an answer the way an analyst would give it: a few sentences, a table, an interactive chart and the reports every figure came from.

*"Top 10 European banks by return on equity in 2024"* · *"How did Eurobank's net income change since 2021?"* · *"Compare Microsoft and ASML revenue in dollars"* · *"Which Greek banks are the largest?"*

**Live app:** [foliolab-billygeros.streamlit.app](https://foliolab-billygeros.streamlit.app)

**Every number comes from a database built from official filings.** The language model chooses how to answer and writes the prose; it never states a figure from memory and never does arithmetic. When the data cannot answer, Folio says so or asks back, and it never gives investment advice.

## What it covers

About 4,300 listed companies from 67 countries, refreshed every weeknight:

- **US and foreign SEC filers** (S&P 500, 20-F and 40-F filers), from FY2009: SEC XBRL
- **European listed companies**, from FY2020: ESEF filings ([filings.xbrl.org](https://filings.xbrl.org))
- **Japan** (Nikkei 225, TOPIX 100) and **Korea** (KOSPI 200): EDINET and OpenDART
- **Prices, valuations, currencies and economies:** Yahoo Finance, the ECB, the World Bank and the IMF

German, Swiss and mainland Chinese companies are covered only where they file with the SEC.

## How it works

```
 official filings, prices, rates, macro  →  pipeline/ (extract, map, check)  →  DuckDB
 question  →  names resolved in code  →  router (LLM)  →  template │ checked SQL │ ask back │ decline
           →  facts computed in code  →  short note (LLM), every number checked
```

- **Templates first:** 16 fixed queries and charts cover most questions; the model only picks one and fills its parameters.
- **Model-written SQL** for the rest, run read-only in a sandbox and checked before it is shown.
- **Checked prose:** the numbers and directions in the note are checked against the data; if they fail, Folio uses its own sentences.
- **Models:** `openai/gpt-oss-120b` and `openai/gpt-oss-20b` on Groq.

## Results

- **Evaluation:** 112 of 113 questions right with the real model (easy to hard, custom queries, follow-ups, refusals).
- **Templates and SQL together beat either alone:** on a 40-question sample, templates only 36/40, SQL only 25/40, both 40/40.
- **812 tests**, plus checks of the data against the printed reports.

## Run it locally

Python 3.13.

```
python -m venv .venv
.venv\Scripts\activate            # Windows; source .venv/bin/activate elsewhere
pip install -r requirements.txt
streamlit run app.py
```

Keys go in a `.env` file: `GROQ_API_KEY` for the models; `SEC_USER_AGENT`, `DART_API_KEY` and `EDINET_API_KEY` to build the data (`python -m pipeline.update`).

## Licence

MIT for the code. The data is not in this repository. Prices come from Yahoo Finance and are used for this non-commercial demo. Nothing here is investment advice.
