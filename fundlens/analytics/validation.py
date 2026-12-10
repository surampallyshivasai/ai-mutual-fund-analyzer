from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP
from typing import Sequence

from .models import (
    AnalysisReadinessStatus,
    AssetClass,
    ClassificationStatus,
    DataQualitySummary,
    DisclosureStatus,
    FundHoldingsSnapshot,
    InputReconciliationStatus,
    OverallReadinessStatus,
    OverallReconciliationStatus,
    PortfolioAllocation,
)


_PERCENT_QUANTUM = Decimal("0.000001")
_MONEY_QUANTUM = Decimal("0.01")
_EXPECTED_NAV_WEIGHT_PCT = Decimal("100")


def quantize_percent(value: Decimal) -> Decimal:
    return value.quantize(_PERCENT_QUANTUM, rounding=ROUND_HALF_UP)


def quantize_money(value: Decimal) -> Decimal:
    return value.quantize(_MONEY_QUANTUM, rounding=ROUND_HALF_UP)


def allocation_amounts_by_fund(
    portfolio: PortfolioAllocation,
) -> dict[str, Decimal]:
    amounts: dict[str, Decimal] = defaultdict(Decimal)
    for allocation in portfolio.fund_allocations:
        amounts[allocation.fund_identifier] += allocation.investment_amount_inr
    return dict(amounts)


def validate_portfolio(
    portfolio: PortfolioAllocation,
    snapshots: Sequence[FundHoldingsSnapshot],
    *,
    require_synchronized_dates: bool = True,
) -> DataQualitySummary:
    """Assess explicit readiness and reconcile supplied snapshots without inferring completeness."""
    allocation_amounts = allocation_amounts_by_fund(portfolio)
    total_allocated = sum(allocation_amounts.values(), Decimal("0"))
    blockers: list[str] = []
    warnings: list[str] = [
        "Holdings coverage is calculated from supplied rows; it does not establish disclosure completeness."
    ]
    if len(portfolio.fund_allocations) != len(allocation_amounts):
        warnings.append(
            "Duplicate allocations were explicitly aggregated by fund identifier."
        )
    reconciliation_failed = False
    reconciliation_unassessed = False
    observed_weighted_coverage = Decimal("0")
    missing_snapshot = False

    snapshot_counts: dict[str, int] = defaultdict(int)
    for snapshot in snapshots:
        snapshot_counts[snapshot.fund_identifier] += 1
    duplicate_snapshot_ids = sorted(
        fund_id for fund_id, count in snapshot_counts.items() if count > 1
    )
    if duplicate_snapshot_ids:
        blockers.append(
            "Multiple holdings snapshots were supplied for fund(s): "
            + ", ".join(duplicate_snapshot_ids)
            + "."
        )

    unallocated_snapshots = sorted(set(snapshot_counts) - set(allocation_amounts))
    if unallocated_snapshots:
        blockers.append(
            "Holdings snapshots have no matching portfolio allocation for fund(s): "
            + ", ".join(unallocated_snapshots)
            + "."
        )

    unclassified_amount = Decimal("0")
    missing_identifier_amount = Decimal("0")
    missing_sector_amount = Decimal("0")
    missing_market_cap_amount = Decimal("0")
    quality_metrics_available = not duplicate_snapshot_ids

    for fund_id in sorted(allocation_amounts):
        allocation_amount = allocation_amounts[fund_id]
        matching = [item for item in snapshots if item.fund_identifier == fund_id]
        if not matching:
            missing_snapshot = True
            quality_metrics_available = False
            reconciliation_unassessed = True
            blockers.append(f"Missing holdings snapshot for fund '{fund_id}'.")
            continue
        if len(matching) != 1:
            quality_metrics_available = False
            reconciliation_unassessed = True
            continue

        snapshot = matching[0]
        if not snapshot.positions:
            blockers.append(f"Fund '{fund_id}' holdings snapshot has no positions.")
        if snapshot.disclosure_status != DisclosureStatus.COMPLETE:
            blockers.append(
                f"Fund '{fund_id}' disclosure is {snapshot.disclosure_status.value}, not COMPLETE."
            )
        if snapshot.analysis_readiness_status != AnalysisReadinessStatus.READY:
            blockers.append(
                f"Fund '{fund_id}' analysis readiness is "
                f"{snapshot.analysis_readiness_status.value}, not READY."
            )
        if snapshot.reporting_date != portfolio.reporting_date:
            message = (
                f"Fund '{fund_id}' reporting date {snapshot.reporting_date} does not "
                f"match portfolio date {portfolio.reporting_date}."
            )
            if require_synchronized_dates:
                blockers.append(message)
            else:
                warnings.append(message)

        if snapshot.reconciliation_status == InputReconciliationStatus.FAIL:
            reconciliation_failed = True
            blockers.append(f"Fund '{fund_id}' declares reconciliation FAIL.")
        elif snapshot.reconciliation_status == InputReconciliationStatus.UNASSESSED:
            reconciliation_unassessed = True
            blockers.append(f"Fund '{fund_id}' reconciliation is UNASSESSED.")

        if snapshot.reported_total_weight_pct is None:
            reconciliation_unassessed = True
            quality_metrics_available = False
            blockers.append(
                f"Fund '{fund_id}' has no reported total weight for reconciliation."
            )
        else:
            observed_total = sum(
                (position.holding_weight_pct for position in snapshot.positions),
                Decimal("0"),
            )
            difference = abs(observed_total - snapshot.reported_total_weight_pct)
            observed_weighted_coverage += (
                allocation_amount * observed_total / Decimal("100")
            )
            if snapshot.disclosure_status == DisclosureStatus.COMPLETE:
                reported_nav_difference = abs(
                    snapshot.reported_total_weight_pct - _EXPECTED_NAV_WEIGHT_PCT
                )
                if reported_nav_difference > snapshot.reconciliation_tolerance_pct:
                    reconciliation_failed = True
                    blockers.append(
                        f"Fund '{fund_id}' reported total "
                        f"{snapshot.reported_total_weight_pct}% does not reconcile "
                        f"to expected NAV 100% within tolerance "
                        f"{snapshot.reconciliation_tolerance_pct}%."
                    )

                observed_nav_difference = abs(
                    observed_total - _EXPECTED_NAV_WEIGHT_PCT
                )
                if observed_nav_difference > snapshot.reconciliation_tolerance_pct:
                    reconciliation_failed = True
                    blockers.append(
                        f"Fund '{fund_id}' holdings total {observed_total}% does "
                        f"not reconcile to expected NAV 100% within tolerance "
                        f"{snapshot.reconciliation_tolerance_pct}%."
                    )

            if difference > snapshot.reconciliation_tolerance_pct:
                reconciliation_failed = True
                blockers.append(
                    f"Fund '{fund_id}' holdings total {observed_total}% differs from "
                    f"reported {snapshot.reported_total_weight_pct}% by {difference}%, "
                    f"exceeding tolerance {snapshot.reconciliation_tolerance_pct}%."
                )

        for position in snapshot.positions:
            amount = allocation_amount * position.holding_weight_pct / Decimal("100")
            if position.asset_class in {
                AssetClass.AGGREGATE,
                AssetClass.UNCLASSIFIED,
            }:
                unclassified_amount += amount
            if (
                position.asset_class in {AssetClass.EQUITY, AssetClass.DEBT}
                and position.security_identifier is None
            ):
                missing_identifier_amount += amount
            if (
                position.asset_class == AssetClass.EQUITY
                and position.sector_classification_status
                != ClassificationStatus.VERIFIED
            ):
                missing_sector_amount += amount
            if (
                position.asset_class == AssetClass.EQUITY
                and position.market_cap_classification_status
                != ClassificationStatus.VERIFIED
            ):
                missing_market_cap_amount += amount
        warnings.extend(snapshot.notes)

    if unclassified_amount != 0:
        warnings.append(
            "Aggregate and unclassified exposure is present in supplied rows."
        )
    if missing_identifier_amount != 0:
        warnings.append(
            "Some supplied equity or debt exposure has no stable security identifier."
        )
    if missing_sector_amount != 0:
        warnings.append(
            "Some supplied equity exposure has an unknown or unverified sector."
        )
    if missing_market_cap_amount != 0:
        warnings.append(
            "Some supplied equity exposure has an unknown or unverified market cap."
        )

    if not portfolio.aggregate_duplicate_allocations and len(
        portfolio.fund_allocations
    ) != len(allocation_amounts):
        blockers.append(
            "Duplicate allocations were supplied without explicit aggregation."
        )

    if reconciliation_failed:
        reconciliation_status = OverallReconciliationStatus.FAIL
    elif reconciliation_unassessed:
        reconciliation_status = OverallReconciliationStatus.UNASSESSED
    else:
        reconciliation_status = OverallReconciliationStatus.PASS

    if quality_metrics_available and not missing_snapshot:
        coverage_pct: Decimal | None = quantize_percent(
            observed_weighted_coverage * Decimal("100") / total_allocated
        )
        unclassified_result: Decimal | None = quantize_money(unclassified_amount)
        missing_identifier_result: Decimal | None = quantize_money(
            missing_identifier_amount
        )
        missing_sector_result: Decimal | None = quantize_money(missing_sector_amount)
        missing_market_cap_result: Decimal | None = quantize_money(
            missing_market_cap_amount
        )
    else:
        coverage_pct = None
        unclassified_result = None
        missing_identifier_result = None
        missing_sector_result = None
        missing_market_cap_result = None

    unique_blockers = tuple(sorted(set(blockers)))
    unique_warnings = tuple(sorted(set(warnings)))
    return DataQualitySummary(
        total_allocated_investment_inr=quantize_money(total_allocated),
        total_holdings_coverage_pct=coverage_pct,
        unclassified_exposure_amount_inr=unclassified_result,
        missing_identifier_exposure_amount_inr=missing_identifier_result,
        missing_sector_exposure_amount_inr=missing_sector_result,
        missing_market_cap_exposure_amount_inr=missing_market_cap_result,
        reconciliation_status=reconciliation_status,
        readiness_status=(
            OverallReadinessStatus.BLOCKED
            if unique_blockers
            else OverallReadinessStatus.READY
        ),
        blocking_issues=unique_blockers,
        warnings=unique_warnings,
        measurements_note=(
            "Exposure-quality amounts describe only supplied rows. They are not "
            "proof of complete disclosure; production-style calculations require "
            "COMPLETE disclosure, explicit READY status, PASS reconciliation, and "
            "synchronized reporting dates."
        ),
    )
