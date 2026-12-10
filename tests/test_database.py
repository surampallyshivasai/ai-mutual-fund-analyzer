import sqlite3

import pytest

from fundlens.database.connection import (
    SCHEMA_VERSION,
    create_connection,
    initialize_database,
    migrate_database_v2_to_v3,
)


def test_initialize_database_creates_schema_and_metadata(tmp_path):
    database_path = tmp_path / "data" / "fundlens.db"

    initialize_database(database_path)

    assert database_path.is_file()
    connection = create_connection(database_path)
    try:
        tables = connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
        metadata = connection.execute(
            "SELECT metadata_key, metadata_value FROM app_metadata"
        ).fetchall()
    finally:
        connection.close()

    assert {
        row["name"] for row in tables
    } == {
        "app_metadata",
        "source_documents",
        "holdings_snapshots",
        "holding_records",
        "source_workbook_rows",
        "derivative_records",
        "reported_portfolio_totals",
        "import_validation_results",
    }
    assert [(row["metadata_key"], row["metadata_value"]) for row in metadata] == [
        ("schema_version", SCHEMA_VERSION)
    ]


def test_initialize_database_is_idempotent(tmp_path):
    database_path = tmp_path / "fundlens.db"

    initialize_database(database_path)
    initialize_database(database_path)

    with sqlite3.connect(database_path) as connection:
        count = connection.execute(
            "SELECT COUNT(*) FROM app_metadata WHERE metadata_key = ?",
            ("schema_version",),
        ).fetchone()[0]

    assert count == 1


def test_initialize_database_preserves_existing_metadata_during_upgrade(tmp_path):
    database_path = tmp_path / "existing.db"
    connection = sqlite3.connect(database_path)
    try:
        connection.execute(
            """
            CREATE TABLE app_metadata (
                metadata_key TEXT PRIMARY KEY,
                metadata_value TEXT NOT NULL
            )
            """
        )
        connection.executemany(
            "INSERT INTO app_metadata VALUES (?, ?)",
            [("schema_version", "1"), ("existing_setting", "preserve-me")],
        )
        connection.commit()
    finally:
        connection.close()

    initialize_database(database_path)

    connection = create_connection(database_path)
    try:
        metadata = {
            row["metadata_key"]: row["metadata_value"]
            for row in connection.execute(
                "SELECT metadata_key, metadata_value FROM app_metadata"
            )
        }
    finally:
        connection.close()

    assert metadata == {
        "schema_version": SCHEMA_VERSION,
        "existing_setting": "preserve-me",
    }


def _create_schema_v2_database(database_path, *, dependent_record=False):
    with sqlite3.connect(database_path) as connection:
        connection.executescript(
            """
            PRAGMA foreign_keys = ON;
            CREATE TABLE app_metadata (
                metadata_key TEXT PRIMARY KEY,
                metadata_value TEXT NOT NULL
            );
            INSERT INTO app_metadata VALUES ('schema_version', '2');
            CREATE TABLE source_documents (
                source_document_id INTEGER PRIMARY KEY,
                source_name TEXT NOT NULL,
                source_url TEXT,
                source_path TEXT NOT NULL,
                original_filename TEXT NOT NULL,
                sha256 TEXT NOT NULL UNIQUE,
                file_size_bytes INTEGER NOT NULL,
                retrieved_at_utc TEXT NOT NULL,
                import_status TEXT NOT NULL,
                error_message TEXT
            );
            CREATE TABLE holdings_snapshots (
                snapshot_id INTEGER PRIMARY KEY,
                source_document_id INTEGER NOT NULL
                    REFERENCES source_documents(source_document_id),
                scheme_name TEXT NOT NULL,
                scheme_variant TEXT NOT NULL,
                reporting_date TEXT NOT NULL,
                disclosure_scope TEXT NOT NULL,
                weight_basis TEXT NOT NULL,
                reconciled_weight REAL NOT NULL,
                reconciliation_status TEXT NOT NULL
            );
            CREATE TABLE holding_records (
                holding_record_id INTEGER PRIMARY KEY,
                snapshot_id INTEGER NOT NULL
                    REFERENCES holdings_snapshots(snapshot_id),
                source_row INTEGER NOT NULL,
                original_security_name TEXT NOT NULL,
                normalized_security_name TEXT,
                isin TEXT,
                asset_type TEXT NOT NULL,
                industry_or_rating TEXT,
                position_kind TEXT NOT NULL,
                weight_to_net_assets REAL NOT NULL
                    CHECK (weight_to_net_assets >= 0),
                UNIQUE(snapshot_id, source_row)
            );
            CREATE TABLE import_validation_results (
                validation_result_id INTEGER PRIMARY KEY,
                source_document_id INTEGER NOT NULL
                    REFERENCES source_documents(source_document_id),
                snapshot_id INTEGER REFERENCES holdings_snapshots(snapshot_id),
                check_name TEXT NOT NULL,
                result TEXT NOT NULL,
                observed_value TEXT,
                expected_value TEXT,
                message TEXT NOT NULL,
                validated_at_utc TEXT NOT NULL
            );
            CREATE VIEW analysis_ready_holdings_snapshots AS
            SELECT snapshot_id FROM holdings_snapshots
            WHERE disclosure_scope = 'COMPLETE_DISCLOSURE'
              AND reconciliation_status = 'PASS';
            """
        )
        connection.execute(
            """
            INSERT INTO source_documents VALUES (
                11, 'Nippon source', NULL, 'raw.xlsx', 'raw.xlsx',
                ?, 100, '2026-10-01T00:00:00+00:00', 'IMPORTED', NULL
            )
            """,
            ("a" * 64,),
        )
        connection.execute(
            """
            INSERT INTO holdings_snapshots VALUES (
                22, 11, 'Nippon India Flexi Cap Fund',
                'NOT_SPECIFIED_IN_SOURCE', '2026-09-30',
                'PARTIAL_DISCLOSURE', 'PERCENT_TO_NET_ASSETS', 1.0, 'PASS'
            )
            """
        )
        connection.execute(
            """
            INSERT INTO holding_records VALUES (
                33, 22, 14, 'Other Domestic Equity', NULL, NULL,
                'Equity', NULL, 'AGGREGATE', 0.2861
            )
            """
        )
        connection.execute(
            """
            INSERT INTO import_validation_results VALUES (
                44, 11, 22, 'WEIGHT_RECONCILIATION', 'PASS',
                '1.0', '1.0', 'Weights reconcile.', '2026-10-01T00:00:00+00:00'
            )
            """
        )
        if dependent_record:
            connection.executescript(
                """
                CREATE TABLE holding_record_notes (
                    note_id INTEGER PRIMARY KEY,
                    holding_record_id INTEGER NOT NULL
                        REFERENCES holding_records(holding_record_id)
                );
                INSERT INTO holding_record_notes VALUES (55, 33);
                """
            )


def test_v2_to_v3_migration_preserves_existing_ids_and_validation_history(tmp_path):
    database_path = tmp_path / "schema-v2.db"
    backup_path = tmp_path / "backups" / "schema-v2-backup.db"
    _create_schema_v2_database(database_path)

    migrate_database_v2_to_v3(database_path, backup_path)

    connection = create_connection(database_path)
    try:
        assert connection.execute(
            "SELECT metadata_value FROM app_metadata WHERE metadata_key = 'schema_version'"
        ).fetchone()[0] == "3"
        assert tuple(
            connection.execute(
                """
                SELECT source_document_id, snapshot_id, scheme_name, reporting_date,
                       analysis_readiness_status, revision_number, is_active_revision
                FROM holdings_snapshots
                """
            ).fetchone()
        ) == (
            11,
            22,
            "Nippon India Flexi Cap Fund",
            "2026-09-30",
            "UNASSESSED",
            1,
            1,
        )
        assert tuple(
            connection.execute(
                """
                SELECT holding_record_id, snapshot_id, source_row,
                       original_security_name, position_kind,
                       weight_to_net_assets, raw_weight_value, weight_parse_status
                FROM holding_records
                """
            ).fetchone()
        ) == (33, 22, 14, "Other Domestic Equity", "AGGREGATE", 0.2861, "0.2861", "PARSED")
        assert tuple(
            connection.execute(
                """
                SELECT validation_result_id, source_document_id, snapshot_id,
                       check_name, result, blocks_analysis
                FROM import_validation_results
                """
            ).fetchone()
        ) == (44, 11, 22, "WEIGHT_RECONCILIATION", "PASS", 0)
        assert connection.execute(
            """
            SELECT COUNT(*) FROM analysis_ready_holdings_snapshots
            WHERE snapshot_id = 22
            """
        ).fetchone()[0] == 0
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        connection.close()

    assert backup_path.is_file()
    with sqlite3.connect(backup_path) as backup:
        assert backup.execute(
            "SELECT metadata_value FROM app_metadata WHERE metadata_key = 'schema_version'"
        ).fetchone()[0] == "2"
        assert backup.execute(
            "SELECT holding_record_id FROM holding_records"
        ).fetchone()[0] == 33


def test_v2_to_v3_migration_does_not_assess_complete_legacy_snapshot(tmp_path):
    database_path = tmp_path / "schema-v2-complete.db"
    backup_path = tmp_path / "schema-v2-complete-backup.db"
    _create_schema_v2_database(database_path)
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            """
            UPDATE holdings_snapshots
            SET disclosure_scope = 'COMPLETE_DISCLOSURE'
            WHERE snapshot_id = 22
            """
        )

    migrate_database_v2_to_v3(database_path, backup_path)

    connection = create_connection(database_path)
    try:
        assert tuple(
            connection.execute(
                """
                SELECT disclosure_scope, reconciliation_status,
                       analysis_readiness_status
                FROM holdings_snapshots WHERE snapshot_id = 22
                """
            ).fetchone()
        ) == ("COMPLETE_DISCLOSURE", "PASS", "UNASSESSED")
        assert connection.execute(
            """
            SELECT COUNT(*) FROM analysis_ready_holdings_snapshots
            WHERE snapshot_id = 22
            """
        ).fetchone()[0] == 0
    finally:
        connection.close()


def test_partial_legacy_snapshot_stays_excluded_if_status_is_set_ready(tmp_path):
    database_path = tmp_path / "schema-v2-partial.db"
    backup_path = tmp_path / "schema-v2-partial-backup.db"
    _create_schema_v2_database(database_path)

    migrate_database_v2_to_v3(database_path, backup_path)

    connection = create_connection(database_path)
    try:
        connection.execute(
            """
            UPDATE holdings_snapshots
            SET analysis_readiness_status = 'READY'
            WHERE snapshot_id = 22
            """
        )
        assert connection.execute(
            """
            SELECT COUNT(*) FROM analysis_ready_holdings_snapshots
            WHERE snapshot_id = 22
            """
        ).fetchone()[0] == 0
    finally:
        connection.close()


def test_v2_to_v3_migration_rolls_back_if_foreign_key_blocks_table_rebuild(tmp_path):
    database_path = tmp_path / "schema-v2.db"
    backup_path = tmp_path / "schema-v2-backup.db"
    _create_schema_v2_database(database_path, dependent_record=True)

    with pytest.raises(sqlite3.IntegrityError):
        migrate_database_v2_to_v3(database_path, backup_path)

    with sqlite3.connect(database_path) as connection:
        assert connection.execute(
            "SELECT metadata_value FROM app_metadata WHERE metadata_key = 'schema_version'"
        ).fetchone()[0] == "2"
        assert connection.execute(
            "SELECT holding_record_id FROM holding_records"
        ).fetchone()[0] == 33
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(source_documents)")
        }
        assert "parser_version" not in columns
        assert connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name = 'holding_records_v3'"
        ).fetchone() is None

    assert backup_path.is_file()
