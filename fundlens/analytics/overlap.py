from collections import defaultdict
from decimal import Decimal
from typing import Sequence

from .models import (
    AssetClass,
    FundHoldingsSnapshot,
    PairwiseOverlapResult,
    PortfolioAllocation,
    ResultStatus,
)
from .validation import allocation_amounts_by_fund, quantize_percent, validate_portfolio


_ONE_HUNDRED = Decimal("100")


def calculate_pairwise_overlap(
    portfolio: PortfolioAllocation,
    snapshots: Sequence[FundHoldingsSnapshot],
    fund_a_identifier: str,
    fund_b_identifier: str,
) -> PairwiseOverlapResult:
    """Calculate equity overlap using fund-NAV percentages, not normalized equity weights."""
    date_text = portfolio.reporting_date.isoformat()
    limitations = (
        "Weights are percentages of each fund's NAV and are not renormalized to equity.",
        "Non-equity assets are excluded from the equity overlap calculation.",
        "Absence is treated as zero only after both disclosures pass completeness and readiness checks.",
    )
    if fund_a_identifier == fund_b_identifier:
        return PairwiseOverlapResult(
            fund_a_identifier=fund_a_identifier,
            fund_b_identifier=fund_b_identifier,
            reporting_date=date_text,
            status=ResultStatus.UNAVAILABLE,
            overlap_pct=None,
            fund_a_equity_weight_pct=None,
            fund_b_equity_weight_pct=None,
            common_security_count=0,
            blocking_issues=("Pairwise overlap requires two distinct funds.",),
        )

    quality = validate_portfolio(portfolio, snapshots)
    if quality.readiness_status.value != "READY":
        return PairwiseOverlapResult(
            fund_a_identifier=fund_a_identifier,
            fund_b_identifier=fund_b_identifier,
            reporting_date=date_text,
            status=ResultStatus.UNAVAILABLE,
            overlap_pct=None,
            fund_a_equity_weight_pct=None,
            fund_b_equity_weight_pct=None,
            common_security_count=0,
            limitations=limitations,
            blocking_issues=quality.blocking_issues,
        )

    allocations = allocation_amounts_by_fund(portfolio)
    if fund_a_identifier not in allocations or fund_b_identifier not in allocations:
        missing = [
            fund_id
            for fund_id in (fund_a_identifier, fund_b_identifier)
            if fund_id not in allocations
        ]
        return PairwiseOverlapResult(
            fund_a_identifier=fund_a_identifier,
            fund_b_identifier=fund_b_identifier,
            reporting_date=date_text,
            status=ResultStatus.UNAVAILABLE,
            overlap_pct=None,
            fund_a_equity_weight_pct=None,
            fund_b_equity_weight_pct=None,
            common_security_count=0,
            limitations=limitations,
            blocking_issues=(
                "No portfolio allocation exists for fund(s): "
                + ", ".join(sorted(missing))
                + ".",
            ),
        )

    by_fund = {item.fund_identifier: item for item in snapshots}
    snapshot_a = by_fund[fund_a_identifier]
    snapshot_b = by_fund[fund_b_identifier]

    positions_by_fund: list[dict[tuple[str, str], Decimal]] = []
    for snapshot in (snapshot_a, snapshot_b):
        equity_weights: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
        incomplete_reasons: list[str] = []
        for position in snapshot.positions:
            if position.asset_class in {
                AssetClass.AGGREGATE,
                AssetClass.UNCLASSIFIED,
            }:
                incomplete_reasons.append(
                    f"Fund '{snapshot.fund_identifier}' contains "
                    f"{position.asset_class.value} positions."
                )
            elif position.asset_class == AssetClass.EQUITY:
                if (
                    position.security_identifier is None
                    or position.security_identifier_type is None
                ):
                    incomplete_reasons.append(
                        f"Fund '{snapshot.fund_identifier}' has an equity position "
                        "without a stable identifier."
                    )
                else:
                    equity_weights[
                        (
                            position.security_identifier_type.value,
                            position.security_identifier,
                        )
                    ] += position.holding_weight_pct
        if incomplete_reasons:
            return PairwiseOverlapResult(
                fund_a_identifier=fund_a_identifier,
                fund_b_identifier=fund_b_identifier,
                reporting_date=date_text,
                status=ResultStatus.UNAVAILABLE,
                overlap_pct=None,
                fund_a_equity_weight_pct=None,
                fund_b_equity_weight_pct=None,
                common_security_count=0,
                limitations=limitations,
                blocking_issues=tuple(sorted(set(incomplete_reasons))),
            )
        positions_by_fund.append(dict(equity_weights))

    weights_a, weights_b = positions_by_fund
    security_ids = set(weights_a) | set(weights_b)
    overlap = sum(
        (
            min(weights_a.get(security_id, Decimal("0")), weights_b.get(security_id, Decimal("0")))
            for security_id in security_ids
        ),
        Decimal("0"),
    )
    if overlap < 0 or overlap > _ONE_HUNDRED:
        return PairwiseOverlapResult(
            fund_a_identifier=fund_a_identifier,
            fund_b_identifier=fund_b_identifier,
            reporting_date=date_text,
            status=ResultStatus.UNAVAILABLE,
            overlap_pct=None,
            fund_a_equity_weight_pct=None,
            fund_b_equity_weight_pct=None,
            common_security_count=0,
            limitations=limitations,
            blocking_issues=(
                f"Calculated overlap {overlap}% is outside the required 0-100% range.",
            ),
        )

    common_count = sum(
        1
        for security_id in security_ids
        if min(
            weights_a.get(security_id, Decimal("0")),
            weights_b.get(security_id, Decimal("0")),
        )
        > 0
    )
    return PairwiseOverlapResult(
        fund_a_identifier=fund_a_identifier,
        fund_b_identifier=fund_b_identifier,
        reporting_date=date_text,
        status=ResultStatus.AVAILABLE,
        overlap_pct=quantize_percent(overlap),
        fund_a_equity_weight_pct=quantize_percent(
            sum(weights_a.values(), Decimal("0"))
        ),
        fund_b_equity_weight_pct=quantize_percent(
            sum(weights_b.values(), Decimal("0"))
        ),
        common_security_count=common_count,
        limitations=limitations,
    )
