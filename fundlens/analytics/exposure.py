from collections import defaultdict
from decimal import Decimal
from typing import Sequence, TypedDict

from .models import (
    AssetClass,
    ClassificationStatus,
    CombinedStockExposureResult,
    ExposureAllocation,
    FundHoldingsSnapshot,
    MarketCapClassification,
    MarketCapExposureResult,
    OverallReadinessStatus,
    PortfolioAllocation,
    ResultStatus,
    SectorExposureResult,
    SecurityIdentifierType,
    StockExposure,
    UnresolvedPosition,
)
from .validation import (
    allocation_amounts_by_fund,
    quantize_money,
    quantize_percent,
    validate_portfolio,
)


_ONE_HUNDRED = Decimal("100")


class _StockAggregate(TypedDict):
    fund_weights: dict[str, Decimal]
    funds: set[str]
    names: set[str]


def _unavailable_combined(
    denominator: str, issues: tuple[str, ...], warnings: tuple[str, ...] = ()
) -> CombinedStockExposureResult:
    return CombinedStockExposureResult(
        status=ResultStatus.UNAVAILABLE,
        denominator_description=denominator,
        blocking_issues=issues,
        warnings=warnings,
    )


def _unavailable_sector(
    denominator: str, issues: tuple[str, ...], warnings: tuple[str, ...] = ()
) -> SectorExposureResult:
    return SectorExposureResult(
        status=ResultStatus.UNAVAILABLE,
        denominator_description=denominator,
        non_sector_exposure_amount_inr=None,
        blocking_issues=issues,
        warnings=warnings,
    )


def _unavailable_market_cap(
    denominator: str, issues: tuple[str, ...], warnings: tuple[str, ...] = ()
) -> MarketCapExposureResult:
    return MarketCapExposureResult(
        status=ResultStatus.UNAVAILABLE,
        denominator_description=denominator,
        non_equity_exposure_amount_inr=None,
        blocking_issues=issues,
        warnings=warnings,
    )


def _position_amount(allocation_amount: Decimal, weight_pct: Decimal) -> Decimal:
    return allocation_amount * weight_pct / _ONE_HUNDRED


def calculate_combined_stock_exposure(
    portfolio: PortfolioAllocation,
    snapshots: Sequence[FundHoldingsSnapshot],
) -> CombinedStockExposureResult:
    """Calculate stock exposure over total allocated investment, without equity normalization."""
    denominator = (
        "Total allocated portfolio investment; equity holdings are not renormalized."
    )
    quality = validate_portfolio(portfolio, snapshots)
    if quality.readiness_status != OverallReadinessStatus.READY:
        return _unavailable_combined(
            denominator, quality.blocking_issues, quality.warnings
        )

    allocations = allocation_amounts_by_fund(portfolio)
    stock_rows: dict[tuple[SecurityIdentifierType, str], _StockAggregate] = {}
    unresolved: list[UnresolvedPosition] = []
    missing_equity_identifier = False

    for snapshot in sorted(snapshots, key=lambda item: item.fund_identifier):
        allocation_amount = allocations[snapshot.fund_identifier]
        for position in snapshot.positions:
            amount = _position_amount(
                allocation_amount, position.holding_weight_pct
            )
            if position.asset_class == AssetClass.EQUITY:
                if position.security_identifier is None:
                    missing_equity_identifier = True
                    unresolved.append(
                        UnresolvedPosition(
                            fund_identifier=snapshot.fund_identifier,
                            security_name=position.security_name,
                            asset_class=position.asset_class,
                            holding_weight_pct=position.holding_weight_pct,
                            exposure_amount_inr=quantize_money(amount),
                            reason="Equity position has no stable security identifier.",
                        )
                    )
                    continue
                if position.security_identifier_type is None:
                    raise ValueError(
                        "A security identifier type is required with its identifier."
                    )
                key = (
                    position.security_identifier_type,
                    position.security_identifier,
                )
                if key not in stock_rows:
                    stock_rows[key] = {
                        "fund_weights": defaultdict(Decimal),
                        "funds": set(),
                        "names": set(),
                    }
                row = stock_rows[key]
                row["fund_weights"][snapshot.fund_identifier] += (
                    position.holding_weight_pct
                )
                row["funds"].add(snapshot.fund_identifier)
                row["names"].add(position.security_name)
            elif position.asset_class in {
                AssetClass.AGGREGATE,
                AssetClass.UNCLASSIFIED,
            }:
                unresolved.append(
                    UnresolvedPosition(
                        fund_identifier=snapshot.fund_identifier,
                        security_name=position.security_name,
                        asset_class=position.asset_class,
                        holding_weight_pct=position.holding_weight_pct,
                        exposure_amount_inr=quantize_money(amount),
                        reason="Position is not disclosed at identified-stock level.",
                    )
                )
            else:
                unresolved.append(
                    UnresolvedPosition(
                        fund_identifier=snapshot.fund_identifier,
                        security_name=position.security_name,
                        asset_class=position.asset_class,
                        holding_weight_pct=position.holding_weight_pct,
                        exposure_amount_inr=quantize_money(amount),
                        reason=f"{position.asset_class.value} is not a stock position.",
                    )
                )

    if missing_equity_identifier:
        return CombinedStockExposureResult(
            status=ResultStatus.UNAVAILABLE,
            denominator_description=denominator,
            excluded_positions=tuple(unresolved),
            blocking_issues=(
                "Stock-level exposure is unavailable because at least one equity "
                "position lacks a stable security identifier.",
            ),
            warnings=quality.warnings,
        )

    total_allocated = sum(allocations.values(), Decimal("0"))
    exposures: list[StockExposure] = []
    for (identifier_type, identifier), row in stock_rows.items():
        fund_weights = row["fund_weights"]
        exposure_amount = sum(
            (
                allocations[fund_id] * weight_pct / _ONE_HUNDRED
                for fund_id, weight_pct in fund_weights.items()
            ),
            Decimal("0"),
        )
        names = tuple(sorted(row["names"]))
        contributing_funds = tuple(sorted(row["funds"]))
        exposures.append(
            StockExposure(
                security_identifier=identifier,
                security_identifier_type=identifier_type,
                security_name=names[0],
                reported_names=names,
                combined_exposure_pct=quantize_percent(
                    exposure_amount * _ONE_HUNDRED / total_allocated
                ),
                exposure_amount_inr=quantize_money(exposure_amount),
                number_of_funds=len(contributing_funds),
                contributing_funds=contributing_funds,
            )
        )
    exposures.sort(
        key=lambda item: (
            -item.exposure_amount_inr,
            item.security_identifier_type.value,
            item.security_identifier,
        )
    )
    unresolved.sort(
        key=lambda item: (
            item.fund_identifier,
            item.security_name,
            item.asset_class.value,
            item.reason,
        )
    )

    has_unresolved_positions = any(
        item.asset_class in {AssetClass.AGGREGATE, AssetClass.UNCLASSIFIED}
        for item in unresolved
    )
    warnings = list(quality.warnings)
    if has_unresolved_positions:
        warnings.append(
            "Aggregate and unclassified positions are reported separately and are "
            "not allocated to identified stocks."
        )
    return CombinedStockExposureResult(
        status=(
            ResultStatus.QUALIFIED
            if has_unresolved_positions
            else ResultStatus.AVAILABLE
        ),
        denominator_description=denominator,
        exposures=tuple(exposures),
        excluded_positions=tuple(unresolved),
        warnings=tuple(dict.fromkeys(warnings)),
    )


def calculate_sector_exposure(
    portfolio: PortfolioAllocation,
    snapshots: Sequence[FundHoldingsSnapshot],
) -> SectorExposureResult:
    """Calculate sector exposure as a share of total allocated portfolio investment."""
    denominator = "Total allocated portfolio investment; no sector renormalization."
    quality = validate_portfolio(portfolio, snapshots)
    if quality.readiness_status != OverallReadinessStatus.READY:
        return _unavailable_sector(
            denominator, quality.blocking_issues, quality.warnings
        )

    allocations = allocation_amounts_by_fund(portfolio)
    total_allocated = sum(allocations.values(), Decimal("0"))
    amounts: dict[str, Decimal] = defaultdict(Decimal)
    funds_by_category: dict[str, set[str]] = defaultdict(set)
    non_sector_amount = Decimal("0")
    unknown_classification = False

    for snapshot in sorted(snapshots, key=lambda item: item.fund_identifier):
        allocation_amount = allocations[snapshot.fund_identifier]
        for position in snapshot.positions:
            amount = _position_amount(
                allocation_amount, position.holding_weight_pct
            )
            if position.asset_class == AssetClass.EQUITY:
                if (
                    position.sector_classification_status
                    == ClassificationStatus.VERIFIED
                    and position.sector is not None
                ):
                    category = position.sector
                else:
                    category = "UNKNOWN"
                    unknown_classification = True
            elif position.asset_class in {
                AssetClass.AGGREGATE,
                AssetClass.UNCLASSIFIED,
            }:
                category = "UNCLASSIFIED"
                unknown_classification = True
            else:
                non_sector_amount += amount
                continue
            amounts[category] += amount
            funds_by_category[category].add(snapshot.fund_identifier)

    rows = [
        ExposureAllocation(
            category=category,
            exposure_pct_of_portfolio=quantize_percent(
                amount * _ONE_HUNDRED / total_allocated
            ),
            exposure_amount_inr=quantize_money(amount),
            number_of_funds=len(funds_by_category[category]),
        )
        for category, amount in amounts.items()
    ]
    rows.sort(key=lambda row: (-row.exposure_amount_inr, row.category))
    warnings = list(quality.warnings)
    if unknown_classification:
        warnings.append(
            "UNKNOWN and UNCLASSIFIED exposures are retained; sectors are not inferred."
        )
    return SectorExposureResult(
        status=(
            ResultStatus.QUALIFIED
            if unknown_classification
            else ResultStatus.AVAILABLE
        ),
        denominator_description=denominator,
        allocations=tuple(rows),
        non_sector_exposure_amount_inr=quantize_money(non_sector_amount),
        warnings=tuple(dict.fromkeys(warnings)),
    )


def calculate_market_cap_exposure(
    portfolio: PortfolioAllocation,
    snapshots: Sequence[FundHoldingsSnapshot],
) -> MarketCapExposureResult:
    """Calculate market-cap exposure as a share of total allocated investment."""
    denominator = "Total allocated portfolio investment; no equity renormalization."
    quality = validate_portfolio(portfolio, snapshots)
    if quality.readiness_status != OverallReadinessStatus.READY:
        return _unavailable_market_cap(
            denominator, quality.blocking_issues, quality.warnings
        )

    allocations = allocation_amounts_by_fund(portfolio)
    total_allocated = sum(allocations.values(), Decimal("0"))
    amounts: dict[str, Decimal] = defaultdict(Decimal)
    funds_by_category: dict[str, set[str]] = defaultdict(set)
    non_equity_amount = Decimal("0")
    unknown_classification = False

    for snapshot in sorted(snapshots, key=lambda item: item.fund_identifier):
        allocation_amount = allocations[snapshot.fund_identifier]
        for position in snapshot.positions:
            amount = _position_amount(
                allocation_amount, position.holding_weight_pct
            )
            if position.asset_class == AssetClass.EQUITY:
                if (
                    position.market_cap_classification_status
                    == ClassificationStatus.VERIFIED
                    and position.market_cap_classification is not None
                    and position.market_cap_classification
                    != MarketCapClassification.UNKNOWN
                ):
                    category = position.market_cap_classification.value
                else:
                    category = MarketCapClassification.UNKNOWN.value
                    unknown_classification = True
            elif position.asset_class in {
                AssetClass.AGGREGATE,
                AssetClass.UNCLASSIFIED,
            }:
                category = "UNCLASSIFIED"
                unknown_classification = True
            else:
                non_equity_amount += amount
                continue
            amounts[category] += amount
            funds_by_category[category].add(snapshot.fund_identifier)

    rows = [
        ExposureAllocation(
            category=category,
            exposure_pct_of_portfolio=quantize_percent(
                amount * _ONE_HUNDRED / total_allocated
            ),
            exposure_amount_inr=quantize_money(amount),
            number_of_funds=len(funds_by_category[category]),
        )
        for category, amount in amounts.items()
    ]
    rows.sort(key=lambda row: (-row.exposure_amount_inr, row.category))
    warnings = list(quality.warnings)
    if unknown_classification:
        warnings.append(
            "UNKNOWN and UNCLASSIFIED market-cap exposures are retained; "
            "market capitalization is not inferred."
        )
    return MarketCapExposureResult(
        status=(
            ResultStatus.QUALIFIED
            if unknown_classification
            else ResultStatus.AVAILABLE
        ),
        denominator_description=denominator,
        allocations=tuple(rows),
        non_equity_exposure_amount_inr=quantize_money(non_equity_amount),
        warnings=tuple(dict.fromkeys(warnings)),
    )
