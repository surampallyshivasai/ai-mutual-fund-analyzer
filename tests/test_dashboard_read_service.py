import sqlite3

import pytest

from fundlens.database.connection import create_connection, initialize_database
from fundlens.database.read_service import (
    DashboardDatabaseNotFoundError,
    DashboardReadService,
    DashboardSchemaError,
)


def _create_database(tmp_path, *, add_snapshot=True):
    database_path = tmp_path / "fundlens.db"
    initialize_database(database_path)

    if not add_snapshot:
        return database_path

    connection = create_connection(database_path)
    try:
        with connection:
            connection.execute(
                """
                INSERT INTO source_documents (
                    source_name, source_url, source_path, original_filename,
                    sha256, file_size_bytes, retrieved_at_utc, import_status,
                    error_message, parser_version
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, 'IMPORTED', NULL, ?)
                """,
                (
                    "Test AMC portfolio",
                    "https://example.test/portfolio.xlsx",
                    "portfolio.xlsx",
                    "portfolio.xlsx",
                    "a" * 64,
                    123,
                    "2026-10-01T00:00:00+00:00",
                    "test-parser",
                ),
            )
            connection.execute(
                """
                INSERT INTO holdings_snapshots (
                    source_document_id, scheme_name, scheme_variant,
                    reporting_date, disclosure_scope, weight_basis,
                    reconciled_weight, reconciliation_status,
                    revision_number, is_active_revision,
                    analysis_readiness_status
                )
                VALUES (
                    1, 'Example Flexi Cap Fund', 'Direct Growth',
                    '2026-09-30', 'PARTIAL_DISCLOSURE',
                    'PERCENT_TO_NET_ASSETS', 1.0, 'PASS', 1, 1, 'UNASSESSED'
                )
                """
            )
            connection.executemany(
                """
                INSERT INTO holding_records (
                    snapshot_id, source_row, original_security_name,
                    asset_type, position_kind, weight_to_net_assets, isin
                )
                VALUES (1, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (5, "Example Company", "Equity", "SECURITY", 0.70, None),
                    (
                        6,
                        "Other Domestic Equity",
                        "Equity",
                        "AGGREGATE",
                        0.29,
                        None,
                    ),
                    (
                        7,
                        "Net Current Assets",
                        "Net Current Assets",
                        "BALANCE",
                        0.01,
                        None,
                    ),
                ],
            )
            connection.executemany(
                """
                INSERT INTO import_validation_results (
                    source_document_id, snapshot_id, check_name, result,
                    observed_value, expected_value, message,
                    validated_at_utc, blocks_analysis
                )
                VALUES (1, 1, ?, ?, ?, ?, ?, ?, 0)
                """,
                [
                    (
                        "WEIGHT_RECONCILIATION",
                        "PASS",
                        "1.0",
                        "1.0",
                        "Weights reconcile.",
                        "2026-10-01T00:00:00+00:00",
                    ),
                    (
                        "SECURITY_IDENTIFIERS",
                        "WARNING",
                        "ISIN not provided",
                        "Missing ISIN remains NULL",
                        "No identifier was inferred.",
                        "2026-10-01T00:00:00+00:00",
                    ),
                ],
            )
    finally:
        connection.close()

    return database_path


def test_load_dashboard_returns_overview_snapshots_and_validations(tmp_path):
    database_path = _create_database(tmp_path)

    dashboard = DashboardReadService(database_path).load_dashboard()

    assert dashboard.overview.imported_schemes == 1
    assert dashboard.overview.snapshots == 1
    assert dashboard.overview.holding_records == 3
    assert dashboard.overview.analysis_ready_snapshots == 0
    assert dashboard.overview.latest_reporting_date == "2026-09-30"
    assert dashboard.overview.data_quality_status == "NEEDS REVIEW"
    assert dashboard.overview.validation_passes == 1
    assert dashboard.overview.validation_warnings == 1
    assert dashboard.overview.validation_failures == 0
    assert dashboard.overview.partial_snapshots == 1
    assert dashboard.overview.unassessed_snapshots == 1

    assert len(dashboard.snapshots) == 1
    snapshot = dashboard.snapshots[0]
    assert snapshot.scheme_name == "Example Flexi Cap Fund"
    assert snapshot.disclosure_scope == "PARTIAL_DISCLOSURE"
    assert snapshot.readiness_status == "UNASSESSED"
    assert snapshot.holding_record_count == 3
    assert [result.result for result in dashboard.validation_results] == [
        "PASS",
        "WARNING",
    ]


def test_snapshot_holdings_keep_position_kinds_and_missing_weights(tmp_path):
    database_path = _create_database(tmp_path)

    holdings = DashboardReadService(database_path).get_snapshot_holdings(1)

    assert [holding.position_kind for holding in holdings] == [
        "SECURITY",
        "AGGREGATE",
        "BALANCE",
    ]
    assert holdings[0].weight_to_net_assets == pytest.approx(0.70)
    assert holdings[1].security_name == "Other Domestic Equity"
    assert holdings[1].isin is None
    assert holdings[2].asset_type == "Net Current Assets"
    assert holdings[2].weight_to_net_assets == pytest.approx(0.01)


def test_empty_database_returns_zeroed_dashboard_state(tmp_path):
    database_path = _create_database(tmp_path, add_snapshot=False)

    dashboard = DashboardReadService(database_path).load_dashboard()

    assert dashboard.overview.imported_schemes == 0
    assert dashboard.overview.snapshots == 0
    assert dashboard.overview.holding_records == 0
    assert dashboard.overview.analysis_ready_snapshots == 0
    assert dashboard.overview.latest_reporting_date is None
    assert dashboard.overview.data_quality_status == "NO DATA"
    assert dashboard.snapshots == ()
    assert dashboard.validation_results == ()


def test_failed_validation_marks_data_quality_blocked(tmp_path):
    database_path = _create_database(tmp_path)
    with create_connection(database_path) as connection:
        connection.execute(
            """
            UPDATE import_validation_results
            SET result = 'FAIL'
            WHERE check_name = 'SECURITY_IDENTIFIERS'
            """
        )

    dashboard = DashboardReadService(database_path).load_dashboard()

    assert dashboard.overview.data_quality_status == "BLOCKED"
    assert dashboard.overview.validation_failures == 1


def test_quality_is_good_only_for_ready_complete_snapshot(tmp_path):
    database_path = _create_database(tmp_path)
    with create_connection(database_path) as connection:
        connection.execute(
            """
            UPDATE holdings_snapshots
            SET disclosure_scope = 'COMPLETE_DISCLOSURE',
                analysis_readiness_status = 'READY'
            WHERE snapshot_id = 1
            """
        )
        connection.execute(
            "DELETE FROM import_validation_results WHERE result = 'WARNING'"
        )

    dashboard = DashboardReadService(database_path).load_dashboard()

    assert dashboard.overview.analysis_ready_snapshots == 1
    assert dashboard.overview.data_quality_status == "GOOD"


def test_read_service_rejects_writes(tmp_path):
    database_path = _create_database(tmp_path)
    service = DashboardReadService(database_path)

    service.load_dashboard()
    with service._read_connection() as connection:
        with pytest.raises(sqlite3.OperationalError):
            connection.execute(
                "DELETE FROM holdings_snapshots WHERE snapshot_id = 1"
            )

    assert service.load_dashboard().overview.snapshots == 1


def test_missing_database_is_reported_without_creating_it(tmp_path):
    database_path = tmp_path / "missing.db"

    with pytest.raises(DashboardDatabaseNotFoundError):
        DashboardReadService(database_path).load_dashboard()

    assert not database_path.exists()


def test_unsupported_schema_is_reported_without_migration(tmp_path):
    database_path = _create_database(tmp_path, add_snapshot=False)
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            """
            UPDATE app_metadata SET metadata_value = '2'
            WHERE metadata_key = 'schema_version'
            """
        )

    with pytest.raises(DashboardSchemaError, match="requires schema v3"):
        DashboardReadService(database_path).load_dashboard()

    with sqlite3.connect(database_path) as connection:
        assert connection.execute(
            "SELECT metadata_value FROM app_metadata "
            "WHERE metadata_key = 'schema_version'"
        ).fetchone()[0] == "2"
