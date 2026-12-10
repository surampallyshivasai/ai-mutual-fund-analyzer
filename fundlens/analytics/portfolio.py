from itertools import combinations
from typing import Sequence

from .concentration import calculate_concentration
from .exposure import (
    calculate_combined_stock_exposure,
    calculate_market_cap_exposure,
    calculate_sector_exposure,
)
from .models import (
    FundHoldingsSnapshot,
    PairwiseOverlapResult,
    PortfolioAllocation,
    PortfolioAnalysisResult,
)
from .overlap import calculate_pairwise_overlap
from .validation import allocation_amounts_by_fund, validate_portfolio


def analyze_portfolio(
    portfolio: PortfolioAllocation,
    snapshots: Sequence[FundHoldingsSnapshot],
) -> PortfolioAnalysisResult:
    """Run deterministic analyses after applying the shared readiness gate."""
    data_quality = validate_portfolio(portfolio, snapshots)
    fund_ids = sorted(allocation_amounts_by_fund(portfolio))
    overlaps = tuple(
        calculate_pairwise_overlap(portfolio, snapshots, fund_a, fund_b)
        for fund_a, fund_b in combinations(fund_ids, 2)
    )
    return PortfolioAnalysisResult(
        data_quality=data_quality,
        combined_stock_exposure=calculate_combined_stock_exposure(
            portfolio, snapshots
        ),
        sector_exposure=calculate_sector_exposure(portfolio, snapshots),
        market_cap_exposure=calculate_market_cap_exposure(portfolio, snapshots),
        pairwise_overlaps=overlaps,
        concentration=calculate_concentration(portfolio, snapshots),
    )


def evaluate_pairwise_overlaps(
    portfolio: PortfolioAllocation,
    snapshots: Sequence[FundHoldingsSnapshot],
) -> tuple[PairwiseOverlapResult, ...]:
    """Evaluate overlap for every pair of distinct allocated funds."""
    fund_ids = sorted(allocation_amounts_by_fund(portfolio))
    return tuple(
        calculate_pairwise_overlap(portfolio, snapshots, fund_a, fund_b)
        for fund_a, fund_b in combinations(fund_ids, 2)
    )
