import json
import sqlite3
from datetime import date
from pathlib import Path

import pytest
from openpyxl import Workbook

from fundlens.database.connection import (
    DatabaseMigrationRequiredError,
    create_connection,
    initialize_database,
)
from fundlens.importers.ppfas_flexicap import (
    DuplicateImportError,
    InvalidWorkbookError,
    WorkbookImportError,
    activate_snapshot_revision,
    import_ppfas_flexicap_workbook,
)


SOURCE_URL = "https://amc.example/portfolio.xlsx"


def _put_row(worksheet, row_number, values):
    for column, value in enumerate(values, start=1):
        cell = worksheet.cell(row=row_number, column=column, value=value)
        if column == 7 and isinstance(value, (int, float)):
            cell.number_format = "0.00%"
        if column == 6 and isinstance(value, (int, float)):
            cell.number_format = "0.00"


def _make_workbook(path: Path, *, unresolved_weights=5, marker=None):
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = "PPFCF"
    worksheet["B1"] = "Parag Parikh Flexi Cap Fund"
    worksheet["B3"] = "Portfolio as on November 30, 2026"
    headers = (
        "Name of the Instrument",
        "ISIN",
        "Industry / Rating",
        "Quantity",
        "Market/Fair Value (Rs. in Lakhs)",
        "% to Net Assets",
        "YTM~",
        "YTC^",
    )
    _put_row(worksheet, 4, ("",) + headers)

    row = 5
    _put_row(worksheet, row, ("", "Equity & Equity Related"))
    row += 1
    for index in range(5):
        source_weight = (
            f"{index + 1}.00%"
            if index < unresolved_weights
            else 0.01
        )
        _put_row(
            worksheet,
            row,
            (
                f"EQ{index + 1}",
                f"Listed Equity {index + 1}",
                f"INE{index + 1:09d}",
                "Industry",
                100 + index,
                100 + index,
                source_weight,
                None,
                None,
            ),
        )
        row += 1
    _put_row(worksheet, row, ("", "Total", "", "", "", 600, 0.60))
    row += 1

    _put_row(worksheet, row, ("", "Money Market Instruments"))
    row += 1
    _put_row(
        worksheet,
        row,
        ("MM1", "Treasury Bill", "IN0000000001", "Sovereign", 100, 100, 0.10),
    )
    row += 1
    _put_row(worksheet, row, ("", "Total", "", "", "", 100, 0.10))
    row += 1

    _put_row(worksheet, row, ("", "Others"))
    row += 1
    _put_row(worksheet, row, ("", "Mutual Fund Units"))
    row += 1
    _put_row(
        worksheet,
        row,
        ("MF1", "Liquid Fund Units", None, "Mutual Fund", 100, 200, 0.20),
    )
    row += 1
    _put_row(worksheet, row, ("", "Sub Total", "", "", "", 200, 0.20))
    row += 1
    _put_row(worksheet, row, ("", "Reverse Repo / TREPS"))
    row += 1
    _put_row(
        worksheet,
        row,
        ("", "Reverse Repo/TREPS", "TREPS", "Repo", 50, 0.05),
    )
    row += 1
    _put_row(worksheet, row, ("", "Total", "", "", "", 50, 0.05))
    row += 1

    _put_row(
        worksheet,
        row,
        ("", "Net Receivables / (Payables)", "", "", "", 50, 0.05),
    )
    row += 1
    _put_row(worksheet, row, ("", "Grand Total", "", "", "", 1000, 1.0))
    row += 1
    _put_row(worksheet, row, ("", "Derivatives"))
    row += 1
    _put_row(worksheet, row, ("", "Index / Stock Futures"))
    row += 1
    _put_row(
        worksheet,
        row,
        ("Instrument-1", "NIFTY 50", "Long", 1, 10, 0.01, "hedge"),
    )
    worksheet.cell(row=row, column=6).number_format = "0.00%"
    row += 1
    _put_row(worksheet, row, ("", "Name of the Instrument", "Direction"))
    row += 1
    _put_row(worksheet, row, ("", "Total", "", "", 10, 0.01))

    if marker is not None:
        worksheet["L1"] = marker
    workbook.save(path)
    return path


@pytest.fixture
def imported_ppfas(tmp_path):
    workbook_path = _make_workbook(tmp_path / "ppfas.xlsx")
    database_path = tmp_path / "fundlens.db"
    summary = import_ppfas_flexicap_workbook(
        workbook_path,
        database_path,
        SOURCE_URL,
    )
    return database_path, summary


def test_preserves_unresolved_weight_text_and_blocks_analysis(imported_ppfas):
    database_path, summary = imported_ppfas

    with sqlite3.connect(database_path) as connection:
        records = connection.execute(
            """
            SELECT raw_weight_value, weight_to_net_assets, weight_parse_status
            FROM holding_records
            WHERE snapshot_id = ? AND asset_type = 'DOMESTIC_EQUITY'
            ORDER BY source_row
            """,
            (summary.snapshot_id,),
        ).fetchall()
        readiness = connection.execute(
            """
            SELECT analysis_readiness_status
            FROM holdings_snapshots WHERE snapshot_id = ?
            """,
            (summary.snapshot_id,),
        ).fetchone()[0]
        ready_count = connection.execute(
            """
            SELECT COUNT(*) FROM analysis_ready_holdings_snapshots
            WHERE snapshot_id = ?
            """,
            (summary.snapshot_id,),
        ).fetchone()[0]

    assert summary.reporting_date == date(2026, 11, 30)
    assert summary.unresolved_weight_count == 5
    assert summary.analysis_readiness_status == "BLOCKED"
    assert records == [
        ("1.00%", None, "UNPARSED"),
        ("2.00%", None, "UNPARSED"),
        ("3.00%", None, "UNPARSED"),
        ("4.00%", None, "UNPARSED"),
        ("5.00%", None, "UNPARSED"),
    ]
    assert readiness == "BLOCKED"
    assert ready_count == 0


def test_keeps_derivatives_out_of_nav_holdings_and_preserves_source_rows(
    imported_ppfas,
):
    database_path, summary = imported_ppfas
    connection = create_connection(database_path)
    try:
        nav_derivatives = connection.execute(
            "SELECT COUNT(*) FROM holding_records WHERE snapshot_id = ? "
            "AND asset_type = 'DERIVATIVE'",
            (summary.snapshot_id,),
        ).fetchone()[0]
        derivative_count = connection.execute(
            "SELECT COUNT(*) FROM derivative_records WHERE snapshot_id = ?",
            (summary.snapshot_id,),
        ).fetchone()[0]
        source_row_count = connection.execute(
            "SELECT COUNT(*) FROM source_workbook_rows WHERE source_document_id = ?",
            (summary.source_document_id,),
        ).fetchone()[0]
        provenance = connection.execute(
            """
            SELECT source_url, sha256, parser_version
            FROM source_documents WHERE source_document_id = ?
            """,
            (summary.source_document_id,),
        ).fetchone()
        derivative = connection.execute(
            """
            SELECT instrument_name, derivative_type, exposure_to_aum,
                   raw_source_values_json
            FROM derivative_records WHERE snapshot_id = ?
            """,
            (summary.snapshot_id,),
        ).fetchone()
        repo_position = connection.execute(
            """
            SELECT isin, asset_type, position_kind, market_value,
                   weight_to_net_assets
            FROM holding_records
            WHERE snapshot_id = ? AND asset_type = 'REPO_TREPS'
            """,
            (summary.snapshot_id,),
        ).fetchone()
    finally:
        connection.close()

    assert nav_derivatives == 0
    assert derivative_count == 1
    assert source_row_count > 15
    assert provenance[0] == SOURCE_URL
    assert len(provenance[1]) == 64
    assert provenance[2] == "1.0.0"
    assert derivative[:3] == ("NIFTY 50", "FUTURE", 0.01)
    assert '"source_value":"NIFTY 50"' in derivative[3]
    assert tuple(repo_position) == (None, "REPO_TREPS", "INSTRUMENT", 50.0, 0.05)


def test_reported_totals_reconcile_without_counting_derivatives(imported_ppfas):
    database_path, summary = imported_ppfas
    with sqlite3.connect(database_path) as connection:
        snapshot_status = connection.execute(
            """
            SELECT reconciled_weight, reconciliation_status
            FROM holdings_snapshots WHERE snapshot_id = ?
            """,
            (summary.snapshot_id,),
        ).fetchone()
        totals_sum = connection.execute(
            """
            SELECT SUM(reported_weight)
            FROM reported_portfolio_totals
            WHERE snapshot_id = ? AND weight_basis = 'PERCENT_TO_NET_ASSETS'
              AND total_kind IN ('TOTAL', 'SUB_TOTAL')
            """,
            (summary.snapshot_id,),
        ).fetchone()[0]
        derivative_total_count = connection.execute(
            """
            SELECT COUNT(*) FROM reported_portfolio_totals
            WHERE snapshot_id = ? AND weight_basis = 'PERCENT_TO_AUM'
            """,
            (summary.snapshot_id,),
        ).fetchone()[0]

    assert snapshot_status == (1.0, "PASS")
    assert totals_sum + 0.05 == pytest.approx(1.0)
    assert derivative_total_count == 1


def test_duplicate_document_import_is_refused_without_extra_rows(tmp_path):
    workbook_path = _make_workbook(tmp_path / "ppfas.xlsx")
    database_path = tmp_path / "fundlens.db"
    first = import_ppfas_flexicap_workbook(workbook_path, database_path, SOURCE_URL)

    with pytest.raises(DuplicateImportError):
        import_ppfas_flexicap_workbook(workbook_path, database_path, SOURCE_URL)

    with sqlite3.connect(database_path) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM source_documents"
        ).fetchone()[0] == 1
        assert connection.execute(
            "SELECT COUNT(*) FROM holdings_snapshots"
        ).fetchone()[0] == 1
        assert connection.execute(
            "SELECT COUNT(*) FROM holding_records WHERE snapshot_id = ?",
            (first.snapshot_id,),
        ).fetchone()[0] == 9


def test_same_date_documents_are_retained_as_explicit_revisions(tmp_path):
    database_path = tmp_path / "fundlens.db"
    first_path = _make_workbook(tmp_path / "first.xlsx", marker="revision one")
    second_path = _make_workbook(tmp_path / "second.xlsx", marker="revision two")

    first = import_ppfas_flexicap_workbook(first_path, database_path, SOURCE_URL)
    second = import_ppfas_flexicap_workbook(second_path, database_path, SOURCE_URL)

    assert first.revision_number == 1
    assert first.is_active_revision is True
    assert second.revision_number == 2
    assert second.is_active_revision is False

    activate_snapshot_revision(database_path, second.snapshot_id)

    with sqlite3.connect(database_path) as connection:
        revisions = connection.execute(
            """
            SELECT snapshot_id, revision_number, is_active_revision
            FROM holdings_snapshots
            ORDER BY revision_number
            """
        ).fetchall()

    assert revisions == [(first.snapshot_id, 1, 0), (second.snapshot_id, 2, 1)]


def test_malformed_workbook_is_audited_without_creating_snapshot(tmp_path):
    workbook_path = tmp_path / "malformed.xlsx"
    workbook_path.write_bytes(b"not an xlsx file")
    database_path = tmp_path / "fundlens.db"

    with pytest.raises(InvalidWorkbookError):
        import_ppfas_flexicap_workbook(workbook_path, database_path, SOURCE_URL)

    with sqlite3.connect(database_path) as connection:
        assert connection.execute(
            "SELECT import_status FROM source_documents"
        ).fetchone() == ("FAILED",)
        assert connection.execute(
            "SELECT COUNT(*) FROM holdings_snapshots"
        ).fetchone()[0] == 0


def test_workbook_without_expected_sheet_is_rejected_and_audited(tmp_path):
    workbook_path = tmp_path / "wrong-layout.xlsx"
    workbook = Workbook()
    workbook.active.title = "Wrong Sheet"
    workbook.save(workbook_path)
    database_path = tmp_path / "fundlens.db"

    with pytest.raises(WorkbookImportError, match="Required worksheet"):
        import_ppfas_flexicap_workbook(
            workbook_path,
            database_path,
            SOURCE_URL,
        )

    with sqlite3.connect(database_path) as connection:
        assert connection.execute(
            "SELECT import_status FROM source_documents"
        ).fetchone() == ("FAILED",)
        assert connection.execute(
            "SELECT COUNT(*) FROM holdings_snapshots"
        ).fetchone()[0] == 0


def test_v2_database_is_not_migrated_implicitly(tmp_path):
    database_path = tmp_path / "schema-v2.db"
    with sqlite3.connect(database_path) as connection:
        connection.executescript(
            """
            CREATE TABLE app_metadata (
                metadata_key TEXT PRIMARY KEY,
                metadata_value TEXT NOT NULL
            );
            INSERT INTO app_metadata VALUES ('schema_version', '2');
            """
        )

    with pytest.raises(DatabaseMigrationRequiredError, match="schema version 2"):
        import_ppfas_flexicap_workbook(
            _make_workbook(tmp_path / "ppfas.xlsx"),
            database_path,
            SOURCE_URL,
        )

    with sqlite3.connect(database_path) as connection:
        assert connection.execute(
            "SELECT metadata_value FROM app_metadata WHERE metadata_key = 'schema_version'"
        ).fetchone()[0] == "2"


def test_failed_database_write_rolls_back_the_entire_import(tmp_path):
    workbook_path = _make_workbook(tmp_path / "ppfas.xlsx")
    database_path = tmp_path / "fundlens.db"
    initialize_database(database_path)
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            """
            CREATE TRIGGER reject_derivatives BEFORE INSERT ON derivative_records
            BEGIN
                SELECT RAISE(ABORT, 'test-trigger');
            END
            """
        )

    with pytest.raises(sqlite3.IntegrityError, match="test-trigger"):
        import_ppfas_flexicap_workbook(
            workbook_path,
            database_path,
            SOURCE_URL,
        )

    with sqlite3.connect(database_path) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM source_documents"
        ).fetchone()[0] == 0
        assert connection.execute(
            "SELECT COUNT(*) FROM holdings_snapshots"
        ).fetchone()[0] == 0
        assert connection.execute(
            "SELECT COUNT(*) FROM holding_records"
        ).fetchone()[0] == 0


def test_actual_november_2026_workbook_column_mappings(tmp_path, request):
    workbook_path = (
        Path(__file__).resolve().parents[1]
        / "data"
        / "raw"
        / "ppfas_flexicap_nov2026.xlsx"
    )
    if not workbook_path.is_file():
        pytest.skip("The actual PPFAS November 2026 workbook is not available.")

    database_path = tmp_path / "fundlens.db"
    request.addfinalizer(lambda: database_path.unlink(missing_ok=True))
    summary = import_ppfas_flexicap_workbook(
        workbook_path,
        database_path,
        "https://amc.ppfas.com/downloads/portfolio-disclosure/2026/"
        "PPFCF_PPFAS_Monthly_Portfolio_Report_November_30_2026.xlsx?09122026",
    )

    connection = create_connection(database_path)
    try:
        repo = connection.execute(
            """
            SELECT market_value, weight_to_net_assets, raw_weight_value,
                   weight_parse_status, raw_source_values_json
            FROM holding_records
            WHERE snapshot_id = ? AND source_row = 138
              AND asset_type = 'REPO_TREPS'
            """,
            (summary.snapshot_id,),
        ).fetchone()
        option = connection.execute(
            """
            SELECT quantity_value, market_value, exposure_to_aum,
                   raw_exposure_value, raw_source_values_json
            FROM derivative_records
            WHERE snapshot_id = ? AND source_row = 172
            """,
            (summary.snapshot_id,),
        ).fetchone()
        unresolved_nav_weights = connection.execute(
            """
            SELECT source_row, raw_weight_value, weight_to_net_assets,
                   weight_parse_status
            FROM holding_records
            WHERE snapshot_id = ? AND source_row BETWEEN 61 AND 65
            ORDER BY source_row
            """,
            (summary.snapshot_id,),
        ).fetchall()
        unresolved_derivative_exposures = connection.execute(
            """
            SELECT source_row, raw_exposure_value, exposure_to_aum
            FROM derivative_records
            WHERE snapshot_id = ? AND source_row BETWEEN 165 AND 169
            ORDER BY source_row
            """,
            (summary.snapshot_id,),
        ).fetchall()
        balance = connection.execute(
            """
            SELECT market_value, weight_to_net_assets
            FROM holding_records
            WHERE snapshot_id = ? AND source_row = 141
            """,
            (summary.snapshot_id,),
        ).fetchone()
        snapshot_status = connection.execute(
            """
            SELECT analysis_readiness_status
            FROM holdings_snapshots WHERE snapshot_id = ?
            """,
            (summary.snapshot_id,),
        ).fetchone()[0]
        ready_count = connection.execute(
            """
            SELECT COUNT(*) FROM analysis_ready_holdings_snapshots
            WHERE snapshot_id = ?
            """,
            (summary.snapshot_id,),
        ).fetchone()[0]
        derivative_nav_count = connection.execute(
            """
            SELECT COUNT(*) FROM holding_records
            WHERE snapshot_id = ? AND asset_type = 'DERIVATIVE'
            """,
            (summary.snapshot_id,),
        ).fetchone()[0]
        grand_total_holding_count = connection.execute(
            """
            SELECT COUNT(*) FROM holding_records
            WHERE snapshot_id = ? AND source_row = 142
            """,
            (summary.snapshot_id,),
        ).fetchone()[0]
        grand_total_record = connection.execute(
            """
            SELECT reported_amount, reported_weight
            FROM reported_portfolio_totals
            WHERE snapshot_id = ? AND source_row = 142
            """,
            (summary.snapshot_id,),
        ).fetchone()
        reported_total_rows = [
            row[0]
            for row in connection.execute(
                """
                SELECT source_row
                FROM reported_portfolio_totals
                WHERE snapshot_id = ?
                ORDER BY source_row
                """,
                (summary.snapshot_id,),
            ).fetchall()
        ]
        total_rows_in_holdings = connection.execute(
            """
            SELECT holding.source_row
            FROM holding_records AS holding
            JOIN reported_portfolio_totals AS total
              ON total.snapshot_id = holding.snapshot_id
             AND total.source_row = holding.source_row
            WHERE holding.snapshot_id = ?
            ORDER BY holding.source_row
            """,
            (summary.snapshot_id,),
        ).fetchall()
        integrity_result = connection.execute(
            "PRAGMA integrity_check"
        ).fetchone()[0]
        foreign_key_violations = connection.execute(
            "PRAGMA foreign_key_check"
        ).fetchall()
    finally:
        connection.close()

    repo_source = {
        cell["cell"]: cell["source_value"]
        for cell in json.loads(repo["raw_source_values_json"])
    }
    option_source = {
        cell["cell"]: cell["source_value"]
        for cell in json.loads(option["raw_source_values_json"])
    }

    assert repo["market_value"] == pytest.approx(464950)
    assert repo["weight_to_net_assets"] == pytest.approx(0.0288)
    assert repo["raw_weight_value"] == "0.0288"
    assert repo["weight_parse_status"] == "PARSED"
    assert repo_source["F138"] == 464950
    assert repo_source["G138"] == 0.0288

    assert option["quantity_value"] == pytest.approx(25545)
    assert option["market_value"] == pytest.approx(1470.47)
    assert option["exposure_to_aum"] == pytest.approx(0.0001)
    assert option["raw_exposure_value"] == "0.0001"
    assert option_source["D172"] == 25545
    assert option_source["E172"] == 1470.47
    assert option_source["F172"] == 0.0001

    assert [
        tuple(row) for row in unresolved_nav_weights
    ] == [
        (row, "$0.00%", None, "UNPARSED")
        for row in range(61, 66)
    ]
    assert [
        tuple(row) for row in unresolved_derivative_exposures
    ] == [
        (row, "$0.00%", None)
        for row in range(165, 170)
    ]
    assert tuple(balance) == pytest.approx((-27895.96, -0.0017))
    assert derivative_nav_count == 0
    assert grand_total_holding_count == 0
    assert reported_total_rows == [
        41, 66, 71, 73, 74, 81, 83, 84, 111, 125, 131, 132, 136, 139, 140,
        142, 170, 173, 174,
    ]
    assert total_rows_in_holdings == []
    assert tuple(grand_total_record) == pytest.approx((16156208.59, 1.0))
    assert snapshot_status == "BLOCKED"
    assert ready_count == 0
    assert integrity_result == "ok"
    assert foreign_key_violations == []
