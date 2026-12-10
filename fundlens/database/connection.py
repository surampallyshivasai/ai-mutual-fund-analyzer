import sqlite3
from pathlib import Path


SCHEMA_VERSION = "3"
PREVIOUS_SCHEMA_VERSION = "2"


_HOLDING_RECORDS_TABLE = """
CREATE TABLE IF NOT EXISTS holding_records (
    holding_record_id INTEGER PRIMARY KEY,
    snapshot_id INTEGER NOT NULL REFERENCES holdings_snapshots (snapshot_id),
    source_row INTEGER NOT NULL CHECK (source_row > 0),
    original_security_name TEXT NOT NULL,
    normalized_security_name TEXT,
    isin TEXT,
    asset_type TEXT NOT NULL,
    industry_or_rating TEXT,
    position_kind TEXT NOT NULL
        CHECK (position_kind IN ('SECURITY', 'INSTRUMENT', 'AGGREGATE', 'BALANCE')),
    weight_to_net_assets REAL,
    raw_weight_value TEXT,
    weight_parse_status TEXT NOT NULL DEFAULT 'PARSED'
        CHECK (weight_parse_status IN ('PARSED', 'UNPARSED', 'NOT_APPLICABLE')),
    instrument_code TEXT,
    quantity_value REAL,
    quantity_unit TEXT,
    market_value REAL,
    market_value_unit TEXT,
    yield_to_maturity REAL,
    yield_to_call REAL,
    source_section TEXT,
    instrument_category TEXT,
    raw_source_values_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE (snapshot_id, source_row)
)
"""

_SCHEMA_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS app_metadata (
        metadata_key TEXT PRIMARY KEY,
        metadata_value TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS source_documents (
        source_document_id INTEGER PRIMARY KEY,
        source_name TEXT NOT NULL,
        source_url TEXT,
        source_path TEXT NOT NULL,
        original_filename TEXT NOT NULL,
        sha256 TEXT NOT NULL UNIQUE CHECK (length(sha256) = 64),
        file_size_bytes INTEGER NOT NULL CHECK (file_size_bytes >= 0),
        retrieved_at_utc TEXT NOT NULL,
        import_status TEXT NOT NULL CHECK (import_status IN ('IMPORTED', 'FAILED')),
        error_message TEXT,
        parser_version TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS holdings_snapshots (
        snapshot_id INTEGER PRIMARY KEY,
        source_document_id INTEGER NOT NULL
            REFERENCES source_documents (source_document_id),
        scheme_name TEXT NOT NULL,
        scheme_variant TEXT NOT NULL,
        reporting_date TEXT NOT NULL,
        disclosure_scope TEXT NOT NULL
            CHECK (disclosure_scope IN ('PARTIAL_DISCLOSURE', 'COMPLETE_DISCLOSURE')),
        weight_basis TEXT NOT NULL,
        reconciled_weight REAL NOT NULL CHECK (reconciled_weight >= 0),
        reconciliation_status TEXT NOT NULL
            CHECK (reconciliation_status IN ('PASS', 'FAIL')),
        revision_number INTEGER NOT NULL DEFAULT 1 CHECK (revision_number > 0),
        is_active_revision INTEGER NOT NULL DEFAULT 1
            CHECK (is_active_revision IN (0, 1)),
        analysis_readiness_status TEXT NOT NULL DEFAULT 'UNASSESSED'
            CHECK (
                analysis_readiness_status IN ('UNASSESSED', 'READY', 'BLOCKED')
            ),
        UNIQUE (source_document_id, reporting_date)
    )
    """,
    _HOLDING_RECORDS_TABLE,
    """
    CREATE TABLE IF NOT EXISTS source_workbook_rows (
        source_workbook_row_id INTEGER PRIMARY KEY,
        source_document_id INTEGER NOT NULL
            REFERENCES source_documents (source_document_id),
        worksheet_name TEXT NOT NULL,
        source_row INTEGER NOT NULL CHECK (source_row > 0),
        row_type TEXT NOT NULL,
        source_section TEXT,
        raw_source_values_json TEXT NOT NULL,
        UNIQUE (source_document_id, worksheet_name, source_row)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS derivative_records (
        derivative_record_id INTEGER PRIMARY KEY,
        snapshot_id INTEGER NOT NULL REFERENCES holdings_snapshots (snapshot_id),
        source_row INTEGER NOT NULL CHECK (source_row > 0),
        instrument_code TEXT,
        instrument_name TEXT NOT NULL,
        derivative_type TEXT NOT NULL,
        direction TEXT,
        quantity_value REAL,
        market_value REAL,
        market_value_unit TEXT,
        exposure_to_aum REAL,
        raw_exposure_value TEXT,
        notes TEXT,
        raw_source_values_json TEXT NOT NULL,
        UNIQUE (snapshot_id, source_row)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS reported_portfolio_totals (
        reported_total_id INTEGER PRIMARY KEY,
        snapshot_id INTEGER NOT NULL REFERENCES holdings_snapshots (snapshot_id),
        source_row INTEGER NOT NULL CHECK (source_row > 0),
        source_section TEXT NOT NULL,
        total_kind TEXT NOT NULL,
        reported_amount REAL,
        amount_unit TEXT,
        reported_weight REAL,
        weight_basis TEXT,
        raw_weight_value TEXT,
        raw_source_values_json TEXT NOT NULL,
        UNIQUE (snapshot_id, source_row)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS import_validation_results (
        validation_result_id INTEGER PRIMARY KEY,
        source_document_id INTEGER NOT NULL
            REFERENCES source_documents (source_document_id),
        snapshot_id INTEGER REFERENCES holdings_snapshots (snapshot_id),
        check_name TEXT NOT NULL,
        result TEXT NOT NULL CHECK (result IN ('PASS', 'WARNING', 'FAIL')),
        observed_value TEXT,
        expected_value TEXT,
        message TEXT NOT NULL,
        validated_at_utc TEXT NOT NULL,
        blocks_analysis INTEGER NOT NULL DEFAULT 0
            CHECK (blocks_analysis IN (0, 1))
    )
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS ux_holdings_active_revision
    ON holdings_snapshots (scheme_name, scheme_variant, reporting_date)
    WHERE is_active_revision = 1
    """,
    """
    CREATE VIEW IF NOT EXISTS analysis_ready_holdings_snapshots AS
    SELECT
        snapshot_id,
        source_document_id,
        scheme_name,
        scheme_variant,
        reporting_date,
        weight_basis,
        reconciled_weight,
        revision_number
    FROM holdings_snapshots AS snapshot
    WHERE disclosure_scope = 'COMPLETE_DISCLOSURE'
      AND reconciliation_status = 'PASS'
      AND analysis_readiness_status = 'READY'
      AND is_active_revision = 1
      AND NOT EXISTS (
          SELECT 1
          FROM import_validation_results AS validation
          WHERE validation.snapshot_id = snapshot.snapshot_id
            AND validation.blocks_analysis = 1
            AND validation.result != 'PASS'
      )
    """,
)


class DatabaseMigrationRequiredError(RuntimeError):
    """Raised when an existing database needs an explicitly approved migration."""


def create_connection(database_path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(database_path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def _read_schema_version(connection: sqlite3.Connection) -> str | None:
    metadata_exists = connection.execute(
        """
        SELECT 1 FROM sqlite_master
        WHERE type = 'table' AND name = 'app_metadata'
        """
    ).fetchone()
    if metadata_exists is None:
        return None

    version = connection.execute(
        """
        SELECT metadata_value
        FROM app_metadata
        WHERE metadata_key = 'schema_version'
        """
    ).fetchone()
    return None if version is None else str(version[0])


def initialize_database(database_path: Path) -> Path:
    """Initialize a new database without silently migrating an existing v2 database."""
    database_path = Path(database_path)
    database_path.parent.mkdir(parents=True, exist_ok=True)

    connection = create_connection(database_path)
    try:
        version = _read_schema_version(connection)
        if version == PREVIOUS_SCHEMA_VERSION:
            return database_path
        if version not in (None, "1", SCHEMA_VERSION):
            raise DatabaseMigrationRequiredError(
                f"Database schema version {version!r} is unsupported; "
                "use an explicitly approved migration."
            )

        with connection:
            for statement in _SCHEMA_STATEMENTS:
                connection.execute(statement)
            connection.execute(
                """
                INSERT INTO app_metadata (metadata_key, metadata_value)
                VALUES ('schema_version', ?)
                ON CONFLICT(metadata_key) DO UPDATE
                SET metadata_value = excluded.metadata_value
                """,
                (SCHEMA_VERSION,),
            )
    finally:
        connection.close()

    return database_path


def migrate_database_v2_to_v3(
    database_path: Path,
    backup_path: Path,
) -> Path:
    """Back up and explicitly migrate a schema-v2 database to schema v3."""
    database_path = Path(database_path)
    backup_path = Path(backup_path)
    if not database_path.is_file():
        raise FileNotFoundError(f"Database not found: {database_path}")
    if database_path.resolve() == backup_path.resolve():
        raise ValueError("The backup path must differ from the database path.")
    if backup_path.exists():
        raise FileExistsError(f"Refusing to overwrite database backup: {backup_path}")

    source = create_connection(database_path)
    try:
        if _read_schema_version(source) != PREVIOUS_SCHEMA_VERSION:
            raise DatabaseMigrationRequiredError(
                f"Expected schema version {PREVIOUS_SCHEMA_VERSION}."
            )

        backup_path.parent.mkdir(parents=True, exist_ok=True)
        backup = sqlite3.connect(backup_path)
        try:
            source.backup(backup)
        finally:
            backup.close()

        source.execute("BEGIN IMMEDIATE")
        try:
            source.execute("DROP VIEW IF EXISTS analysis_ready_holdings_snapshots")
            source.execute(
                "ALTER TABLE source_documents ADD COLUMN parser_version TEXT"
            )
            source.execute(
                """
                ALTER TABLE holdings_snapshots
                ADD COLUMN revision_number INTEGER NOT NULL DEFAULT 1
                    CHECK (revision_number > 0)
                """
            )
            source.execute(
                """
                ALTER TABLE holdings_snapshots
                ADD COLUMN is_active_revision INTEGER NOT NULL DEFAULT 1
                    CHECK (is_active_revision IN (0, 1))
                """
            )
            source.execute(
                """
                ALTER TABLE holdings_snapshots
                ADD COLUMN analysis_readiness_status TEXT NOT NULL
                    DEFAULT 'UNASSESSED'
                    CHECK (
                        analysis_readiness_status IN (
                            'UNASSESSED', 'READY', 'BLOCKED'
                        )
                    )
                """
            )
            source.execute(
                """
                ALTER TABLE import_validation_results
                ADD COLUMN blocks_analysis INTEGER NOT NULL DEFAULT 0
                    CHECK (blocks_analysis IN (0, 1))
                """
            )

            source.execute(
                _HOLDING_RECORDS_TABLE.replace(
                    "CREATE TABLE IF NOT EXISTS holding_records",
                    "CREATE TABLE holding_records_v3",
                    1,
                )
            )
            source.execute(
                """
                INSERT INTO holding_records_v3 (
                    holding_record_id, snapshot_id, source_row,
                    original_security_name, normalized_security_name, isin,
                    asset_type, industry_or_rating, position_kind,
                    weight_to_net_assets, raw_weight_value, weight_parse_status,
                    instrument_code, quantity_value, quantity_unit, market_value,
                    market_value_unit, yield_to_maturity, yield_to_call,
                    source_section, instrument_category,
                    raw_source_values_json
                )
                SELECT
                    holding_record_id, snapshot_id, source_row,
                    original_security_name, normalized_security_name, isin,
                    asset_type, industry_or_rating, position_kind,
                    weight_to_net_assets, CAST(weight_to_net_assets AS TEXT),
                    'PARSED', NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL,
                    NULL, '{}'
                FROM holding_records
                """
            )
            source.execute("DROP TABLE holding_records")
            source.execute(
                "ALTER TABLE holding_records_v3 RENAME TO holding_records"
            )

            for statement in _SCHEMA_STATEMENTS:
                source.execute(statement)
            source.execute(
                """
                UPDATE app_metadata
                SET metadata_value = ?
                WHERE metadata_key = 'schema_version'
                """,
                (SCHEMA_VERSION,),
            )
            if source.execute("PRAGMA foreign_key_check").fetchall():
                raise sqlite3.IntegrityError(
                    "Foreign-key validation failed during schema migration."
                )
            source.commit()
        except Exception:
            source.rollback()
            raise
    finally:
        source.close()

    return backup_path
