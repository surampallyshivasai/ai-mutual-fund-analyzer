import sqlite3
from datetime import date
from pathlib import Path

import pytest
from openpyxl import Workbook

from fundlens.importers.nippon_flexicap import (
    DuplicateImportError,
    InvalidWorkbookError,
    WorkbookImportError,
    import_nippon_flexicap_workbook,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SOURCE_WORKBOOK = (
    PROJECT_ROOT / "data" / "raw" / "nippon_flexicap_sep2026.xlsx"
)


@pytest.fixture
def imported_snapshot(tmp_path):
    database_path = tmp_path / "fundlens.db"
    summary = import_nippon_flexicap_workbook(
        SOURCE_WORKBOOK,
        database_path,
    )
    return database_path, summary


def test_imports_36_named_equity_positions(imported_snapshot):
    database_path, summary = imported_snapshot

    with sqlite3.connect(database_path) as connection:
        records = connection.execute(
            """
            SELECT original_security_name, asset_type, isin, weight_to_net_assets
            FROM holding_records
            WHERE snapshot_id = ? AND position_kind = 'SECURITY'
            """,
            (summary.snapshot_id,),
        ).fetchall()

    assert summary.named_security_count == 36
    assert summary.reporting_date == date(2026, 9, 30)
    assert len(records) == 36
    assert all(record[1] == "Equity" for record in records)
    assert all(record[2] is None for record in records)


def test_preserves_other_domestic_equity_as_aggregate(imported_snapshot):
    database_path, summary = imported_snapshot

    with sqlite3.connect(database_path) as connection:
        aggregate = connection.execute(
            """
            SELECT original_security_name, asset_type, normalized_security_name,
                   isin, position_kind, weight_to_net_assets
            FROM holding_records
            WHERE snapshot_id = ? AND position_kind = 'AGGREGATE'
            """,
            (summary.snapshot_id,),
        ).fetchone()

    assert aggregate == (
        "Other Domestic Equity (Less than 1% of the corpus)",
        "Equity",
        None,
        None,
        "AGGREGATE",
        pytest.approx(0.2861),
    )
    assert summary.aggregate_count == 1


def test_preserves_net_current_assets_as_non_equity_balance(imported_snapshot):
    database_path, summary = imported_snapshot

    with sqlite3.connect(database_path) as connection:
        balance = connection.execute(
            """
            SELECT original_security_name, asset_type, position_kind,
                   weight_to_net_assets
            FROM holding_records
            WHERE snapshot_id = ? AND position_kind = 'BALANCE'
            """,
            (summary.snapshot_id,),
        ).fetchone()

    assert balance[:3] == (
        "Net Current Assets",
        "Net Current Assets",
        "BALANCE",
    )
    assert balance[3] == pytest.approx(0.0098)
    assert summary.balance_count == 1


def test_excludes_grand_total_from_holding_records(imported_snapshot):
    database_path, summary = imported_snapshot

    with sqlite3.connect(database_path) as connection:
        count, grand_total_records = connection.execute(
            """
            SELECT COUNT(*),
                   SUM(CASE WHEN original_security_name = 'Grand Total' THEN 1 ELSE 0 END)
            FROM holding_records
            WHERE snapshot_id = ?
            """,
            (summary.snapshot_id,),
        ).fetchone()

    assert count == 38
    assert grand_total_records == 0


def test_position_weights_reconcile_to_100_percent(imported_snapshot):
    database_path, summary = imported_snapshot

    with sqlite3.connect(database_path) as connection:
        stored_total = connection.execute(
            """
            SELECT SUM(weight_to_net_assets)
            FROM holding_records
            WHERE snapshot_id = ?
            """,
            (summary.snapshot_id,),
        ).fetchone()[0]
        scope, status = connection.execute(
            """
            SELECT disclosure_scope, reconciliation_status
            FROM holdings_snapshots
            WHERE snapshot_id = ?
            """,
            (summary.snapshot_id,),
        ).fetchone()
        checks = connection.execute(
            """
            SELECT result FROM import_validation_results
            WHERE snapshot_id = ? AND check_name = 'WEIGHT_RECONCILIATION'
            """,
            (summary.snapshot_id,),
        ).fetchone()

    assert stored_total == pytest.approx(1.0)
    assert summary.reconciled_weight == 1
    assert scope == "PARTIAL_DISCLOSURE"
    assert status == "PASS"
    assert checks == ("PASS",)


def test_partial_snapshot_is_not_exposed_as_analysis_ready(imported_snapshot):
    database_path, summary = imported_snapshot

    with sqlite3.connect(database_path) as connection:
        ready_count = connection.execute(
            """
            SELECT COUNT(*) FROM analysis_ready_holdings_snapshots
            WHERE snapshot_id = ?
            """,
            (summary.snapshot_id,),
        ).fetchone()[0]
        readiness_status = connection.execute(
            """
            SELECT analysis_readiness_status FROM holdings_snapshots
            WHERE snapshot_id = ?
            """,
            (summary.snapshot_id,),
        ).fetchone()[0]

    assert ready_count == 0
    assert readiness_status == "UNASSESSED"


def test_duplicate_document_import_is_refused_without_duplicate_rows(
    tmp_path,
):
    database_path = tmp_path / "fundlens.db"
    first = import_nippon_flexicap_workbook(SOURCE_WORKBOOK, database_path)

    with pytest.raises(DuplicateImportError):
        import_nippon_flexicap_workbook(SOURCE_WORKBOOK, database_path)

    with sqlite3.connect(database_path) as connection:
        source_count = connection.execute(
            "SELECT COUNT(*) FROM source_documents"
        ).fetchone()[0]
        snapshot_count = connection.execute(
            "SELECT COUNT(*) FROM holdings_snapshots"
        ).fetchone()[0]
        position_count = connection.execute(
            "SELECT COUNT(*) FROM holding_records WHERE snapshot_id = ?",
            (first.snapshot_id,),
        ).fetchone()[0]

    assert source_count == 1
    assert snapshot_count == 1
    assert position_count == 38


def test_malformed_xlsx_is_recorded_as_failed_without_snapshot(tmp_path):
    workbook_path = tmp_path / "malformed.xlsx"
    workbook_path.write_bytes(b"not an xlsx file")
    database_path = tmp_path / "fundlens.db"

    with pytest.raises(InvalidWorkbookError):
        import_nippon_flexicap_workbook(workbook_path, database_path)

    with sqlite3.connect(database_path) as connection:
        status = connection.execute(
            "SELECT import_status FROM source_documents"
        ).fetchone()
        snapshot_count = connection.execute(
            "SELECT COUNT(*) FROM holdings_snapshots"
        ).fetchone()[0]
        result = connection.execute(
            "SELECT result FROM import_validation_results"
        ).fetchone()

    assert status == ("FAILED",)
    assert snapshot_count == 0
    assert result == ("FAIL",)


def test_workbook_without_expected_sheet_is_rejected_and_audited(tmp_path):
    workbook_path = tmp_path / "wrong-layout.xlsx"
    workbook = Workbook()
    workbook.active.title = "Wrong Sheet"
    workbook.save(workbook_path)
    database_path = tmp_path / "fundlens.db"

    with pytest.raises(WorkbookImportError, match="Required worksheet"):
        import_nippon_flexicap_workbook(workbook_path, database_path)

    with sqlite3.connect(database_path) as connection:
        status = connection.execute(
            "SELECT import_status FROM source_documents"
        ).fetchone()
        snapshot_count = connection.execute(
            "SELECT COUNT(*) FROM holdings_snapshots"
        ).fetchone()[0]

    assert status == ("FAILED",)
    assert snapshot_count == 0
