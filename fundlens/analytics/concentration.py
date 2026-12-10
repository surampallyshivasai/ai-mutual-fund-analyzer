from decimal import Decimal
from typing import Sequence

from .exposure import calculate_combined_stock_exposure
from .models import (
    AssetClass,
    ConcentrationResult,
    FundHoldingsSnapshot,
    OverallReadinessStatus,
    PortfolioAllocation,
    ResultStatus,
)
from .validation import (
    allocation_amounts_by_fund,
    quantize_money,
    quantize_percent,
    validate_portfolio,
)


_ONE_HUNDRED = Decimal("100")


def calculate_concentration(
    portfolio: PortfolioAllocation,
    snapshots: Sequence[FundHoldingsSnapshot],
) -> ConcentrationResult:
    """Calculate concentration using each stock's share of total portfolio investment."""
    denominator = (
        "Total allocated portfolio investment; stock weights are not normalized "
        "to 100% of equity."
    )
    quality = validate_portfolio(portfolio, snapshots)
    if quality.readiness_status != OverallReadinessStatus.READY:
        return ConcentrationResult(
            status=ResultStatus.UNAVAILABLE,
            denominator_description=denominator,
            top_5_stock_concentration_pct=None,
            top_10_stock_concentration_pct=None,
            herfindahl_hirschman_index=None,
            effective_number_of_holdings=None,
            unidentified_exposure_amount_inr=None,
            blocking_issues=quality.blocking_issues,
            warnings=quality.warnings,
        )

    combined = calculate_combined_stock_exposure(portfolio, snapshots)
    allocations = allocation_amounts_by_fund(portfolio)
    unresolved_amount: Decimal | None = None
    if combined.excluded_positions:
        unresolved_amount = sum(
            (
                allocations[item.fund_identifier]
                * item.holding_weight_pct
                / _ONE_HUNDRED
                for item in combined.excluded_positions
                if item.asset_class
                in {
                    AssetClass.AGGREGATE,
                    AssetClass.UNCLASSIFIED,
                    AssetClass.EQUITY,
                }
            ),
            Decimal("0"),
        )

    if combined.status == ResultStatus.UNAVAILABLE:
        return ConcentrationResult(
            status=ResultStatus.UNAVAILABLE,
            denominator_description=denominator,
            top_5_stock_concentration_pct=None,
            top_10_stock_concentration_pct=None,
            herfindahl_hirschman_index=None,
            effective_number_of_holdings=None,
            unidentified_exposure_amount_inr=(
                quantize_money(unresolved_amount)
                if unresolved_amount is not None
                else None
            ),
            blocking_issues=combined.blocking_issues,
            warnings=combined.warnings,
        )

    total_allocated = sum(allocations.values(), Decimal("0"))
    security_exposure_amounts: dict[tuple[str, str], Decimal] = {}
    for snapshot in snapshots:
        allocation_amount = allocations[snapshot.fund_identifier]
        for position in snapshot.positions:
            if (
                position.asset_class == AssetClass.EQUITY
                and position.security_identifier is not None
                and position.security_identifier_type is not None
            ):
                key = (
                    position.security_identifier_type.value,
                    position.security_identifier,
                )
                security_exposure_amounts[key] = (
                    security_exposure_amounts.get(key, Decimal("0"))
                    + allocation_amount
                    * position.holding_weight_pct
                    / _ONE_HUNDRED
                )

    exact_weights = sorted(
        (
            exposure_amount / total_allocated
            for exposure_amount in security_exposure_amounts.values()
        ),
        reverse=True,
    )
    top_5 = quantize_percent(
        sum(exact_weights[:5], Decimal("0")) * _ONE_HUNDRED
    )
    top_10 = quantize_percent(
        sum(exact_weights[:10], Decimal("0")) * _ONE_HUNDRED
    )
    hhi_exact = sum(
        (weight**2 for weight in exact_weights),
        Decimal("0"),
    )
    hhi = hhi_exact.quantize(Decimal("0.000000000001"))

    all_fund_weights_are_fully_identified_equity = (
        combined.status == ResultStatus.AVAILABLE
        and not combined.excluded_positions
        and all(
            sum(
                (position.holding_weight_pct for position in snapshot.positions),
                Decimal("0"),
            )
            == _ONE_HUNDRED
            for snapshot in snapshots
        )
    )
    effective_count = (
        (Decimal("1") / hhi_exact).quantize(Decimal("0.000001"))
        if all_fund_weights_are_fully_identified_equity and hhi_exact > 0
        else None
    )

    warnings = list(combined.warnings)
    if combined.status == ResultStatus.QUALIFIED:
        warnings.append(
            "Concentration values use identified stocks only; aggregate or "
            "unclassified exposure is excluded and reported separately."
        )
    if sum(exact_weights, Decimal("0")) > Decimal("1"):
        warnings.append(
            "Identified equity exposure exceeds 100% of total investment; this "
            "may reflect leveraged or offsetting positions and affects conventional "
            "HHI interpretation."
        )

    return ConcentrationResult(
        status=combined.status,
        denominator_description=denominator,
        top_5_stock_concentration_pct=top_5,
        top_10_stock_concentration_pct=top_10,
        herfindahl_hirschman_index=hhi,
        effective_number_of_holdings=effective_count,
        unidentified_exposure_amount_inr=(
            quantize_money(unresolved_amount)
            if unresolved_amount is not None
            else None
        ),
        warnings=tuple(dict.fromkeys(warnings)),
    )
