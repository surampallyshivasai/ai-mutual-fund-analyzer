import argparse
import hashlib
import math
import re
import sqlite3
import sys
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Literal
from zipfile import BadZipFile
from xml.etree.ElementTree import ParseError

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from fundlens.config import PROJECT_ROOT, get_settings
from fundlens.database.connection import create_connection, initialize_database


SOURCE_NAME = "Nippon India AMC - Additional Information pertaining to Portfolio"
SOURCE_URL = (
    "https://mf.nipponindiaim.com/FundsAndPerformance/"
    "AdditionalInformationpertainingtoPortfolio/"
    "Additional-Information-pertaining-to-Portfolio-of-the-"
    "NipponIndia-Flexi-Cap-Fund-as-on-30th-Sep-2026.xlsx"
)
SCHEME_NAME = "Nippon India Flexi Cap Fund"
DETAIL_SHEET_NAME = "Detail Investment in Securities"
EXPECTED_HEADERS = (
    "Security Name",
    "Asset Type",
    "Industry/Rating",
    "% to Net Assets",
)
RECONCILIATION_TOLERANCE = Decimal("0.00005")


class WorkbookImportError(ValueError):
    """Raised when a workbook cannot be safely imported."""


class InvalidWorkbookError(WorkbookImportError):
    """Raised when the source file is not a readable XLSX workbook."""


class DuplicateImportError(WorkbookImportError):
    """Raised when a document with the same checksum was already imported."""


PositionKind = Literal["SECURITY", "AGGREGATE", "BALANCE"]


@dataclass(frozen=True)
class HoldingPosition:
    source_row: int
    security_name: str
    asset_type: str
    industry_or_rating: str | None
    weight_to_net_assets: Decimal
    position_kind: PositionKind


@dataclass(frozen=True)
class ValidationResult:
    check_name: str
    result: Literal["PASS", "WARNING", "FAIL"]
    observed_value: str | None
    expected_value: str | None
    message: str


@dataclass(frozen=True)
class ParsedWorkbook:
    reporting_date: date
    positions: tuple[HoldingPosition, ...]
    grand_total_weight: Decimal
    validations: tuple[ValidationResult, ...]


@dataclass(frozen=True)
class ImportSummary:
    source_document_id: int
    snapshot_id: int
    reporting_date: date
    position_count: int
    named_security_count: int
    aggregate_count: int
    balance_count: int
    reconciled_weight: Decimal
    disclosure_scope: str


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source_file:
        for chunk in iter(lambda: source_file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _parse_reporting_date(title: object) -> date:
    if not isinstance(title, str):
        raise WorkbookImportError("The detail sheet is missing its reporting-date title.")

    match = re.search(
        r"\bas on\s+(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]+)\s+(\d{4})",
        title,
        flags=re.IGNORECASE,
    )
    if match is None:
        raise WorkbookImportError(
            "Could not identify a reporting date in the detail-sheet title."
        )

    try:
        return datetime.strptime(
            f"{match.group(1)} {match.group(2)} {match.group(3)}",
            "%d %B %Y",
        ).date()
    except ValueError as exc:
        raise WorkbookImportError(
            "The reporting date in the detail-sheet title is invalid."
        ) from exc


def _parse_workbook(path: Path) -> ParsedWorkbook:
    try:
        workbook = load_workbook(path, read_only=True, data_only=True)
    except (
        BadZipFile,
        EOFError,
        InvalidFileException,
        OSError,
        ParseError,
    ) as exc:
        raise InvalidWorkbookError(
            "The source file is not a readable XLSX workbook."
        ) from exc

    try:
        if DETAIL_SHEET_NAME not in workbook.sheetnames:
            raise WorkbookImportError(
                f"Required worksheet {DETAIL_SHEET_NAME!r} was not found."
            )

        worksheet = workbook[DETAIL_SHEET_NAME]
        headers = tuple(
            worksheet.cell(row=4, column=column).value
            for column in range(2, 6)
        )
        if headers != EXPECTED_HEADERS:
            raise WorkbookImportError(
                "The detail-sheet headers do not match the expected disclosure layout."
            )

        reporting_date = _parse_reporting_date(worksheet["B2"].value)
        positions: list[HoldingPosition] = []
        grand_total_weight: Decimal | None = None
        grand_total_row: int | None = None

        for row_number in range(5, worksheet.max_row + 1):
            name, asset_type, industry_or_rating, raw_weight = (
                worksheet.cell(row=row_number, column=column)
                for column in range(2, 6)
            )
            values = (
                name.value,
                asset_type.value,
                industry_or_rating.value,
                raw_weight.value,
            )
            if not any(value is not None for value in values):
                continue

            if not isinstance(name.value, str) or not name.value.strip():
                raise WorkbookImportError(
                    f"Row {row_number} has data but no security or position name."
                )
            position_name = name.value.strip()

            if position_name.casefold() == "grand total":
                if grand_total_weight is not None:
                    raise WorkbookImportError(
                        "The detail sheet contains more than one Grand Total row."
                    )
                if isinstance(raw_weight.value, bool) or not isinstance(
                    raw_weight.value, (int, float)
                ):
                    raise WorkbookImportError(
                        f"Grand Total at row {row_number} has a non-numeric weight."
                    )
                if "%" not in raw_weight.number_format:
                    raise WorkbookImportError(
                        f"Grand Total at row {row_number} is not percentage-formatted."
                    )
                grand_total_weight = Decimal(str(raw_weight.value))
                grand_total_row = row_number
                continue

            if grand_total_row is not None:
                raise WorkbookImportError(
                    "The detail sheet contains position data after its Grand Total row."
                )
            if not isinstance(asset_type.value, str) or not asset_type.value.strip():
                raise WorkbookImportError(
                    f"Row {row_number} has no asset type."
                )
            if isinstance(raw_weight.value, bool) or not isinstance(
                raw_weight.value, (int, float)
            ):
                raise WorkbookImportError(
                    f"Row {row_number} has a non-numeric weight."
                )
            if "%" not in raw_weight.number_format:
                raise WorkbookImportError(
                    f"Row {row_number} is not formatted as a percentage."
                )

            numeric_weight = float(raw_weight.value)
            if not math.isfinite(numeric_weight) or numeric_weight < 0:
                raise WorkbookImportError(
                    f"Row {row_number} has an invalid weight."
                )

            clean_asset_type = asset_type.value.strip()
            clean_industry = (
                industry_or_rating.value.strip()
                if isinstance(industry_or_rating.value, str)
                and industry_or_rating.value.strip()
                else None
            )

            if position_name.casefold().startswith("other domestic equity"):
                if clean_asset_type.casefold() != "equity":
                    raise WorkbookImportError(
                        f"Aggregated equity row {row_number} has an unexpected asset type."
                    )
                position_kind: PositionKind = "AGGREGATE"
            elif (
                position_name.casefold() == "net current assets"
                and clean_asset_type.casefold() == "net current assets"
            ):
                position_kind = "BALANCE"
            else:
                position_kind = "SECURITY"

            positions.append(
                HoldingPosition(
                    source_row=row_number,
                    security_name=position_name,
                    asset_type=clean_asset_type,
                    industry_or_rating=clean_industry,
                    weight_to_net_assets=Decimal(str(raw_weight.value)),
                    position_kind=position_kind,
                )
            )

        if grand_total_weight is None:
            raise WorkbookImportError("The detail sheet has no Grand Total row.")
        if not positions:
            raise WorkbookImportError("The detail sheet contains no holding records.")

        positions_total = sum(
            (position.weight_to_net_assets for position in positions),
            start=Decimal("0"),
        )
        if abs(positions_total - grand_total_weight) > RECONCILIATION_TOLERANCE:
            raise WorkbookImportError(
                "Holding weights do not reconcile to the disclosed Grand Total."
            )
        if abs(grand_total_weight - Decimal("1")) > RECONCILIATION_TOLERANCE:
            raise WorkbookImportError(
                "The disclosed Grand Total does not reconcile to 100% of net assets."
            )

        named_security_count = sum(
            position.position_kind == "SECURITY" for position in positions
        )
        aggregate_count = sum(
            position.position_kind == "AGGREGATE" for position in positions
        )
        balance_count = sum(
            position.position_kind == "BALANCE" for position in positions
        )
        validations = (
            ValidationResult(
                "WEIGHT_RECONCILIATION",
                "PASS",
                str(positions_total),
                str(grand_total_weight),
                "Position weights, excluding the Grand Total row, reconcile to the disclosed total.",
            ),
            ValidationResult(
                "GRAND_TOTAL_EXCLUDED",
                "PASS",
                f"source row {grand_total_row}",
                "not stored as a holding record",
                "The Grand Total row is retained as a validation reference, not a holding.",
            ),
            ValidationResult(
                "AGGREGATED_EQUITY_PRESERVED",
                "PASS",
                str(aggregate_count),
                "aggregate position kept distinct from individual securities",
                "Other Domestic Equity is stored as an aggregate, not as an issuer.",
            ),
            ValidationResult(
                "NON_EQUITY_BALANCES_PRESERVED",
                "PASS",
                str(balance_count),
                "non-equity balance retained",
                "Net Current Assets is retained as a balance position.",
            ),
            ValidationResult(
                "SECURITY_IDENTIFIERS",
                "WARNING",
                "ISIN not provided in the source workbook",
                "missing identifier stored as NULL",
                "No ISIN or ticker was present; no identifier was inferred.",
            ),
            ValidationResult(
                "DISCLOSURE_SCOPE",
                "WARNING",
                "PARTIAL_DISCLOSURE",
                "complete security-level holdings required for full look-through",
                "The source aggregates holdings below 1% into Other Domestic Equity.",
            ),
        )
        return ParsedWorkbook(
            reporting_date=reporting_date,
            positions=tuple(positions),
            grand_total_weight=grand_total_weight,
            validations=validations,
        )
    finally:
        workbook.close()


def _insert_source_document(
    connection: sqlite3.Connection,
    *,
    path: Path,
    checksum: str,
    file_size: int,
    status: Literal["IMPORTED", "FAILED"],
    error_message: str | None,
) -> int:
    cursor = connection.execute(
        """
        INSERT INTO source_documents (
            source_name, source_url, source_path, original_filename, sha256,
            file_size_bytes, retrieved_at_utc, import_status, error_message
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            SOURCE_NAME,
            SOURCE_URL,
            str(path.resolve()),
            path.name,
            checksum,
            file_size,
            datetime.now(timezone.utc).isoformat(timespec="seconds"),
            status,
            error_message,
        ),
    )
    return int(cursor.lastrowid)


def _raise_if_duplicate(connection: sqlite3.Connection, checksum: str) -> None:
    existing = connection.execute(
        "SELECT source_document_id FROM source_documents WHERE sha256 = ?",
        (checksum,),
    ).fetchone()
    if existing is not None:
        raise DuplicateImportError(
            "This exact source document has already been recorded; duplicate import refused."
        )


def _record_failed_import(
    database_path: Path,
    path: Path,
    checksum: str,
    file_size: int,
    error: WorkbookImportError,
) -> None:
    connection = create_connection(database_path)
    try:
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            _raise_if_duplicate(connection, checksum)
            source_document_id = _insert_source_document(
                connection,
                path=path,
                checksum=checksum,
                file_size=file_size,
                status="FAILED",
                error_message=str(error),
            )
            connection.execute(
                """
                INSERT INTO import_validation_results (
                    source_document_id, snapshot_id, check_name, result,
                    observed_value, expected_value, message, validated_at_utc
                )
                VALUES (?, NULL, ?, 'FAIL', NULL, NULL, ?, ?)
                """,
                (
                    source_document_id,
                    "WORKBOOK_IMPORT",
                    str(error),
                    datetime.now(timezone.utc).isoformat(timespec="seconds"),
                ),
            )
    finally:
        connection.close()


def import_nippon_flexicap_workbook(
    workbook_path: Path,
    database_path: Path,
) -> ImportSummary:
    path = Path(workbook_path)
    database_path = Path(database_path)
    if not path.is_file():
        raise FileNotFoundError(f"Workbook not found: {path}")

    initialize_database(database_path)
    checksum = _sha256_file(path)
    file_size = path.stat().st_size

    connection = create_connection(database_path)
    try:
        _raise_if_duplicate(connection, checksum)
    finally:
        connection.close()

    try:
        parsed = _parse_workbook(path)
    except WorkbookImportError as exc:
        _record_failed_import(database_path, path, checksum, file_size, exc)
        raise

    connection = create_connection(database_path)
    try:
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            _raise_if_duplicate(connection, checksum)
            source_document_id = _insert_source_document(
                connection,
                path=path,
                checksum=checksum,
                file_size=file_size,
                status="IMPORTED",
                error_message=None,
            )
            cursor = connection.execute(
                """
                INSERT INTO holdings_snapshots (
                    source_document_id, scheme_name, scheme_variant,
                    reporting_date, disclosure_scope, weight_basis,
                    reconciled_weight, reconciliation_status
                )
                VALUES (?, ?, ?, ?, 'PARTIAL_DISCLOSURE',
                        'PERCENT_TO_NET_ASSETS', ?, 'PASS')
                """,
                (
                    source_document_id,
                    SCHEME_NAME,
                    "NOT_SPECIFIED_IN_SOURCE",
                    parsed.reporting_date.isoformat(),
                    float(parsed.grand_total_weight),
                ),
            )
            snapshot_id = int(cursor.lastrowid)

            for position in parsed.positions:
                connection.execute(
                    """
                    INSERT INTO holding_records (
                        snapshot_id, source_row, original_security_name,
                        normalized_security_name, isin, asset_type,
                        industry_or_rating, position_kind, weight_to_net_assets
                    )
                    VALUES (?, ?, ?, NULL, NULL, ?, ?, ?, ?)
                    """,
                    (
                        snapshot_id,
                        position.source_row,
                        position.security_name,
                        position.asset_type,
                        position.industry_or_rating,
                        position.position_kind,
                        float(position.weight_to_net_assets),
                    ),
                )

            validated_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
            for validation in parsed.validations:
                connection.execute(
                    """
                    INSERT INTO import_validation_results (
                        source_document_id, snapshot_id, check_name, result,
                        observed_value, expected_value, message, validated_at_utc
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        source_document_id,
                        snapshot_id,
                        validation.check_name,
                        validation.result,
                        validation.observed_value,
                        validation.expected_value,
                        validation.message,
                        validated_at,
                    ),
                )
    finally:
        connection.close()

    return ImportSummary(
        source_document_id=source_document_id,
        snapshot_id=snapshot_id,
        reporting_date=parsed.reporting_date,
        position_count=len(parsed.positions),
        named_security_count=sum(
            position.position_kind == "SECURITY" for position in parsed.positions
        ),
        aggregate_count=sum(
            position.position_kind == "AGGREGATE" for position in parsed.positions
        ),
        balance_count=sum(
            position.position_kind == "BALANCE" for position in parsed.positions
        ),
        reconciled_weight=parsed.grand_total_weight,
        disclosure_scope="PARTIAL_DISCLOSURE",
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Import the inspected Nippon India Flexi Cap portfolio workbook."
    )
    parser.add_argument(
        "--workbook",
        type=Path,
        default=PROJECT_ROOT / "data" / "raw" / "nippon_flexicap_sep2026.xlsx",
        help="Path to the source XLSX workbook.",
    )
    parser.add_argument(
        "--database",
        type=Path,
        default=get_settings().database_path,
        help="Path to the SQLite database.",
    )
    args = parser.parse_args()

    try:
        summary = import_nippon_flexicap_workbook(
            args.workbook,
            args.database,
        )
    except (DuplicateImportError, WorkbookImportError, OSError) as exc:
        print(f"Import failed: {exc}", file=sys.stderr)
        return 1

    print(
        f"Imported snapshot {summary.snapshot_id}: "
        f"{summary.reporting_date.isoformat()}, "
        f"{summary.named_security_count} named securities, "
        f"{summary.aggregate_count} aggregate, "
        f"{summary.balance_count} balance, "
        f"{summary.reconciled_weight:.2%} reconciled, "
        f"{summary.disclosure_scope}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
