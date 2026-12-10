from datetime import date
from decimal import Decimal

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
    calculate_pairwise_overlap,
)
from fundlens.analytics.models import ResultStatus


REPORTING_DATE = date(2026, 9, 30)


def portfolio() -> PortfolioAllocation:
    return PortfolioAllocation(
        portfolio_id="synthetic-overlap",
        reporting_date=REPORTING_DATE,
        fund_allocations=(
            FundAllocation(
                fund_identifier="A",
                investment_amount_inr=Decimal("100000"),
            ),
            FundAllocation(
                fund_identifier="B",
                investment_amount_inr=Decimal("100000"),
            ),
        ),
    )


def equity(name: str, identifier: str | None, weight: str) -> Holding:
    return Holding(
        security_identifier=identifier,
        security_identifier_type=(
            SecurityIdentifierType.ISIN if identifier else None
        ),
        security_name=name,
        asset_class=AssetClass.EQUITY,
        holding_weight_pct=Decimal(weight),
    )


def cash(weight: str) -> Holding:
    return Holding(
        security_name="Cash",
        asset_class=AssetClass.CASH,
        holding_weight_pct=Decimal(weight),
    )


def snapshot(
    fund_id: str,
    positions: tuple[Holding, ...],
    *,
    status: DisclosureStatus = DisclosureStatus.COMPLETE,
    reporting_date: date = REPORTING_DATE,
) -> FundHoldingsSnapshot:
    return FundHoldingsSnapshot(
        fund_identifier=fund_id,
        reporting_date=reporting_date,
        disclosure_status=status,
        reconciliation_status=InputReconciliationStatus.PASS,
        analysis_readiness_status=(
            AnalysisReadinessStatus.READY
            if status == DisclosureStatus.COMPLETE
            else AnalysisReadinessStatus.BLOCKED
        ),
        reported_total_weight_pct=Decimal("100"),
        positions=positions,
    )


def test_overlap_aggregates_duplicates_and_uses_nav_weights() -> None:
    result = calculate_pairwise_overlap(
        portfolio(),
        (
            snapshot(
                "A",
                (
                    equity("Example One", "INE000000001", "20"),
                    equity("Example One duplicate row", "INE000000001", "5"),
                    equity("Example Two", "INE000000002", "20"),
                    cash("55"),
                ),
            ),
            snapshot(
                "B",
                (
                    equity("Example One", "INE000000001", "10"),
                    equity("Example Three", "INE000000003", "15"),
                    cash("75"),
                ),
            ),
        ),
        "A",
        "B",
    )

    assert result.status == ResultStatus.AVAILABLE
    assert result.overlap_pct == Decimal("10.000000")
    assert result.fund_a_equity_weight_pct == Decimal("45.000000")
    assert result.fund_b_equity_weight_pct == Decimal("25.000000")
    assert result.common_security_count == 1


def test_overlap_boundaries_are_zero_and_one_hundred_percent() -> None:
    same_holding = calculate_pairwise_overlap(
        portfolio(),
        (
            snapshot("A", (equity("Example One", "INE000000001", "100"),)),
            snapshot("B", (equity("Example One", "INE000000001", "100"),)),
        ),
        "A",
        "B",
    )
    disjoint_holdings = calculate_pairwise_overlap(
        portfolio(),
        (
            snapshot("A", (equity("Example One", "INE000000001", "100"),)),
            snapshot("B", (equity("Example Two", "INE000000002", "100"),)),
        ),
        "A",
        "B",
    )

    assert same_holding.overlap_pct == Decimal("100.000000")
    assert disjoint_holdings.overlap_pct == Decimal("0.000000")
    assert 0 <= same_holding.overlap_pct <= 100
    assert 0 <= disjoint_holdings.overlap_pct <= 100


def test_non_equity_positions_do_not_contribute_to_overlap() -> None:
    debt = Holding(
        security_name="Debt security",
        asset_class=AssetClass.DEBT,
        holding_weight_pct=Decimal("50"),
    )
    result = calculate_pairwise_overlap(
        portfolio(),
        (
            snapshot(
                "A",
                (equity("Example One", "INE000000001", "50"), cash("50")),
            ),
            snapshot(
                "B",
                (equity("Example One", "INE000000001", "50"), debt),
            ),
        ),
        "A",
        "B",
    )

    assert result.status == ResultStatus.AVAILABLE
    assert result.overlap_pct == Decimal("50.000000")


def test_partial_or_unmatched_equity_disclosure_makes_overlap_unavailable() -> None:
    partial_result = calculate_pairwise_overlap(
        portfolio(),
        (
            snapshot(
                "A",
                (equity("Example One", "INE000000001", "50"), cash("50")),
                status=DisclosureStatus.PARTIAL,
            ),
            snapshot(
                "B",
                (equity("Example One", "INE000000001", "50"), cash("50")),
            ),
        ),
        "A",
        "B",
    )
    missing_identifier_result = calculate_pairwise_overlap(
        portfolio(),
        (
            snapshot("A", (equity("Example One", None, "50"), cash("50"))),
            snapshot(
                "B",
                (equity("Example One", "INE000000001", "50"), cash("50")),
            ),
        ),
        "A",
        "B",
    )

    assert partial_result.status == ResultStatus.UNAVAILABLE
    assert partial_result.overlap_pct is None
    assert missing_identifier_result.status == ResultStatus.UNAVAILABLE
    assert missing_identifier_result.overlap_pct is None
    assert any("without a stable identifier" in reason for reason in missing_identifier_result.blocking_issues)


def test_incompatible_reporting_dates_make_overlap_unavailable() -> None:
    result = calculate_pairwise_overlap(
        portfolio(),
        (
            snapshot(
                "A",
                (equity("Example One", "INE000000001", "50"), cash("50")),
            ),
            snapshot(
                "B",
                (equity("Example One", "INE000000001", "50"), cash("50")),
                reporting_date=date(2026, 8, 31),
            ),
        ),
        "A",
        "B",
    )

    assert result.status == ResultStatus.UNAVAILABLE
    assert result.overlap_pct is None
    assert any("does not match portfolio date" in reason for reason in result.blocking_issues)


def test_aggregate_positions_make_overlap_unavailable() -> None:
    aggregate = Holding(
        security_name="Aggregate equity",
        asset_class=AssetClass.AGGREGATE,
        holding_weight_pct=Decimal("20"),
    )
    result = calculate_pairwise_overlap(
        portfolio(),
        (
            snapshot(
                "A",
                (
                    equity("Example One", "INE000000001", "50"),
                    aggregate,
                    cash("30"),
                ),
            ),
            snapshot(
                "B",
                (equity("Example One", "INE000000001", "50"), cash("50")),
            ),
        ),
        "A",
        "B",
    )

    assert result.status == ResultStatus.UNAVAILABLE
    assert result.overlap_pct is None
    assert any("AGGREGATE" in reason for reason in result.blocking_issues)
