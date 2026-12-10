import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Literal

from fundlens.database.connection import SCHEMA_VERSION


DataQualityStatus = Literal["NO DATA", "BLOCKED", "NEEDS REVIEW", "GOOD"]


class DashboardDatabaseError(RuntimeError):
    """Raised when the dashboard cannot safely read its configured database."""


class DashboardDatabaseNotFoundError(DashboardDatabaseError):
    """Raised when the configured dashboard database does not exist."""


class DashboardSchemaError(DashboardDatabaseError):
    """Raised when the dashboard database does not have the expected schema."""


@dataclass(frozen=True)
class DashboardOverview:
    imported_schemes: int
    snapshots: int
    holding_records: int
    analysis_ready_snapshots: int
    latest_reporting_date: str | None
    data_quality_status: DataQualityStatus
    validation_passes: int
    validation_warnings: int
    validation_failures: int
    partial_snapshots: int
    unassessed_snapshots: int
    blocked_snapshots: int


@dataclass(frozen=True)
class SnapshotSummary:
    snapshot_id: int
    scheme_name: str
    scheme_variant: str
    reporting_date: str
    disclosure_scope: str
    weight_basis: str
    reconciled_weight: float
    reconciliation_status: str
    readiness_status: str
    revision_number: int
    is_active_revision: bool
    holding_record_count: int
    source_name: str | None
    source_url: str | None
    original_filename: str | None
    retrieved_at_utc: str | None
    parser_version: str | None


@dataclass(frozen=True)
class HoldingRecord:
    source_row: int
    security_name: str
    asset_type: str
    position_kind: str
    weight_to_net_assets: float | None
    raw_weight_value: str | None
    weight_parse_status: str
    isin: str | None
    industry_or_rating: str | None


@dataclass(frozen=True)
class AnalysisReadySnapshot:
    summary: SnapshotSummary
    holdings: tuple[HoldingRecord, ...]
    derivative_record_count: int


@dataclass(frozen=True)
class ValidationRecord:
    validation_result_id: int
    scheme_name: str | None
    reporting_date: str | None
    check_name: str
    result: str
    observed_value: str | None
    expected_value: str | None
    message: str
    blocks_analysis: bool


@dataclass(frozen=True)
class DashboardData:
    overview: DashboardOverview
    snapshots: tuple[SnapshotSummary, ...]
    validation_results: tuple[ValidationRecord, ...]


class DashboardReadService:
    """Read-only queries used by the Streamlit data-management dashboard."""

    def __init__(self, database_path: Path):
        self.database_path = Path(database_path)

    @contextmanager
    def _read_connection(self) -> Iterator[sqlite3.Connection]:
        if not self.database_path.is_file():
            raise DashboardDatabaseNotFoundError(
                f"Dashboard database was not found: {self.database_path}"
            )

        connection: sqlite3.Connection | None = None
        try:
            database_uri = self.database_path.resolve().as_uri() + "?mode=ro"
            connection = sqlite3.connect(database_uri, uri=True, timeout=5.0)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only = ON")

            metadata_table = connection.execute(
                """
                SELECT 1 FROM sqlite_master
                WHERE type = 'table' AND name = 'app_metadata'
                """
            ).fetchone()
            if metadata_table is None:
                raise DashboardSchemaError(
                    "Dashboard database is missing schema metadata."
                )

            schema_version_row = connection.execute(
                """
                SELECT metadata_value
                FROM app_metadata
                WHERE metadata_key = 'schema_version'
                """
            ).fetchone()
            schema_version = (
                None if schema_version_row is None else schema_version_row[0]
            )
            if schema_version != SCHEMA_VERSION:
                raise DashboardSchemaError(
                    f"Dashboard requires schema v{SCHEMA_VERSION}; "
                    f"database has {schema_version!r}. No migration was attempted."
                )

            connection.execute("BEGIN")
            yield connection
        except sqlite3.Error as exc:
            raise DashboardDatabaseError(
                f"Could not read dashboard database at {self.database_path}: {exc}"
            ) from exc
        finally:
            if connection is not None:
                connection.close()

    def load_dashboard(self) -> DashboardData:
        with self._read_connection() as connection:
            overview = self._load_overview(connection)
            snapshots = self._load_snapshots(connection)
            validation_results = self._load_validation_results(connection)
        return DashboardData(overview, snapshots, validation_results)

    def load_analysis_ready_snapshots(self) -> tuple[AnalysisReadySnapshot, ...]:
        """Load only imported snapshots approved by the database readiness view."""
        with self._read_connection() as connection:
            ready_rows = connection.execute(
                """
                SELECT
                    ready.snapshot_id,
                    (
                        SELECT COUNT(*)
                        FROM derivative_records AS derivative
                        WHERE derivative.snapshot_id = ready.snapshot_id
                    ) AS derivative_record_count
                FROM analysis_ready_holdings_snapshots AS ready
                JOIN source_documents AS document
                  ON document.source_document_id = ready.source_document_id
                WHERE document.import_status = 'IMPORTED'
                  AND NOT EXISTS (
                      SELECT 1
                      FROM import_validation_results AS validation
                      WHERE validation.snapshot_id = ready.snapshot_id
                        AND validation.result = 'FAIL'
                  )
                  AND ready.reporting_date = (
                      SELECT MAX(latest.reporting_date)
                      FROM holdings_snapshots AS latest
                      JOIN source_documents AS latest_document
                        ON latest_document.source_document_id =
                           latest.source_document_id
                      WHERE latest.scheme_name = ready.scheme_name
                        AND latest.scheme_variant = ready.scheme_variant
                        AND latest_document.import_status = 'IMPORTED'
                  )
                ORDER BY ready.reporting_date DESC,
                         ready.scheme_name,
                         ready.scheme_variant
                """
            ).fetchall()
            summaries = {
                snapshot.snapshot_id: snapshot
                for snapshot in self._load_snapshots(connection)
            }

            ready_snapshots: list[AnalysisReadySnapshot] = []
            for row in ready_rows:
                snapshot_id = row["snapshot_id"]
                summary = summaries.get(snapshot_id)
                if summary is None:
                    raise DashboardDatabaseError(
                        f"Analysis-ready snapshot {snapshot_id} is missing "
                        "from the imported dashboard snapshot list."
                    )
                ready_snapshots.append(
                    AnalysisReadySnapshot(
                        summary=summary,
                        holdings=self._load_snapshot_holdings(
                            connection,
                            snapshot_id,
                        ),
                        derivative_record_count=row["derivative_record_count"],
                    )
                )

        return tuple(ready_snapshots)

    def get_snapshot_holdings(self, snapshot_id: int) -> tuple[HoldingRecord, ...]:
        if not isinstance(snapshot_id, int) or snapshot_id <= 0:
            raise ValueError("snapshot_id must be a positive integer.")

        with self._read_connection() as connection:
            return self._load_snapshot_holdings(connection, snapshot_id)

    @staticmethod
    def _load_snapshot_holdings(
        connection: sqlite3.Connection,
        snapshot_id: int,
    ) -> tuple[HoldingRecord, ...]:
        rows = connection.execute(
            """
            SELECT
                source_row,
                original_security_name,
                asset_type,
                position_kind,
                weight_to_net_assets,
                raw_weight_value,
                weight_parse_status,
                isin,
                industry_or_rating
            FROM holding_records
            WHERE snapshot_id = ?
            ORDER BY source_row, holding_record_id
            """,
            (snapshot_id,),
        ).fetchall()
        return tuple(
            HoldingRecord(
                source_row=row["source_row"],
                security_name=row["original_security_name"],
                asset_type=row["asset_type"],
                position_kind=row["position_kind"],
                weight_to_net_assets=row["weight_to_net_assets"],
                raw_weight_value=row["raw_weight_value"],
                weight_parse_status=row["weight_parse_status"],
                isin=row["isin"],
                industry_or_rating=row["industry_or_rating"],
            )
            for row in rows
        )

    @staticmethod
    def _load_overview(connection: sqlite3.Connection) -> DashboardOverview:
        row = connection.execute(
            """
            SELECT
                (
                    SELECT COUNT(*)
                    FROM (
                        SELECT snapshot.scheme_name, snapshot.scheme_variant
                        FROM holdings_snapshots AS snapshot
                        JOIN source_documents AS document
                          ON document.source_document_id =
                             snapshot.source_document_id
                        WHERE document.import_status = 'IMPORTED'
                        GROUP BY snapshot.scheme_name, snapshot.scheme_variant
                    )
                ) AS imported_schemes,
                (
                    SELECT COUNT(*)
                    FROM holdings_snapshots AS snapshot
                    JOIN source_documents AS document
                      ON document.source_document_id = snapshot.source_document_id
                    WHERE document.import_status = 'IMPORTED'
                ) AS snapshots,
                (
                    SELECT COUNT(*)
                    FROM holding_records AS holding
                    JOIN holdings_snapshots AS snapshot
                      ON snapshot.snapshot_id = holding.snapshot_id
                    JOIN source_documents AS document
                      ON document.source_document_id = snapshot.source_document_id
                    WHERE document.import_status = 'IMPORTED'
                ) AS holding_records,
                (
                    SELECT COUNT(*)
                    FROM analysis_ready_holdings_snapshots
                ) AS analysis_ready_snapshots,
                (
                    SELECT MAX(snapshot.reporting_date)
                    FROM holdings_snapshots AS snapshot
                    JOIN source_documents AS document
                      ON document.source_document_id = snapshot.source_document_id
                    WHERE document.import_status = 'IMPORTED'
                ) AS latest_reporting_date,
                (
                    SELECT COUNT(*)
                    FROM import_validation_results
                    WHERE result = 'PASS'
                ) AS validation_passes,
                (
                    SELECT COUNT(*)
                    FROM import_validation_results
                    WHERE result = 'WARNING'
                ) AS validation_warnings,
                (
                    SELECT COUNT(*)
                    FROM import_validation_results
                    WHERE result = 'FAIL'
                ) AS validation_failures,
                (
                    SELECT COUNT(*)
                    FROM holdings_snapshots AS snapshot
                    JOIN source_documents AS document
                      ON document.source_document_id = snapshot.source_document_id
                    WHERE document.import_status = 'IMPORTED'
                      AND snapshot.disclosure_scope = 'PARTIAL_DISCLOSURE'
                ) AS partial_snapshots,
                (
                    SELECT COUNT(*)
                    FROM holdings_snapshots AS snapshot
                    JOIN source_documents AS document
                      ON document.source_document_id = snapshot.source_document_id
                    WHERE document.import_status = 'IMPORTED'
                      AND snapshot.analysis_readiness_status = 'UNASSESSED'
                ) AS unassessed_snapshots,
                (
                    SELECT COUNT(*)
                    FROM holdings_snapshots AS snapshot
                    JOIN source_documents AS document
                      ON document.source_document_id = snapshot.source_document_id
                    WHERE document.import_status = 'IMPORTED'
                      AND (
                          snapshot.analysis_readiness_status = 'BLOCKED'
                          OR snapshot.reconciliation_status = 'FAIL'
                    )
                ) AS blocked_snapshots
            """
        ).fetchone()

        snapshots = row["snapshots"]
        if (
            row["validation_failures"] > 0
            or row["blocked_snapshots"] > 0
        ):
            quality_status = "BLOCKED"
        elif snapshots == 0:
            quality_status = "NO DATA"
        elif (
            row["validation_warnings"] > 0
            or row["partial_snapshots"] > 0
            or row["unassessed_snapshots"] > 0
            or row["analysis_ready_snapshots"] < snapshots
        ):
            quality_status = "NEEDS REVIEW"
        else:
            quality_status = "GOOD"

        return DashboardOverview(
            imported_schemes=row["imported_schemes"],
            snapshots=snapshots,
            holding_records=row["holding_records"],
            analysis_ready_snapshots=row["analysis_ready_snapshots"],
            latest_reporting_date=row["latest_reporting_date"],
            data_quality_status=quality_status,
            validation_passes=row["validation_passes"],
            validation_warnings=row["validation_warnings"],
            validation_failures=row["validation_failures"],
            partial_snapshots=row["partial_snapshots"],
            unassessed_snapshots=row["unassessed_snapshots"],
            blocked_snapshots=row["blocked_snapshots"],
        )

    @staticmethod
    def _load_snapshots(
        connection: sqlite3.Connection,
    ) -> tuple[SnapshotSummary, ...]:
        rows = connection.execute(
            """
            SELECT
                snapshot.snapshot_id,
                snapshot.scheme_name,
                snapshot.scheme_variant,
                snapshot.reporting_date,
                snapshot.disclosure_scope,
                snapshot.weight_basis,
                snapshot.reconciled_weight,
                snapshot.reconciliation_status,
                snapshot.analysis_readiness_status AS readiness_status,
                snapshot.revision_number,
                snapshot.is_active_revision,
                COUNT(holding.holding_record_id) AS holding_record_count,
                document.source_name,
                document.source_url,
                document.original_filename,
                document.retrieved_at_utc,
                document.parser_version
            FROM holdings_snapshots AS snapshot
            JOIN source_documents AS document
              ON document.source_document_id = snapshot.source_document_id
            LEFT JOIN holding_records AS holding
              ON holding.snapshot_id = snapshot.snapshot_id
            WHERE document.import_status = 'IMPORTED'
            GROUP BY snapshot.snapshot_id
            ORDER BY snapshot.reporting_date DESC, snapshot.scheme_name
            """
        ).fetchall()

        return tuple(
            SnapshotSummary(
                snapshot_id=row["snapshot_id"],
                scheme_name=row["scheme_name"],
                scheme_variant=row["scheme_variant"],
                reporting_date=row["reporting_date"],
                disclosure_scope=row["disclosure_scope"],
                weight_basis=row["weight_basis"],
                reconciled_weight=row["reconciled_weight"],
                reconciliation_status=row["reconciliation_status"],
                readiness_status=row["readiness_status"],
                revision_number=row["revision_number"],
                is_active_revision=bool(row["is_active_revision"]),
                holding_record_count=row["holding_record_count"],
                source_name=row["source_name"],
                source_url=row["source_url"],
                original_filename=row["original_filename"],
                retrieved_at_utc=row["retrieved_at_utc"],
                parser_version=row["parser_version"],
            )
            for row in rows
        )

    @staticmethod
    def _load_validation_results(
        connection: sqlite3.Connection,
    ) -> tuple[ValidationRecord, ...]:
        rows = connection.execute(
            """
            SELECT
                validation.validation_result_id,
                snapshot.scheme_name,
                snapshot.reporting_date,
                validation.check_name,
                validation.result,
                validation.observed_value,
                validation.expected_value,
                validation.message,
                validation.blocks_analysis
            FROM import_validation_results AS validation
            LEFT JOIN holdings_snapshots AS snapshot
              ON snapshot.snapshot_id = validation.snapshot_id
            ORDER BY validation.validated_at_utc DESC,
                     validation.validation_result_id
            """
        ).fetchall()

        return tuple(
            ValidationRecord(
                validation_result_id=row["validation_result_id"],
                scheme_name=row["scheme_name"],
                reporting_date=row["reporting_date"],
                check_name=row["check_name"],
                result=row["result"],
                observed_value=row["observed_value"],
                expected_value=row["expected_value"],
                message=row["message"],
                blocks_analysis=bool(row["blocks_analysis"]),
            )
            for row in rows
        )
