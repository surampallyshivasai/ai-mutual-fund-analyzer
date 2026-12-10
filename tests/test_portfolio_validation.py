from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError

from fundlens.analytics import (
    AnalysisReadinessStatus,
    AssetClass,
    DisclosureStatus,
    FundAllocation,
    FundHoldingsSnapshot,
    Holding,
    InputReconciliationStatus,
    PortfolioAllocation,
    SecurityIdentifierType,
    calculate_combined_stock_exposure,
    validate_portfolio,
)
from fundlens.analytics.models import OverallReadinessStatus, ResultStatus


REPORTING_DATE = date(2026, 9, 30)


def make_portfolio(*funds: tuple[str, str]) -> PortfolioAllocation:
    return PortfolioAllocation(
        portfolio_id="synthetic-validation",
        reporting_date=REPORTING_DATE,
        fund_allocations=tuple(
            FundAllocation(
                fund_identifier=fund_id,
                investment_amount_inr=Decimal(amount),
            )
            for fund_id, amount in funds
        ),
    )


def equity(weight: str, identifier: str | None = "INE000000001") -> Holding:
    return Holding(
        security_identifier=identifier,
        security_identifier_type=(
            SecurityIdentifierType.ISIN if identifier else None
        ),
        security_name="Synthetic equity",
        asset_class=AssetClass.EQUITY,
        holding_weight_pct=Decimal(weight),
    )


def cash(weight: str) -> Holding:
    return Holding(
        security_name="Cash",
        asset_class=AssetClass.CASH,
        holding_weight_pct=Decimal(weight),
    )


def ready_snapshot(
    fund_id: str,
    *positions: Holding,
    disclosure_status: DisclosureStatus = DisclosureStatus.COMPLETE,
    reconciliation_status: InputReconciliationStatus = InputReconciliationStatus.PASS,
    readiness_status: AnalysisReadinessStatus = AnalysisReadinessStatus.READY,
    reported_total: str | None = "100",
    reporting_date: date = REPORTING_DATE,
) -> FundHoldingsSnapshot:
    return FundHoldingsSnapshot(
        fund_identifier=fund_id,
        reporting_date=reporting_date,
        disclosure_status=disclosure_status,
        reconciliation_status=reconciliation_status,
        analysis_readiness_status=readiness_status,
        reported_total_weight_pct=(
            Decimal(reported_total) if reported_total is not None else None
        ),
        positions=positions,
    )


def test_negative_allocation_and_zero_total_are_rejected() -> None:
    with pytest.raises(ValidationError, match="greater_than_equal"):
        FundAllocation(
            fund_identifier="A",
            investment_amount_inr=Decimal("-1"),
        )
    with pytest.raises(ValidationError, match="greater than zero"):
        make_portfolio(("A", "0"))


def test_duplicate_allocations_require_explicit_aggregation() -> None:
    with pytest.raises(ValidationError, match="aggregate_duplicate_allocations"):
        make_portfolio(("A", "10"), ("A", "20"))

    aggregated = PortfolioAllocation(
        portfolio_id="synthetic",
        reporting_date=REPORTING_DATE,
        aggregate_duplicate_allocations=True,
        fund_allocations=(
            FundAllocation(
                fund_identifier="A",
                investment_amount_inr=Decimal("10"),
            ),
            FundAllocation(
                fund_identifier="A",
                investment_amount_inr=Decimal("20"),
            ),
        ),
    )
    assert validate_portfolio(aggregated, []).readiness_status == OverallReadinessStatus.BLOCKED
    assert validate_portfolio(aggregated, []).total_allocated_investment_inr == Decimal(
        "30.00"
    )


def test_missing_reporting_dates_and_invalid_negative_weights_are_rejected() -> None:
    with pytest.raises(ValidationError, match="reporting_date"):
        PortfolioAllocation(
            portfolio_id="synthetic",
            fund_allocations=(
                FundAllocation(
                    fund_identifier="A",
                    investment_amount_inr=Decimal("100"),
                ),
            ),
        )
    with pytest.raises(ValidationError, match="Negative holding weights"):
        equity("-1")
    assert cash("-1").holding_weight_pct == Decimal("-1")


def test_partial_or_blocked_snapshots_cannot_enter_analytics() -> None:
    allocation = make_portfolio(("A", "100000"))
    partial = ready_snapshot(
        "A",
        equity("40"),
        cash("60"),
        disclosure_status=DisclosureStatus.PARTIAL,
        readiness_status=AnalysisReadinessStatus.BLOCKED,
    )

    quality = validate_portfolio(allocation, [partial])
    exposure = calculate_combined_stock_exposure(allocation, [partial])

    assert quality.readiness_status == OverallReadinessStatus.BLOCKED
    assert any("not COMPLETE" in issue for issue in quality.blocking_issues)
    assert any("not READY" in issue for issue in quality.blocking_issues)
    assert exposure.status == ResultStatus.UNAVAILABLE
    assert not exposure.exposures


def test_reconciliation_failure_and_missing_reported_total_block_readiness() -> None:
    allocation = make_portfolio(("A", "100000"))
    failed = ready_snapshot(
        "A",
        equity("80"),
        cash("20"),
        reported_total="99",
    )
    unassessed = ready_snapshot(
        "A",
        equity("80"),
        cash("20"),
        reconciliation_status=InputReconciliationStatus.UNASSESSED,
        reported_total=None,
    )

    failed_quality = validate_portfolio(allocation, [failed])
    unassessed_quality = validate_portfolio(allocation, [unassessed])

    assert failed_quality.readiness_status == OverallReadinessStatus.BLOCKED
    assert failed_quality.reconciliation_status.value == "FAIL"
    assert any("exceeding tolerance" in issue for issue in failed_quality.blocking_issues)
    assert unassessed_quality.readiness_status == OverallReadinessStatus.BLOCKED
    assert unassessed_quality.total_holdings_coverage_pct is None
    assert unassessed_quality.reconciliation_status.value == "UNASSESSED"


def test_unsynchronized_dates_and_missing_snapshots_block_readiness() -> None:
    allocation = make_portfolio(("A", "100000"))
    outdated = ready_snapshot(
        "A",
        equity("100"),
        reporting_date=date(2026, 8, 31),
    )

    date_quality = validate_portfolio(allocation, [outdated])
    missing_quality = validate_portfolio(allocation, [])

    assert date_quality.readiness_status == OverallReadinessStatus.BLOCKED
    assert any("does not match portfolio date" in issue for issue in date_quality.blocking_issues)
    assert missing_quality.readiness_status == OverallReadinessStatus.BLOCKED
    assert missing_quality.total_holdings_coverage_pct is None
    assert any("Missing holdings snapshot" in issue for issue in missing_quality.blocking_issues)


def test_empty_holdings_snapshot_is_blocked_even_if_marked_ready() -> None:
    allocation = make_portfolio(("A", "100000"))
    empty_snapshot = ready_snapshot("A")

    quality = validate_portfolio(allocation, [empty_snapshot])

    assert quality.readiness_status == OverallReadinessStatus.BLOCKED
    assert any("has no positions" in issue for issue in quality.blocking_issues)


def test_nonempty_all_zero_positions_cannot_pass_readiness() -> None:
    allocation = make_portfolio(("A", "100000"))
    zero_snapshot = ready_snapshot(
        "A",
        equity("0"),
        reported_total="100",
    )

    quality = validate_portfolio(allocation, [zero_snapshot])

    assert quality.readiness_status == OverallReadinessStatus.BLOCKED
    assert quality.total_holdings_coverage_pct == Decimal("0.000000")
    assert any("100%" in issue for issue in quality.blocking_issues)


def test_reported_zero_total_cannot_pass_complete_snapshot() -> None:
    allocation = make_portfolio(("A", "100000"))
    zero_snapshot = ready_snapshot(
        "A",
        equity("0"),
        reported_total="0",
    )

    quality = validate_portfolio(allocation, [zero_snapshot])

    assert quality.readiness_status == OverallReadinessStatus.BLOCKED
    assert any("reported total 0%" in issue for issue in quality.blocking_issues)


def test_self_consistent_partial_total_cannot_be_marked_complete() -> None:
    allocation = make_portfolio(("A", "100000"))
    partial_snapshot = ready_snapshot(
        "A",
        equity("40"),
        reported_total="40",
    )

    quality = validate_portfolio(allocation, [partial_snapshot])

    assert quality.readiness_status == OverallReadinessStatus.BLOCKED
    assert any("40%" in issue and "100%" in issue for issue in quality.blocking_issues)


def test_complete_snapshot_must_reconcile_to_100_percent_nav() -> None:
    allocation = make_portfolio(("A", "100000"))
    complete_snapshot = ready_snapshot(
        "A",
        equity("70"),
        cash("30"),
    )

    quality = validate_portfolio(allocation, [complete_snapshot])

    assert quality.readiness_status == OverallReadinessStatus.READY
    assert quality.reconciliation_status.value == "PASS"
    assert quality.total_holdings_coverage_pct == Decimal("100.000000")


def test_nav_reconciliation_within_tolerance_is_accepted() -> None:
    allocation = make_portfolio(("A", "100000"))
    within_tolerance = ready_snapshot(
        "A",
        equity("99.96"),
        reported_total="100",
    )

    quality = validate_portfolio(allocation, [within_tolerance])

    assert quality.readiness_status == OverallReadinessStatus.READY
    assert quality.reconciliation_status.value == "PASS"
    assert quality.total_holdings_coverage_pct == Decimal("99.960000")


def test_nav_reconciliation_outside_tolerance_is_blocked() -> None:
    allocation = make_portfolio(("A", "100000"))
    outside_tolerance = ready_snapshot(
        "A",
        equity("99.94"),
        reported_total="100",
    )

    quality = validate_portfolio(allocation, [outside_tolerance])

    assert quality.readiness_status == OverallReadinessStatus.BLOCKED
    assert quality.reconciliation_status.value == "FAIL"
    assert any("100%" in issue for issue in quality.blocking_issues)


def test_legitimate_negative_cash_balance_still_reconciles() -> None:
    allocation = make_portfolio(("A", "100000"))
    leveraged_snapshot = ready_snapshot(
        "A",
        equity("105"),
        cash("-5"),
    )

    quality = validate_portfolio(allocation, [leveraged_snapshot])

    assert quality.readiness_status == OverallReadinessStatus.READY
    assert quality.reconciliation_status.value == "PASS"
    assert quality.total_holdings_coverage_pct == Decimal("100.000000")


def test_missing_identifier_is_measured_but_blocks_stock_exposure() -> None:
    allocation = make_portfolio(("A", "100000"))
    holdings = [ready_snapshot("A", equity("40", None), cash("60"))]

    quality = validate_portfolio(allocation, holdings)
    exposure = calculate_combined_stock_exposure(allocation, holdings)

    assert quality.readiness_status == OverallReadinessStatus.READY
    assert quality.missing_identifier_exposure_amount_inr == Decimal("40000.00")
    assert quality.missing_sector_exposure_amount_inr == Decimal("40000.00")
    assert quality.missing_market_cap_exposure_amount_inr == Decimal("40000.00")
    assert exposure.status == ResultStatus.UNAVAILABLE
    assert any("stable security identifier" in issue for issue in exposure.blocking_issues)


def test_unclassified_positions_remain_explicit_in_quality_summary() -> None:
    aggregate = Holding(
        security_name="Unclassified disclosure",
        asset_class=AssetClass.UNCLASSIFIED,
        holding_weight_pct=Decimal("25"),
    )
    allocation = make_portfolio(("A", "200000"))
    holdings = [
        ready_snapshot(
            "A",
            equity("50"),
            aggregate,
            cash("25"),
        )
    ]

    quality = validate_portfolio(allocation, holdings)
    assert quality.unclassified_exposure_amount_inr == Decimal("50000.00")
    assert quality.measurements_note
    assert any("does not establish disclosure completeness" in warning for warning in quality.warnings)
