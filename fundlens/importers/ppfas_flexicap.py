import argparse
import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Literal
from zipfile import BadZipFile
from xml.etree.ElementTree import ParseError

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter
from openpyxl.utils.exceptions import InvalidFileException

from fundlens.database.connection import (
    DatabaseMigrationRequiredError,
    SCHEMA_VERSION,
    create_connection,
    initialize_database,
)


SOURCE_NAME = "PPFAS - Monthly Portfolio Statement"
SCHEME_NAME = "Parag Parikh Flexi Cap Fund"
SCHEME_VARIANT = "NOT_SPECIFIED_IN_SOURCE"
WORKSHEET_NAME = "PPFCF"
PARSER_VERSION = "1.0.0"
MARKET_VALUE_UNIT = "INR_LAKHS"
WEIGHT_TOLERANCE = Decimal("0.00005")

NAV_HEADERS = (
    "name of the instrument",
    "isin",
    "industry/rating",
    "quantity",
    "market/fair value (rs. in lakhs)",
    "% to net assets",
    "ytm~",
    "ytc^",
)

OTHER_ASSET_SECTIONS = {
    "mutual fund units",
    "reverse repo / treps",
}
NAV_TOTAL_LABELS = {"sub total", "total", "grand total"}


class WorkbookImportError(ValueError):
    """Raised when a workbook cannot be safely imported."""


class InvalidWorkbookError(WorkbookImportError):
    """Raised when the source file is not a readable XLSX workbook."""


class DuplicateImportError(WorkbookImportError):
    """Raised when a document with the same checksum was already imported."""


PositionKind = Literal["SECURITY", "INSTRUMENT", "BALANCE"]
ValidationStatus = Literal["PASS", "WARNING", "FAIL"]


@dataclass(frozen=True)
class ValidationResult:
    check_name: str
    result: ValidationStatus
    observed_value: str | None
    expected_value: str | None
    message: str
    blocks_analysis: bool


@dataclass(frozen=True)
class SourceRow:
    source_row: int
    row_type: str
    source_section: str | None
    raw_source_values_json: str


@dataclass(frozen=True)
class HoldingRecord:
    source_row: int
    instrument_code: str | None
    original_security_name: str
    isin: str | None
    asset_type: str
    industry_or_rating: str | None
    position_kind: PositionKind
    weight_to_net_assets: Decimal | None
    raw_weight_value: str | None
    weight_parse_status: Literal["PARSED", "UNPARSED"]
    quantity_value: Decimal | None
    market_value: Decimal | None
    yield_to_maturity: Decimal | None
    yield_to_call: Decimal | None
    source_section: str
    instrument_category: str | None
    raw_source_values_json: str


@dataclass(frozen=True)
class ReportedTotal:
    source_row: int
    source_section: str
    total_kind: str
    reported_amount: Decimal | None
    reported_weight: Decimal | None
    weight_basis: str
    raw_weight_value: str | None
    raw_source_values_json: str
    included_in_grand_total_check: bool


@dataclass(frozen=True)
class DerivativeRecord:
    source_row: int
    instrument_code: str | None
    instrument_name: str
    derivative_type: str
    direction: str | None
    quantity_value: Decimal | None
    market_value: Decimal | None
    exposure_to_aum: Decimal | None
    raw_exposure_value: str | None
    notes: str | None
    raw_source_values_json: str


@dataclass(frozen=True)
class ParsedWorkbook:
    reporting_date: date
    holdings: tuple[HoldingRecord, ...]
    derivatives: tuple[DerivativeRecord, ...]
    reported_totals: tuple[ReportedTotal, ...]
    source_rows: tuple[SourceRow, ...]
    grand_total_weight: Decimal
    reconciliation_status: Literal["PASS", "FAIL"]
    readiness_status: Literal["READY", "BLOCKED"]
    validations: tuple[ValidationResult, ...]


@dataclass(frozen=True)
class ImportSummary:
    source_document_id: int
    snapshot_id: int
    reporting_date: date
    revision_number: int
    is_active_revision: bool
    holding_record_count: int
    derivative_record_count: int
    unresolved_weight_count: int
    reconciliation_status: str
    analysis_readiness_status: str


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source_file:
        for chunk in iter(lambda: source_file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _cell_value_json(cell, cached_cell, row_number: int, column: int) -> dict[str, object]:
    value = cell.value
    cached_value = cached_cell.value
    return {
        "cell": (
            cell.coordinate
            if hasattr(cell, "coordinate")
            else f"{get_column_letter(column)}{row_number}"
        ),
        "source_type": cell.data_type,
        "source_value": value if isinstance(value, (str, int, float, bool)) else (
            None if value is None else str(value)
        ),
        "cached_type": cached_cell.data_type,
        "cached_value": (
            cached_value
            if isinstance(cached_value, (str, int, float, bool))
            else None if cached_value is None else str(cached_value)
        ),
        "number_format": cell.number_format,
    }


def _serialize_row(source_worksheet, cached_worksheet, row_number: int) -> str:
    values = [
        _cell_value_json(
            source_worksheet.cell(row=row_number, column=column),
            cached_worksheet.cell(row=row_number, column=column),
            row_number,
            column,
        )
        for column in range(1, max(source_worksheet.max_column, 9) + 1)
    ]
    return json.dumps(values, ensure_ascii=True, separators=(",", ":"))


def _normalize_header(value: object) -> str:
    if not isinstance(value, str):
        return ""
    normalized = " ".join(value.casefold().replace("\n", " ").split())
    return re.sub(r"\s*/\s*", "/", normalized)


def _parse_reporting_date(value: object) -> date:
    if not isinstance(value, str):
        raise WorkbookImportError("The PPFAS sheet is missing its reporting date.")
    match = re.search(
        r"\bas on\s+([A-Za-z]+\s+\d{1,2},\s+\d{4})",
        value,
        flags=re.IGNORECASE,
    )
    if match is None:
        raise WorkbookImportError("Could not identify the PPFAS reporting date.")
    try:
        return datetime.strptime(match.group(1), "%B %d, %Y").date()
    except ValueError as exc:
        raise WorkbookImportError("The PPFAS reporting date is invalid.") from exc


def _decimal_value(value: object) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return None
    result = Decimal(str(value))
    if not result.is_finite():
        return None
    return result


def _raw_text(value: object) -> str | None:
    if value is None:
        return None
    return value if isinstance(value, str) else str(value)


def _valid_isin(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    candidate = value.strip()
    if not re.fullmatch(r"[A-Za-z0-9]{12}", candidate):
        return None
    return candidate


def _is_empty_row(values: tuple[object, ...]) -> bool:
    return not any(value is not None and value != "" for value in values)


def _find_label(values: tuple[object, ...]) -> str | None:
    if len(values) > 1 and isinstance(values[1], str) and values[1].strip():
        return values[1].strip()
    for value in values:
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _is_section_heading(values: tuple[object, ...], label: str | None) -> bool:
    if label is None:
        return False
    nonempty = [value for value in values if value is not None and value != ""]
    if len(nonempty) == 1:
        return True
    if label.startswith("(") and not any(
        _decimal_value(value) is not None for value in values
    ):
        return True
    return False


def _last_numeric_values(values: tuple[object, ...]) -> tuple[Decimal | None, Decimal | None]:
    numeric = [
        parsed
        for value in values
        if (parsed := _decimal_value(value)) is not None
    ]
    if not numeric:
        return None, None
    if len(numeric) == 1:
        return numeric[0], None
    return numeric[-2], numeric[-1]


def _nav_total_values(
    values: tuple[object, ...],
) -> tuple[Decimal | None, Decimal | None]:
    amount = _decimal_value(values[5]) if len(values) > 5 else None
    weight = _decimal_value(values[6]) if len(values) > 6 else None
    return amount, weight


def _is_percent_formatted(worksheet, row_number: int, column: int) -> bool:
    return "%" in worksheet.cell(row=row_number, column=column).number_format


def _position_asset_type(
    main_section: str | None,
    subsection: str | None,
    name: str,
) -> str | None:
    if name.casefold() == "net receivables / (payables)":
        return "NET_RECEIVABLES_PAYABLES"
    if main_section == "equity & equity related":
        return "DOMESTIC_EQUITY"
    if main_section == "equity & equity related foreign investments":
        return "FOREIGN_EQUITY"
    if main_section == "money market instruments":
        return "DEBT"
    if main_section == "others" and subsection == "mutual fund units":
        return "MUTUAL_FUND_UNIT"
    if main_section == "others" and subsection == "reverse repo / treps":
        return "REPO_TREPS"
    return None


def _main_section_key(label: str) -> str | None:
    normalized = " ".join(re.sub(r"[^a-z0-9]+", " ", label.casefold()).split())
    if normalized.startswith("equity") and "foreign" in normalized:
        return "equity & equity related foreign investments"
    if normalized.startswith("equity"):
        return "equity & equity related"
    if normalized.startswith("money market"):
        return "money market instruments"
    if normalized == "others" or normalized.startswith("other "):
        return "others"
    return None


def _last_numeric_raw_value(values: tuple[object, ...]) -> str | None:
    numeric = [value for value in values if _decimal_value(value) is not None]
    return _raw_text(numeric[-1]) if numeric else None


def _is_report_total(label: str) -> bool:
    return label.strip().casefold() in NAV_TOTAL_LABELS


def _validate_headers(worksheet) -> None:
    actual = tuple(
        _normalize_header(worksheet.cell(row=4, column=column).value)
        for column in range(2, 10)
    )
    if actual != NAV_HEADERS:
        raise WorkbookImportError(
            "The PPFAS holdings headers do not match the inspected layout."
        )


def _parse_workbook(path: Path) -> ParsedWorkbook:
    try:
        source_workbook = load_workbook(path, read_only=True, data_only=False)
        cached_workbook = load_workbook(path, read_only=True, data_only=True)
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
        if WORKSHEET_NAME not in source_workbook.sheetnames:
            raise WorkbookImportError(
                f"Required worksheet {WORKSHEET_NAME!r} was not found."
            )
        worksheet = source_workbook[WORKSHEET_NAME]
        cached_worksheet = cached_workbook[WORKSHEET_NAME]
        _validate_headers(worksheet)

        title = worksheet.cell(row=1, column=2).value
        if not isinstance(title, str) or SCHEME_NAME.casefold() not in title.casefold():
            raise WorkbookImportError("The workbook is not for Parag Parikh Flexi Cap Fund.")
        reporting_date = _parse_reporting_date(
            worksheet.cell(row=3, column=2).value
        )

        holdings: list[HoldingRecord] = []
        derivatives: list[DerivativeRecord] = []
        totals: list[ReportedTotal] = []
        source_rows: list[SourceRow] = []
        validations: list[ValidationResult] = []
        main_section: str | None = None
        subsection: str | None = None
        source_section: str | None = None
        derivative_subsection: str | None = None
        in_derivatives = False
        derivative_total_seen = False
        grand_total_weight: Decimal | None = None
        grand_total_row: int | None = None
        unknown_main_rows: list[int] = []
        invalid_numeric_rows: list[int] = []
        missing_security_isin_rows: list[int] = []
        unparsed_weight_rows: list[int] = []
        included_reported_weights: list[Decimal] = []
        balance_weights: list[Decimal] = []

        for row_number in range(1, worksheet.max_row + 1):
            cached_values = tuple(
                cached_worksheet.cell(row=row_number, column=column).value
                for column in range(1, worksheet.max_column + 1)
            )
            if _is_empty_row(cached_values) and all(
                source_worksheet_cell.value is None
                for source_worksheet_cell in (
                    worksheet.cell(row=row_number, column=column)
                    for column in range(1, worksheet.max_column + 1)
                )
            ):
                continue

            label = _find_label(cached_values)
            raw_values_json = _serialize_row(
                worksheet,
                cached_worksheet,
                row_number,
            )
            row_type = "SUPPLEMENTARY"

            if row_number == 1 or row_number == 3 or row_number == 4:
                row_type = "METADATA" if row_number != 4 else "HEADER"
                source_rows.append(
                    SourceRow(row_number, row_type, source_section, raw_values_json)
                )
                continue

            if label and label.casefold() == "derivatives":
                in_derivatives = True
                source_section = "Derivatives"
                row_type = "SECTION"
                source_rows.append(
                    SourceRow(row_number, row_type, source_section, raw_values_json)
                )
                continue

            if not in_derivatives and grand_total_row is None:
                if label and _is_report_total(label):
                    amount, weight = _nav_total_values(cached_values)
                    total_kind = label.strip().upper().replace(" ", "_")
                    weight_basis = "PERCENT_TO_NET_ASSETS"
                    if label.strip().casefold() == "grand total":
                        if grand_total_weight is not None or weight is None:
                            raise WorkbookImportError(
                                "The NAV section must contain exactly one numeric Grand Total."
                            )
                        grand_total_weight = weight
                        grand_total_row = row_number
                    if weight is None:
                        invalid_numeric_rows.append(row_number)
                    included_in_total = (
                        (
                            label.strip().casefold() == "total"
                            and main_section
                            in {
                                "equity & equity related",
                                "equity & equity related foreign investments",
                                "money market instruments",
                            }
                        )
                        or (
                            label.strip().casefold() == "sub total"
                            and main_section == "others"
                            and subsection == "mutual fund units"
                        )
                        or (
                            label.strip().casefold() == "total"
                            and main_section == "others"
                            and subsection == "reverse repo / treps"
                        )
                    )
                    totals.append(
                        ReportedTotal(
                            source_row=row_number,
                            source_section=source_section or "NAV",
                            total_kind=total_kind,
                            reported_amount=amount,
                            reported_weight=weight,
                            weight_basis=weight_basis,
                            raw_weight_value=_raw_text(
                                cached_values[6] if len(cached_values) > 6 else None
                            ),
                            raw_source_values_json=raw_values_json,
                            included_in_grand_total_check=included_in_total,
                        )
                    )
                    if included_in_total and weight is not None:
                        included_reported_weights.append(weight)
                    row_type = "NAV_TOTAL"
                    source_rows.append(
                        SourceRow(row_number, row_type, source_section, raw_values_json)
                    )
                    continue

                section_key = _main_section_key(label) if label else None
                if section_key is not None:
                    main_section = section_key
                    subsection = None
                    source_section = label.strip()
                    row_type = "SECTION"
                    source_rows.append(
                        SourceRow(row_number, row_type, source_section, raw_values_json)
                    )
                    continue

                if label and _is_section_heading(cached_values, label):
                    if label.casefold() in OTHER_ASSET_SECTIONS:
                        subsection = label.casefold()
                    elif not label.startswith("("):
                        subsection = label.casefold()
                    source_section = " > ".join(
                        section
                        for section in (main_section, subsection)
                        if section
                    )
                    row_type = "SECTION"
                    source_rows.append(
                        SourceRow(row_number, row_type, source_section, raw_values_json)
                    )
                    continue

                if (
                    label
                    and label.casefold().startswith("(c) unlisted")
                    and any(
                        isinstance(value, str) and value.strip().casefold() == "nil"
                        for value in cached_values
                    )
                ):
                    source_section = " > ".join(
                        section
                        for section in (main_section, label.strip())
                        if section
                    )
                    row_type = "SECTION_NOTE"
                    source_rows.append(
                        SourceRow(row_number, row_type, source_section, raw_values_json)
                    )
                    continue

                if (
                    label
                    and label.casefold() == "net receivables / (payables)"
                ):
                    asset_type = "NET_RECEIVABLES_PAYABLES"
                    position_kind: PositionKind = "BALANCE"
                    weight_column = 7
                    market_value_column = 6
                    quantity_column = 5
                    raw_weight = cached_values[weight_column - 1]
                else:
                    asset_type = _position_asset_type(
                        main_section,
                        subsection,
                        label or "",
                    )
                    if asset_type is None or label is None:
                        row_type = "UNCLASSIFIED_NAV_ROW"
                        unknown_main_rows.append(row_number)
                        source_rows.append(
                            SourceRow(row_number, row_type, source_section, raw_values_json)
                        )
                        continue

                    position_kind = (
                        "INSTRUMENT" if asset_type == "REPO_TREPS" else "SECURITY"
                    )
                    if asset_type == "REPO_TREPS":
                        repo_weight_format = worksheet.cell(
                            row=row_number,
                            column=7,
                        ).number_format
                        if (
                            cached_values[6] is not None
                            or (
                                isinstance(repo_weight_format, str)
                                and "%" in repo_weight_format
                            )
                        ):
                            weight_column = 7
                            market_value_column = 6
                            quantity_column = 5
                        else:
                            weight_column = 6
                            market_value_column = 5
                            quantity_column = 0
                        raw_weight = cached_values[weight_column - 1]
                    else:
                        weight_column = 7
                        market_value_column = 6
                        quantity_column = 5
                        raw_weight = cached_values[weight_column - 1]

                weight = _decimal_value(raw_weight)
                if weight is None:
                    unparsed_weight_rows.append(row_number)
                    weight_parse_status: Literal["PARSED", "UNPARSED"] = "UNPARSED"
                else:
                    weight_parse_status = "PARSED"
                    if not _is_percent_formatted(
                        worksheet,
                        row_number,
                        weight_column,
                    ):
                        invalid_numeric_rows.append(row_number)

                quantity = (
                    _decimal_value(cached_values[quantity_column - 1])
                    if quantity_column
                    else None
                )
                market_value = _decimal_value(
                    cached_values[market_value_column - 1]
                )
                yield_to_maturity = (
                    _decimal_value(cached_values[7])
                    if len(cached_values) > 7 and asset_type in {"DEBT", "REPO_TREPS"}
                    else None
                )
                yield_to_call = (
                    _decimal_value(cached_values[8])
                    if len(cached_values) > 8 and asset_type == "DEBT"
                    else None
                )
                if market_value is None:
                    invalid_numeric_rows.append(row_number)

                raw_isin = cached_values[2] if len(cached_values) > 2 else None
                isin = _valid_isin(raw_isin)
                if (
                    asset_type
                    in {"DOMESTIC_EQUITY", "FOREIGN_EQUITY", "DEBT"}
                    and isin is None
                ):
                    missing_security_isin_rows.append(row_number)

                instrument_code = cached_values[0] if cached_values else None
                if asset_type == "REPO_TREPS" and not instrument_code:
                    instrument_code = raw_isin
                if not isinstance(instrument_code, str) or not instrument_code.strip():
                    instrument_code = None

                raw_name = cached_values[1] if len(cached_values) > 1 else None
                if not isinstance(raw_name, str) or not raw_name.strip():
                    unknown_main_rows.append(row_number)
                    source_rows.append(
                        SourceRow(
                            row_number,
                            "UNCLASSIFIED_NAV_ROW",
                            source_section,
                            raw_values_json,
                        )
                    )
                    continue

                industry = cached_values[3] if len(cached_values) > 3 else None
                holdings.append(
                    HoldingRecord(
                        source_row=row_number,
                        instrument_code=instrument_code,
                        original_security_name=raw_name,
                        isin=isin,
                        asset_type=asset_type,
                        industry_or_rating=(
                            industry.strip()
                            if isinstance(industry, str) and industry.strip()
                            else None
                        ),
                        position_kind=position_kind,
                        weight_to_net_assets=weight,
                        raw_weight_value=_raw_text(raw_weight),
                        weight_parse_status=weight_parse_status,
                        quantity_value=quantity,
                        market_value=market_value,
                        yield_to_maturity=yield_to_maturity,
                        yield_to_call=yield_to_call,
                        source_section=source_section or "NAV",
                        instrument_category=subsection,
                        raw_source_values_json=raw_values_json,
                    )
                )
                if position_kind == "BALANCE" and weight is not None:
                    balance_weights.append(weight)
                row_type = "NAV_HOLDING"
                source_rows.append(
                    SourceRow(row_number, row_type, source_section, raw_values_json)
                )
                continue

            if in_derivatives and not derivative_total_seen:
                text_values = [
                    value.casefold().strip()
                    for value in cached_values
                    if isinstance(value, str) and value.strip()
                ]
                if any("name of the instrument" in value for value in text_values):
                    row_type = "DERIVATIVE_HEADER"
                    source_section = "Derivatives"
                    source_rows.append(
                        SourceRow(row_number, row_type, source_section, raw_values_json)
                    )
                    continue

                derivative_heading = (
                    re.sub(r"\s*/\s*", "/", label.casefold()) if label else ""
                )
                if derivative_heading in {
                    "index/stock futures",
                    "index/stock options",
                }:
                    derivative_subsection = label.strip()
                    source_section = f"Derivatives > {derivative_subsection}"
                    row_type = "SECTION"
                    source_rows.append(
                        SourceRow(row_number, row_type, source_section, raw_values_json)
                    )
                    continue

                if label and _is_report_total(label):
                    amount, exposure = _last_numeric_values(cached_values)
                    totals.append(
                        ReportedTotal(
                            source_row=row_number,
                            source_section=source_section or "Derivatives",
                            total_kind=label.strip().upper().replace(" ", "_"),
                            reported_amount=amount,
                            reported_weight=exposure,
                            weight_basis="PERCENT_TO_AUM",
                            raw_weight_value=_last_numeric_raw_value(cached_values),
                            raw_source_values_json=raw_values_json,
                            included_in_grand_total_check=False,
                        )
                    )
                    if label.strip().casefold() == "total":
                        derivative_total_seen = True
                    row_type = "DERIVATIVE_TOTAL"
                    source_rows.append(
                        SourceRow(row_number, row_type, source_section, raw_values_json)
                    )
                    continue

                if derivative_subsection is None:
                    row_type = "UNCLASSIFIED_DERIVATIVE_ROW"
                    unknown_main_rows.append(row_number)
                    source_rows.append(
                        SourceRow(row_number, row_type, source_section, raw_values_json)
                    )
                    continue

                if derivative_subsection.casefold().endswith("futures"):
                    code = cached_values[0] if len(cached_values) > 0 else None
                    name_value = cached_values[1] if len(cached_values) > 1 else None
                    direction_value = cached_values[2] if len(cached_values) > 2 else None
                    quantity_value = _decimal_value(
                        cached_values[3] if len(cached_values) > 3 else None
                    )
                    market_value = _decimal_value(
                        cached_values[4] if len(cached_values) > 4 else None
                    )
                    raw_exposure = (
                        cached_values[5] if len(cached_values) > 5 else None
                    )
                    notes_value = cached_values[6] if len(cached_values) > 6 else None
                    exposure_column = 6
                    derivative_type = "FUTURE"
                else:
                    code = cached_values[0] if len(cached_values) > 0 else None
                    name_value = cached_values[1] if len(cached_values) > 1 else None
                    direction_value = None
                    quantity_value = _decimal_value(
                        cached_values[3] if len(cached_values) > 3 else None
                    )
                    market_value = _decimal_value(
                        cached_values[4] if len(cached_values) > 4 else None
                    )
                    raw_exposure = (
                        cached_values[5] if len(cached_values) > 5 else None
                    )
                    notes_value = cached_values[6] if len(cached_values) > 6 else None
                    exposure_column = 6
                    derivative_type = "OPTION"

                if not isinstance(name_value, str) or not name_value.strip():
                    row_type = "UNCLASSIFIED_DERIVATIVE_ROW"
                    unknown_main_rows.append(row_number)
                    source_rows.append(
                        SourceRow(row_number, row_type, source_section, raw_values_json)
                    )
                    continue

                exposure = _decimal_value(raw_exposure)
                if exposure is None:
                    unparsed_weight_rows.append(row_number)
                elif not _is_percent_formatted(
                    worksheet,
                    row_number,
                    exposure_column,
                ):
                    invalid_numeric_rows.append(row_number)
                derivatives.append(
                    DerivativeRecord(
                        source_row=row_number,
                        instrument_code=(
                            code.strip()
                            if isinstance(code, str) and code.strip()
                            else None
                        ),
                        instrument_name=name_value.strip(),
                        derivative_type=derivative_type,
                        direction=(
                            direction_value.strip()
                            if isinstance(direction_value, str)
                            and direction_value.strip()
                            else None
                        ),
                        quantity_value=quantity_value,
                        market_value=market_value,
                        exposure_to_aum=exposure,
                        raw_exposure_value=_raw_text(raw_exposure),
                        notes=(
                            notes_value.strip()
                            if isinstance(notes_value, str) and notes_value.strip()
                            else None
                        ),
                        raw_source_values_json=raw_values_json,
                    )
                )
                row_type = "DERIVATIVE_POSITION"
                source_rows.append(
                    SourceRow(row_number, row_type, source_section, raw_values_json)
                )
                continue

            source_rows.append(
                SourceRow(row_number, row_type, source_section, raw_values_json)
            )

        if grand_total_weight is None or grand_total_row is None:
            raise WorkbookImportError("The NAV holdings section has no Grand Total.")
        if not holdings:
            raise WorkbookImportError("The workbook contains no NAV holding records.")
        if not derivatives or not derivative_total_seen:
            unknown_main_rows.append(0)

        reported_weight_sum = sum(included_reported_weights, Decimal("0"))
        reported_weight_sum += sum(balance_weights, Decimal("0"))
        reported_totals_pass = (
            abs(reported_weight_sum - grand_total_weight) <= WEIGHT_TOLERANCE
        )
        reconciliation_status: Literal["PASS", "FAIL"] = (
            "PASS" if reported_totals_pass else "FAIL"
        )

        if reported_totals_pass:
            validations.append(
                ValidationResult(
                    "REPORTED_TOTAL_RECONCILIATION",
                    "PASS",
                    str(reported_weight_sum),
                    str(grand_total_weight),
                    "Selected reported NAV subtotals and balances reconcile to Grand Total.",
                    False,
                )
            )
        else:
            validations.append(
                ValidationResult(
                    "REPORTED_TOTAL_RECONCILIATION",
                    "FAIL",
                    str(reported_weight_sum),
                    str(grand_total_weight),
                    "Reported NAV subtotals and balances do not reconcile to Grand Total.",
                    True,
                )
            )

        if unparsed_weight_rows:
            validations.append(
                ValidationResult(
                    "UNRESOLVED_WEIGHT_VALUES",
                    "WARNING",
                    ",".join(str(row) for row in unparsed_weight_rows),
                    "all source weights numeric and explicitly parsed",
                    "Text-formatted weights were preserved verbatim and stored as NULL.",
                    True,
                )
            )

        if not unparsed_weight_rows:
            parsed_position_weights = [
                holding.weight_to_net_assets
                for holding in holdings
                if holding.weight_to_net_assets is not None
            ]
            position_weight_sum = sum(parsed_position_weights, Decimal("0"))
            position_tolerance = WEIGHT_TOLERANCE * Decimal(
                len(parsed_position_weights) + 1
            )
            positions_pass = (
                abs(position_weight_sum - grand_total_weight) <= position_tolerance
            )
            validations.append(
                ValidationResult(
                    "POSITION_WEIGHT_RECONCILIATION",
                    "PASS" if positions_pass else "FAIL",
                    str(position_weight_sum),
                    str(grand_total_weight),
                    "Numeric NAV position weights were checked against Grand Total.",
                    not positions_pass,
                )
            )
            if not positions_pass:
                reconciliation_status = "FAIL"
        else:
            validations.append(
                ValidationResult(
                    "POSITION_WEIGHT_RECONCILIATION",
                    "WARNING",
                    f"{len(unparsed_weight_rows)} unresolved values",
                    "all NAV position weights reconciled",
                    "Position-level reconciliation is blocked by unresolved source weights.",
                    True,
                )
            )

        if unknown_main_rows:
            validations.append(
                ValidationResult(
                    "SOURCE_ROW_CLASSIFICATION",
                    "FAIL",
                    ",".join(str(row) for row in unknown_main_rows),
                    "all NAV and derivative rows classified",
                    "At least one relevant row could not be classified.",
                    True,
                )
            )
        else:
            validations.append(
                ValidationResult(
                    "SOURCE_ROW_CLASSIFICATION",
                    "PASS",
                    str(len(holdings) + len(derivatives)),
                    "all NAV and derivative positions classified",
                    "All recognized position rows were classified.",
                    False,
                )
            )

        if invalid_numeric_rows:
            validations.append(
                ValidationResult(
                    "SOURCE_NUMERIC_FORMAT",
                    "FAIL",
                    ",".join(str(row) for row in invalid_numeric_rows),
                    "numeric fields and percentage formats valid",
                    "At least one numeric value or weight format is invalid.",
                    True,
                )
            )
        else:
            validations.append(
                ValidationResult(
                    "SOURCE_NUMERIC_FORMAT",
                    "PASS",
                    "no invalid numeric fields found",
                    "numeric fields and percentage formats valid",
                    "Numeric source fields passed basic type and format checks.",
                    False,
                )
            )

        if missing_security_isin_rows:
            validations.append(
                ValidationResult(
                    "SECURITY_ISIN",
                    "FAIL",
                    ",".join(str(row) for row in missing_security_isin_rows),
                    "ISIN present for equity and debt securities",
                    "A security row is missing a valid-looking ISIN; no value was inferred.",
                    True,
                )
            )
        else:
            validations.append(
                ValidationResult(
                    "SECURITY_ISIN",
                    "PASS",
                    "security ISINs present; repo/TREPS identifier is not treated as ISIN",
                    "security identifiers preserved without inference",
                    "No missing ISIN was found for classified equity or debt securities.",
                    False,
                )
            )

        if not unparsed_weight_rows and not unknown_main_rows and not invalid_numeric_rows:
            readiness_status: Literal["READY", "BLOCKED"] = (
                "READY" if reported_totals_pass and reconciliation_status == "PASS"
                else "BLOCKED"
            )
        else:
            readiness_status = "BLOCKED"

        return ParsedWorkbook(
            reporting_date=reporting_date,
            holdings=tuple(holdings),
            derivatives=tuple(derivatives),
            reported_totals=tuple(totals),
            source_rows=tuple(source_rows),
            grand_total_weight=grand_total_weight,
            reconciliation_status=reconciliation_status,
            readiness_status=readiness_status,
            validations=tuple(validations),
        )
    finally:
        source_workbook.close()
        cached_workbook.close()


def _database_schema_version(connection: sqlite3.Connection) -> str | None:
    row = connection.execute(
        """
        SELECT metadata_value
        FROM app_metadata
        WHERE metadata_key = 'schema_version'
        """
    ).fetchone()
    return None if row is None else str(row[0])


def _raise_if_duplicate(connection: sqlite3.Connection, checksum: str) -> None:
    if connection.execute(
        "SELECT 1 FROM source_documents WHERE sha256 = ?",
        (checksum,),
    ).fetchone():
        raise DuplicateImportError(
            "This exact source document has already been recorded."
        )


def _record_failed_import(
    database_path: Path,
    workbook_path: Path,
    source_url: str,
    checksum: str,
    file_size: int,
    error: WorkbookImportError,
) -> None:
    connection = create_connection(database_path)
    try:
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            _raise_if_duplicate(connection, checksum)
            cursor = connection.execute(
                """
                INSERT INTO source_documents (
                    source_name, source_url, source_path, original_filename,
                    sha256, file_size_bytes, retrieved_at_utc, import_status,
                    error_message, parser_version
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, 'FAILED', ?, ?)
                """,
                (
                    SOURCE_NAME,
                    source_url,
                    str(workbook_path.resolve()),
                    workbook_path.name,
                    checksum,
                    file_size,
                    datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    str(error),
                    PARSER_VERSION,
                ),
            )
            connection.execute(
                """
                INSERT INTO import_validation_results (
                    source_document_id, snapshot_id, check_name, result,
                    observed_value, expected_value, message,
                    validated_at_utc, blocks_analysis
                )
                VALUES (?, NULL, 'WORKBOOK_IMPORT', 'FAIL', NULL, NULL, ?, ?, 1)
                """,
                (
                    cursor.lastrowid,
                    str(error),
                    datetime.now(timezone.utc).isoformat(timespec="seconds"),
                ),
            )
    finally:
        connection.close()


def _decimal_to_float(value: Decimal | None) -> float | None:
    return None if value is None else float(value)


def import_ppfas_flexicap_workbook(
    workbook_path: Path,
    database_path: Path,
    source_url: str,
    *,
    activate_revision: bool = False,
) -> ImportSummary:
    path = Path(workbook_path)
    database_path = Path(database_path)
    if not path.is_file():
        raise FileNotFoundError(f"Workbook not found: {path}")
    if not isinstance(source_url, str) or not source_url.strip():
        raise ValueError("A direct source URL is required for provenance.")

    initialize_database(database_path)
    connection = create_connection(database_path)
    try:
        if _database_schema_version(connection) != SCHEMA_VERSION:
            raise DatabaseMigrationRequiredError(
                "The database is still schema version 2. Run the explicitly "
                "approved v2-to-v3 migration before importing PPFAS data."
            )
    finally:
        connection.close()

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
        _record_failed_import(
            database_path,
            path,
            source_url.strip(),
            checksum,
            file_size,
            exc,
        )
        raise

    connection = create_connection(database_path)
    try:
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            _raise_if_duplicate(connection, checksum)
            existing_revisions = connection.execute(
                """
                SELECT snapshot_id, revision_number, is_active_revision
                FROM holdings_snapshots
                WHERE scheme_name = ? AND scheme_variant = ? AND reporting_date = ?
                ORDER BY revision_number
                """,
                (
                    SCHEME_NAME,
                    SCHEME_VARIANT,
                    parsed.reporting_date.isoformat(),
                ),
            ).fetchall()
            revision_number = (
                max(row["revision_number"] for row in existing_revisions) + 1
                if existing_revisions
                else 1
            )
            make_active = not existing_revisions or activate_revision
            if make_active and existing_revisions:
                connection.execute(
                    """
                    UPDATE holdings_snapshots
                    SET is_active_revision = 0
                    WHERE scheme_name = ? AND scheme_variant = ?
                      AND reporting_date = ? AND is_active_revision = 1
                    """,
                    (
                        SCHEME_NAME,
                        SCHEME_VARIANT,
                        parsed.reporting_date.isoformat(),
                    ),
                )

            source_cursor = connection.execute(
                """
                INSERT INTO source_documents (
                    source_name, source_url, source_path, original_filename,
                    sha256, file_size_bytes, retrieved_at_utc, import_status,
                    error_message, parser_version
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, 'IMPORTED', NULL, ?)
                """,
                (
                    SOURCE_NAME,
                    source_url.strip(),
                    str(path.resolve()),
                    path.name,
                    checksum,
                    file_size,
                    datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    PARSER_VERSION,
                ),
            )
            source_document_id = int(source_cursor.lastrowid)
            snapshot_cursor = connection.execute(
                """
                INSERT INTO holdings_snapshots (
                    source_document_id, scheme_name, scheme_variant,
                    reporting_date, disclosure_scope, weight_basis,
                    reconciled_weight, reconciliation_status,
                    revision_number, is_active_revision,
                    analysis_readiness_status
                )
                VALUES (?, ?, ?, ?, 'COMPLETE_DISCLOSURE',
                        'PERCENT_TO_NET_ASSETS', ?, ?, ?, ?, ?)
                """,
                (
                    source_document_id,
                    SCHEME_NAME,
                    SCHEME_VARIANT,
                    parsed.reporting_date.isoformat(),
                    float(parsed.grand_total_weight),
                    parsed.reconciliation_status,
                    revision_number,
                    int(make_active),
                    parsed.readiness_status,
                ),
            )
            snapshot_id = int(snapshot_cursor.lastrowid)

            for record in parsed.holdings:
                connection.execute(
                    """
                    INSERT INTO holding_records (
                        snapshot_id, source_row, original_security_name,
                        normalized_security_name, isin, asset_type,
                        industry_or_rating, position_kind,
                        weight_to_net_assets, raw_weight_value,
                        weight_parse_status, instrument_code, quantity_value,
                        quantity_unit, market_value, market_value_unit,
                        yield_to_maturity, yield_to_call, source_section,
                        instrument_category, raw_source_values_json
                    )
                    VALUES (?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL,
                            ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        snapshot_id,
                        record.source_row,
                        record.original_security_name,
                        record.isin,
                        record.asset_type,
                        record.industry_or_rating,
                        record.position_kind,
                        _decimal_to_float(record.weight_to_net_assets),
                        record.raw_weight_value,
                        record.weight_parse_status,
                        record.instrument_code,
                        _decimal_to_float(record.quantity_value),
                        _decimal_to_float(record.market_value),
                        MARKET_VALUE_UNIT,
                        _decimal_to_float(record.yield_to_maturity),
                        _decimal_to_float(record.yield_to_call),
                        record.source_section,
                        record.instrument_category,
                        record.raw_source_values_json,
                    ),
                )

            for record in parsed.derivatives:
                connection.execute(
                    """
                    INSERT INTO derivative_records (
                        snapshot_id, source_row, instrument_code,
                        instrument_name, derivative_type, direction,
                        quantity_value, market_value, market_value_unit,
                        exposure_to_aum, raw_exposure_value, notes,
                        raw_source_values_json
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        snapshot_id,
                        record.source_row,
                        record.instrument_code,
                        record.instrument_name,
                        record.derivative_type,
                        record.direction,
                        _decimal_to_float(record.quantity_value),
                        _decimal_to_float(record.market_value),
                        MARKET_VALUE_UNIT,
                        _decimal_to_float(record.exposure_to_aum),
                        record.raw_exposure_value,
                        record.notes,
                        record.raw_source_values_json,
                    ),
                )

            for total in parsed.reported_totals:
                connection.execute(
                    """
                    INSERT INTO reported_portfolio_totals (
                        snapshot_id, source_row, source_section, total_kind,
                        reported_amount, amount_unit, reported_weight,
                        weight_basis, raw_weight_value, raw_source_values_json
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        snapshot_id,
                        total.source_row,
                        total.source_section,
                        total.total_kind,
                        _decimal_to_float(total.reported_amount),
                        MARKET_VALUE_UNIT,
                        _decimal_to_float(total.reported_weight),
                        total.weight_basis,
                        total.raw_weight_value,
                        total.raw_source_values_json,
                    ),
                )

            for source_row in parsed.source_rows:
                connection.execute(
                    """
                    INSERT INTO source_workbook_rows (
                        source_document_id, worksheet_name, source_row,
                        row_type, source_section, raw_source_values_json
                    )
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        source_document_id,
                        WORKSHEET_NAME,
                        source_row.source_row,
                        source_row.row_type,
                        source_row.source_section,
                        source_row.raw_source_values_json,
                    ),
                )

            validated_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
            for validation in parsed.validations:
                connection.execute(
                    """
                    INSERT INTO import_validation_results (
                        source_document_id, snapshot_id, check_name, result,
                        observed_value, expected_value, message,
                        validated_at_utc, blocks_analysis
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                        int(validation.blocks_analysis),
                    ),
                )
    finally:
        connection.close()

    return ImportSummary(
        source_document_id=source_document_id,
        snapshot_id=snapshot_id,
        reporting_date=parsed.reporting_date,
        revision_number=revision_number,
        is_active_revision=make_active,
        holding_record_count=len(parsed.holdings),
        derivative_record_count=len(parsed.derivatives),
        unresolved_weight_count=sum(
            record.weight_parse_status == "UNPARSED" for record in parsed.holdings
        ),
        reconciliation_status=parsed.reconciliation_status,
        analysis_readiness_status=parsed.readiness_status,
    )


def activate_snapshot_revision(database_path: Path, snapshot_id: int) -> None:
    """Explicitly activate a stored revision without changing its source records."""
    connection = create_connection(Path(database_path))
    try:
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            target = connection.execute(
                """
                SELECT scheme_name, scheme_variant, reporting_date
                FROM holdings_snapshots
                WHERE snapshot_id = ?
                """,
                (snapshot_id,),
            ).fetchone()
            if target is None:
                raise ValueError(f"Unknown holdings snapshot: {snapshot_id}")
            connection.execute(
                """
                UPDATE holdings_snapshots
                SET is_active_revision = 0
                WHERE scheme_name = ? AND scheme_variant = ?
                  AND reporting_date = ?
                """,
                (target[0], target[1], target[2]),
            )
            connection.execute(
                """
                UPDATE holdings_snapshots
                SET is_active_revision = 1
                WHERE snapshot_id = ?
                """,
                (snapshot_id,),
            )
    finally:
        connection.close()


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Import a PPFAS Parag Parikh Flexi Cap portfolio workbook."
    )
    parser.add_argument("--workbook", type=Path, required=True)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--source-url", required=True)
    parser.add_argument(
        "--activate-revision",
        action="store_true",
        help="Explicitly make this revision active if a same-date revision exists.",
    )
    args = parser.parse_args()

    summary = import_ppfas_flexicap_workbook(
        args.workbook,
        args.database,
        args.source_url,
        activate_revision=args.activate_revision,
    )
    print(
        f"Imported snapshot {summary.snapshot_id} revision "
        f"{summary.revision_number}; readiness="
        f"{summary.analysis_readiness_status}; unresolved weights="
        f"{summary.unresolved_weight_count}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
