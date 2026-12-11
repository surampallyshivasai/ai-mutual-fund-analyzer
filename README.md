# FundLens AI

**Look Beyond the Fund. Understand the Portfolio.**

FundLens AI is an Indian mutual-fund look-through analysis project. Its planned purpose is to help investors examine the underlying exposures, overlap, performance, and risk of a portfolio of mutual funds.

## Project status

This repository contains a read-only Streamlit data-management dashboard and controlled XLSX import prototypes:

- A database-connected dashboard for imported snapshots, holdings, provenance, and validation status
- Environment-based application settings
- Application logging
- SQLite schema v3 for source documents, versioned holdings snapshots, NAV holdings, derivative disclosures, raw worksheet rows, reported totals, and import validation
- An importer for the supplied Nippon India Flexi Cap portfolio-related workbook that never modifies the source file
- A PPFAS-specific importer that preserves source values, document revisions, and unresolved weights separately from analysis readiness

The importer records the 30 September 2026 workbook as `PARTIAL_DISCLOSURE`: the source aggregates sub-1% equity positions into “Other Domestic Equity.” It stores no inferred ISINs and does not expose the snapshot through the analysis-ready database view. The original workbook is not modified.

The deterministic analytics engine is implemented in `fundlens/analytics/`, with `analyze_portfolio()` as its portfolio-level entry point. The read-only Portfolio Analytics dashboard tab passes only latest imported snapshots from the canonical analysis-ready view to the engine. Inputs must explicitly declare complete disclosure, passing reconciliation, and analysis readiness; partial, blocked, unsynchronized, or unreconciled snapshots cannot enter calculations. It uses stable security identifiers, keeps unknown and aggregate exposure explicit, and does not infer classifications or normalize stock and sector exposure to 100% of equity. Pairwise overlap requires synchronized, complete security-level equity disclosures. The engine itself has no database, external API, or AI dependencies.

The standalone `fundlens/performance/` foundation validates synthetic NAV series and calculates NAV-only CAGR using actual elapsed calendar days. Its separate `fundlens.performance.xirr` module calculates investor cash-flow XIRR using dated transactions and an optional externally supplied terminal value. Same-date flows are netted in Decimal before solver conversion; net amounts that cannot round-trip through the float solver are rejected. XIRR uses a bounded log-rate scan and bisection solver (rates from -99.9999% to 100,000,000%, 1e-12 log-rate tolerance, 200 iterations per bracket); domain endpoints use a 1e-10 relative NPV tolerance. Detected multiple roots are reported as ambiguous, no root in range reports `NO_CONVERGENCE`, and no guessed-rate fallback is used. Tangential roots and closely spaced root pairs may be missed if they do not cross the NPV axis between scan points. No NAV ingestion, benchmark integration, or distribution-adjusted IDCW NAV calculation is included.

Analytics dashboard tests use synthetic snapshots and temporary databases. Broader holdings ingestion and external API connections have **not** been implemented. NAV availability does not imply holdings availability. Data sources and usage rights must be verified before broader holdings analysis is built.

The PPFAS importer is a controlled prototype for the inspected `PPFCF` workbook layout, not a generic AMC parser. It records derivative disclosures separately from NAV holdings and stores workbook row provenance. Text-formatted weights remain unchanged in `raw_weight_value`, with normalized weights left `NULL`; any such unresolved value marks the snapshot `BLOCKED` and excludes it from `analysis_ready_holdings_snapshots`. Same-scheme, same-date document revisions are retained; later revisions remain inactive unless explicitly activated.

Existing schema-v2 databases are **not migrated automatically**. The explicit `migrate_database_v2_to_v3(database_path, backup_path)` operation creates a non-overwriting backup and migrates transactionally. Migrated snapshots start as `UNASSESSED`; neither partial nor complete legacy disclosures are considered analysis-ready without explicit readiness validation. The analysis-ready view also requires a complete disclosure. The development database at `data/fundlens.db` was migrated on 10 December 2026 after a disposable-copy rehearsal; its Nippon snapshot remains `PARTIAL_DISCLOSURE` and `UNASSESSED`. This does not authorize migration of any production database.

## Requirements

- Windows 11 (other platforms may work but are not the current setup target)
- Python 3.11 or newer
- Git

Dependencies are listed in `requirements.txt`. No database server is required for the local SQLite foundation.

## Setup on Windows PowerShell

From the project directory:

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

The `.env` file is optional for defaults and is ignored by Git. The copy command leaves an existing `.env` untouched. Configure values there as needed. Do not put real API keys in `.env.example`, source code, screenshots, logs, or commits.

## Run the application

```powershell
.\.venv\Scripts\python.exe -m streamlit run app.py
```

The dashboard reads the configured SQLite database at `data/fundlens.db` by default using a read-only connection. It does not create, migrate, or import database content. Initialize or migrate a database separately using the approved database operation. The database and its SQLite sidecar files are excluded from Git.

The dashboard tabs are Overview, Fund Explorer, Data Quality, Source Registry, and Portfolio Analytics. Portfolio Analytics is read-only and selects only eligible latest snapshots; it does not import data or update the database. Source Registry reads the version-controlled registry JSON through its Pydantic loader and displays recorded evidence and permissions without changing or enabling any source.

## Run tests

```powershell
.\.venv\Scripts\python.exe -m pytest
```

Tests use temporary databases and the supplied workbook. Malformed test workbooks are created only in pytest temporary directories.

## Import the inspected workbook

The controlled prototype imports `data/raw/nippon_flexicap_sep2026.xlsx` into the configured SQLite database:

```powershell
.\.venv\Scripts\python.exe -m fundlens.importers.nippon_flexicap
```

It records document provenance, original worksheet row numbers, validation results, and the partial-disclosure scope. It rejects duplicate source-document checksums and malformed workbook layouts. The Grand Total is excluded from holding records, and missing identifiers remain `NULL`. Re-importing the same file is intentionally refused.

## Import the inspected PPFAS workbook

The PPFAS importer requires a direct source URL and an explicit database path. Use a disposable or development database, and first run the explicit v2-to-v3 migration on a copy if the database is still at schema v2:

```powershell
.\.venv\Scripts\python.exe -m fundlens.importers.ppfas_flexicap `
  --workbook "data\raw\ppfas_flexicap_nov2026.xlsx" `
  --database "$env:TEMP\fundlens-ppfas-dev.db" `
  --source-url "https://amc.ppfas.com/downloads/portfolio-disclosure/2026/PPFCF_PPFAS_Monthly_Portfolio_Report_November_30_2026.xlsx?09122026"
```

The source route is listed on the [official PPFAS portfolio disclosure page](https://amc.ppfas.com/downloads/portfolio-disclosure/). The importer has a regression test against the actual November 2026 workbook, including the repo/TREPS and option column layouts. Five text-formatted NAV weights and five derivative exposures remain verbatim in raw fields, with normalized values `NULL`; the snapshot remains `BLOCKED` and excluded from analysis-ready holdings. `NIL` subtotal rows are retained separately and currently cause a numeric-format validation failure.

The importer refuses a schema-v2 database rather than migrating it implicitly. A later same-date document is retained as a new inactive revision; use `--activate-revision` only when intentionally switching the active revision. Keep imports in a disposable or development database until all blocking validation results are resolved.

## Configuration

Settings are read from process environment variables and, if present, `.env`. Existing process variables take precedence over `.env`.

| Variable | Default | Purpose |
|---|---|---|
| `APP_ENV` | `development` | Application environment: `development`, `test`, or `production` |
| `LOG_LEVEL` | `INFO` | Logging level: `DEBUG`, `INFO`, `WARNING`, `ERROR`, or `CRITICAL` |
| `DATABASE_PATH` | `data/fundlens.db` | SQLite database file path; relative paths resolve from the project root |
| `LLM_PROVIDER` | `none` | Reserved provider selection: `none`, `gemini`, or `openai`; no LLM is connected yet |
| `GEMINI_API_KEY` | unset | Reserved secret for a future Gemini integration |
| `OPENAI_API_KEY` | unset | Reserved secret for a future OpenAI integration |

Never commit `.env` or any file containing credentials. The example file contains only blank API-key values.

## Source registry and rights gate

The offline, version-controlled source registry is in `fundlens/sources/registry.json`; Pydantic models, validation, and the eligibility evaluator are in `fundlens/sources/registry.py`. The registry is descriptive only: it does not fetch data, change the SQLite schema, or automatically enable a source.

To add a source:

1. Add its organization with an official domain and its source with an official URL. Use empty formats and `UNKNOWN` values when they have not been verified.
2. Add dated evidence records linked to that source. Use `FIRST_PARTY_SAMPLE` only for an inspected real sample, record its reporting date and measured SHA-256, and use `TEST_RESULT` for reproducible local validation. Record marketing material as `VENDOR_CLAIM`; it cannot verify a capability or sample.
3. Set a capability to `YES` or `NO` only when its `evidence_ids` support that claim. Sample-dependent holdings fields require sample or test evidence. Omitted capability values default to `UNKNOWN`, never `NO`.
4. Record one rights assessment for every source and intended use: `ACCESS`, `DOWNLOAD`, `HISTORICAL_STORAGE`, `INTERNAL_ANALYSIS`, `DERIVED_DISPLAY`, `RAW_REDISTRIBUTION`, and `COMMERCIAL_USE`. Link permission evidence and state its scope and effective/expiry dates. A permission for one use does not authorize another.
5. Keep `operational_status` at `NOT_ENABLED` until a reviewed decision is explicitly recorded. An accessible URL, a vendor claim, or a successful parser test is not a usage license.

`load_registry()` validates IDs, URLs, source/organization/evidence references, capability evidence, and complete rights records. `evaluate_eligibility()` is a pure, fail-closed check: it requires a verified route, current evidence (90 days by default), all requested capabilities, explicit `ALLOWED_WITH_SCOPE` permissions whose normalized scope exactly matches the requested product scope, and commercial permission for production use. Expired, restricted, unknown, missing, stale, or mismatched evidence blocks eligibility. A passing result is only an eligibility decision; it does not change the source's recorded `operational_status`. Activation requires a separate, explicit registry update after review. A pilot also requires explicit permissions covering the pilot activities.

`UNKNOWN` means permission or capability has not been established. It is not consent, a denial, or an implied license. In particular, public accessibility never implies commercial rights.

## Initial structure

```text
.
├── .env.example
├── .gitignore
├── .streamlit/
│   └── config.toml
├── .vscode/
│   └── settings.json
├── README.md
├── app.py
├── fundlens/
│   ├── __init__.py
│   ├── config.py
│   ├── logging_config.py
│   ├── database/
│   │   ├── __init__.py
│   │   └── connection.py
│   ├── importers/
│       ├── __init__.py
│       ├── nippon_flexicap.py
│       └── ppfas_flexicap.py
│   └── sources/
│       ├── __init__.py
│       ├── registry.json
│       └── registry.py
├── requirements.txt
├── pytest.ini
└── tests/
    ├── test_config.py
    ├── test_database.py
    ├── test_nippon_flexicap_importer.py
    ├── test_ppfas_flexicap_importer.py
    └── test_source_registry.py
```

Local SQLite databases and all downloaded raw financial source files under `data/raw/` are ignored by Git. Review source terms before using any disclosure for analysis or redistribution.

## Design boundaries

- Keep UI code in `app.py` and reusable application services in `fundlens/`.
- Keep provider integrations separate from financial calculations when those phases are approved.
- Preserve source dates, retrieval times, and provenance for future financial data.
- Do not interpret missing data as zero.
- Treat AI as an explanation layer for verified calculations, not a source of financial metrics or investment recommendations.
