from datetime import date
from decimal import Decimal

from fundlens.analytics import (
    AnalysisReadinessStatus,
    AssetClass,
    ClassificationStatus,
    DisclosureStatus,
    FundAllocation,
    FundHoldingsSnapshot,
    Holding,
    InputReconciliationStatus,
    MarketCapClassification,
    PortfolioAllocation,
    SecurityIdentifierType,
    analyze_portfolio,
    calculate_combined_stock_exposure,
    calculate_concentration,
    calculate_market_cap_exposure,
    calculate_sector_exposure,
)
from fundlens.analytics.models import ResultStatus


REPORTING_DATE = date(2026, 9, 30)


def holding(
    name: str,
    weight: str,
    asset_class: AssetClass,
    identifier: str | None = None,
    *,
    sector: str | None = None,
    sector_status: ClassificationStatus = ClassificationStatus.UNKNOWN,
    market_cap: MarketCapClassification | None = None,
    market_cap_status: ClassificationStatus = ClassificationStatus.UNKNOWN,
) -> Holding:
    return Holding(
        security_identifier=identifier,
        security_identifier_type=(
            SecurityIdentifierType.ISIN if identifier else None
        ),
        security_name=name,
        asset_class=asset_class,
        holding_weight_pct=Decimal(weight),
        sector=sector,
        sector_classification_status=sector_status,
        sector_evidence="synthetic fixture" if sector_status == ClassificationStatus.VERIFIED else None,
        market_cap_classification=market_cap,
        market_cap_classification_status=market_cap_status,
        market_cap_evidence=(
            "synthetic fixture"
            if market_cap_status == ClassificationStatus.VERIFIED
            else None
        ),
    )


def portfolio(*allocations: tuple[str, str]) -> PortfolioAllocation:
    return PortfolioAllocation(
        portfolio_id="synthetic",
        reporting_date=REPORTING_DATE,
        fund_allocations=tuple(
            FundAllocation(
                fund_identifier=fund_id,
                investment_amount_inr=Decimal(amount),
            )
            for fund_id, amount in allocations
        ),
    )


def snapshot(fund_id: str, *positions: Holding) -> FundHoldingsSnapshot:
    return FundHoldingsSnapshot(
        fund_identifier=fund_id,
        reporting_date=REPORTING_DATE,
        disclosure_status=DisclosureStatus.COMPLETE,
        reconciliation_status=InputReconciliationStatus.PASS,
        analysis_readiness_status=AnalysisReadinessStatus.READY,
        reported_total_weight_pct=Decimal("100"),
        positions=positions,
    )


def test_combined_stock_exposure_uses_allocated_investment_denominator() -> None:
    allocation = portfolio(("A", "100000"), ("B", "300000"))
    holdings = [
        snapshot(
            "A",
            holding(
                "Example One",
                "20",
                AssetClass.EQUITY,
                "INE000000001",
                sector="Technology",
                sector_status=ClassificationStatus.VERIFIED,
                market_cap=MarketCapClassification.LARGE_CAP,
                market_cap_status=ClassificationStatus.VERIFIED,
            ),
            holding(
                "Example Two",
                "10",
                AssetClass.EQUITY,
                "INE000000002",
                sector_status=ClassificationStatus.UNKNOWN,
            ),
            holding("Cash", "70", AssetClass.CASH),
        ),
        snapshot(
            "B",
            holding(
                "Example One",
                "40",
                AssetClass.EQUITY,
                "INE000000001",
                sector="Technology",
                sector_status=ClassificationStatus.VERIFIED,
                market_cap=MarketCapClassification.LARGE_CAP,
                market_cap_status=ClassificationStatus.VERIFIED,
            ),
            holding("Cash", "60", AssetClass.CASH),
        ),
    ]

    result = calculate_combined_stock_exposure(allocation, holdings)
    by_id = {item.security_identifier: item for item in result.exposures}

    assert result.status == ResultStatus.AVAILABLE
    assert by_id["INE000000001"].exposure_amount_inr == Decimal("140000.00")
    assert by_id["INE000000001"].combined_exposure_pct == Decimal("35.000000")
    assert by_id["INE000000001"].number_of_funds == 2
    assert by_id["INE000000002"].exposure_amount_inr == Decimal("10000.00")
    assert by_id["INE000000002"].combined_exposure_pct == Decimal("2.500000")


def test_sector_and_market_cap_keep_unknown_classifications() -> None:
    allocation = portfolio(("A", "100000"), ("B", "300000"))
    holdings = [
        snapshot(
            "A",
            holding(
                "Example One",
                "20",
                AssetClass.EQUITY,
                "INE000000001",
                sector="Technology",
                sector_status=ClassificationStatus.VERIFIED,
                market_cap=MarketCapClassification.LARGE_CAP,
                market_cap_status=ClassificationStatus.VERIFIED,
            ),
            holding(
                "Example Two",
                "10",
                AssetClass.EQUITY,
                "INE000000002",
                sector_status=ClassificationStatus.UNKNOWN,
                market_cap_status=ClassificationStatus.UNKNOWN,
            ),
            holding("Cash", "70", AssetClass.CASH),
        ),
        snapshot(
            "B",
            holding(
                "Example One",
                "40",
                AssetClass.EQUITY,
                "INE000000001",
                sector="Technology",
                sector_status=ClassificationStatus.VERIFIED,
                market_cap=MarketCapClassification.LARGE_CAP,
                market_cap_status=ClassificationStatus.VERIFIED,
            ),
            holding("Cash", "60", AssetClass.CASH),
        ),
    ]

    sectors = calculate_sector_exposure(allocation, holdings)
    market_caps = calculate_market_cap_exposure(allocation, holdings)
    sector_rows = {item.category: item for item in sectors.allocations}
    market_cap_rows = {item.category: item for item in market_caps.allocations}

    assert sectors.status == ResultStatus.QUALIFIED
    assert sector_rows["Technology"].exposure_amount_inr == Decimal("140000.00")
    assert sector_rows["Technology"].exposure_pct_of_portfolio == Decimal("35.000000")
    assert sector_rows["UNKNOWN"].exposure_amount_inr == Decimal("10000.00")
    assert sectors.non_sector_exposure_amount_inr == Decimal("250000.00")

    assert market_caps.status == ResultStatus.QUALIFIED
    assert market_cap_rows["LARGE_CAP"].exposure_amount_inr == Decimal("140000.00")
    assert market_cap_rows["UNKNOWN"].exposure_amount_inr == Decimal("10000.00")
    assert market_caps.non_equity_exposure_amount_inr == Decimal("250000.00")


def test_aggregate_positions_are_retained_and_qualify_stock_results() -> None:
    allocation = portfolio(("A", "100000"))
    holdings = [
        snapshot(
            "A",
            holding("Identified Stock", "40", AssetClass.EQUITY, "INE000000001"),
            holding("Reported as aggregate", "20", AssetClass.AGGREGATE),
            holding("Cash", "40", AssetClass.CASH),
        )
    ]

    result = calculate_combined_stock_exposure(allocation, holdings)
    concentration = calculate_concentration(allocation, holdings)
    assert result.status == ResultStatus.QUALIFIED
    assert result.exposures[0].combined_exposure_pct == Decimal("40.000000")
    aggregate = next(
        item for item in result.excluded_positions if item.asset_class == AssetClass.AGGREGATE
    )
    assert aggregate.exposure_amount_inr == Decimal("20000.00")
    assert concentration.status == ResultStatus.QUALIFIED
    assert concentration.unidentified_exposure_amount_inr == Decimal("20000.00")
    assert concentration.effective_number_of_holdings is None


def test_concentration_metrics_use_total_portfolio_denominator() -> None:
    allocation = portfolio(("A", "100000"))
    holdings = [
        snapshot(
            "A",
            holding("Stock A", "50", AssetClass.EQUITY, "INE000000001"),
            holding("Stock B", "30", AssetClass.EQUITY, "INE000000002"),
            holding("Stock C", "20", AssetClass.EQUITY, "INE000000003"),
        )
    ]

    result = calculate_concentration(allocation, holdings)

    assert result.status == ResultStatus.AVAILABLE
    assert result.top_5_stock_concentration_pct == Decimal("100.000000")
    assert result.top_10_stock_concentration_pct == Decimal("100.000000")
    assert result.herfindahl_hirschman_index == Decimal("0.380000000000")
    assert result.effective_number_of_holdings == Decimal("2.631579")


def test_cent_sized_portfolio_concentration_uses_full_precision_weights() -> None:
    allocation = portfolio(("A", "0.01"))
    holdings = [
        snapshot(
            "A",
            holding("Stock A", "50", AssetClass.EQUITY, "INE000000001"),
            holding("Stock B", "50", AssetClass.EQUITY, "INE000000002"),
        )
    ]

    result = calculate_concentration(allocation, holdings)

    assert result.top_5_stock_concentration_pct == Decimal("100.000000")
    assert result.herfindahl_hirschman_index == Decimal("0.500000000000")
    assert result.effective_number_of_holdings == Decimal("2.000000")


def test_concentration_cutoffs_do_not_exceed_unleveraged_portfolio_total() -> None:
    allocation = portfolio(("A", "100000"))
    positions = tuple(
        holding(
            f"Stock {index}",
            "10" if index == 1 else "9",
            AssetClass.EQUITY,
            f"INE000000{index:03d}",
        )
        for index in range(1, 12)
    )
    holdings = [snapshot("A", *positions)]

    result = calculate_concentration(allocation, holdings)

    assert result.top_5_stock_concentration_pct == Decimal("46.000000")
    assert result.top_10_stock_concentration_pct == Decimal("91.000000")
    assert result.top_5_stock_concentration_pct <= Decimal("100")
    assert result.top_10_stock_concentration_pct <= Decimal("100")


def test_orchestrator_returns_quality_and_all_analytics() -> None:
    allocation = portfolio(("A", "100000"))
    holdings = [
        snapshot(
            "A",
            holding("Stock A", "100", AssetClass.EQUITY, "INE000000001"),
        )
    ]

    result = analyze_portfolio(allocation, holdings)

    assert result.data_quality.total_allocated_investment_inr == Decimal("100000.00")
    assert result.data_quality.total_holdings_coverage_pct == Decimal("100.000000")
    assert result.data_quality.readiness_status.value == "READY"
    assert result.combined_stock_exposure.exposures[0].exposure_amount_inr == Decimal(
        "100000.00"
    )
    assert result.pairwise_overlaps == ()
