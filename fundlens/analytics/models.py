from datetime import date
from decimal import Decimal
from enum import Enum
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)


NonEmptyString = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class AnalyticsModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class AssetClass(str, Enum):
    EQUITY = "EQUITY"
    DEBT = "DEBT"
    CASH = "CASH"
    FUND_UNIT = "FUND_UNIT"
    DERIVATIVE = "DERIVATIVE"
    OTHER = "OTHER"
    AGGREGATE = "AGGREGATE"
    UNCLASSIFIED = "UNCLASSIFIED"


class SecurityIdentifierType(str, Enum):
    ISIN = "ISIN"
    STABLE_ID = "STABLE_ID"


class ClassificationStatus(str, Enum):
    VERIFIED = "VERIFIED"
    UNVERIFIED = "UNVERIFIED"
    UNKNOWN = "UNKNOWN"


class MarketCapClassification(str, Enum):
    LARGE_CAP = "LARGE_CAP"
    MID_CAP = "MID_CAP"
    SMALL_CAP = "SMALL_CAP"
    OTHER = "OTHER"
    UNKNOWN = "UNKNOWN"


class DisclosureStatus(str, Enum):
    COMPLETE = "COMPLETE"
    PARTIAL = "PARTIAL"
    BLOCKED = "BLOCKED"


class InputReconciliationStatus(str, Enum):
    PASS = "PASS"
    FAIL = "FAIL"
    UNASSESSED = "UNASSESSED"


class AnalysisReadinessStatus(str, Enum):
    READY = "READY"
    UNASSESSED = "UNASSESSED"
    BLOCKED = "BLOCKED"


class OverallReconciliationStatus(str, Enum):
    PASS = "PASS"
    FAIL = "FAIL"
    UNASSESSED = "UNASSESSED"


class OverallReadinessStatus(str, Enum):
    READY = "READY"
    BLOCKED = "BLOCKED"


class ResultStatus(str, Enum):
    AVAILABLE = "AVAILABLE"
    QUALIFIED = "QUALIFIED"
    UNAVAILABLE = "UNAVAILABLE"


class FundAllocation(AnalyticsModel):
    fund_identifier: NonEmptyString
    investment_amount_inr: Decimal = Field(ge=0)

    @field_validator("investment_amount_inr")
    @classmethod
    def amount_must_be_finite(cls, value: Decimal) -> Decimal:
        if not value.is_finite():
            raise ValueError("investment_amount_inr must be finite.")
        return value


class PortfolioAllocation(AnalyticsModel):
    portfolio_id: NonEmptyString
    base_currency: Literal["INR"] = "INR"
    reporting_date: date
    fund_allocations: tuple[FundAllocation, ...]
    aggregate_duplicate_allocations: bool = False

    @model_validator(mode="after")
    def validate_allocations(self) -> "PortfolioAllocation":
        if not self.fund_allocations:
            raise ValueError("At least one fund allocation is required.")
        if sum(
            (allocation.investment_amount_inr for allocation in self.fund_allocations),
            Decimal("0"),
        ) <= 0:
            raise ValueError("Total investment allocation must be greater than zero.")

        fund_ids = [item.fund_identifier for item in self.fund_allocations]
        if (
            len(fund_ids) != len(set(fund_ids))
            and not self.aggregate_duplicate_allocations
        ):
            raise ValueError(
                "Duplicate fund allocations require "
                "aggregate_duplicate_allocations=True."
            )
        return self


_NEGATIVE_WEIGHT_ASSET_CLASSES = {
    AssetClass.CASH,
    AssetClass.DERIVATIVE,
    AssetClass.OTHER,
}


class Holding(AnalyticsModel):
    security_identifier: NonEmptyString | None = None
    security_identifier_type: SecurityIdentifierType | None = None
    security_name: NonEmptyString
    asset_class: AssetClass
    holding_weight_pct: Decimal
    sector: NonEmptyString | None = None
    sector_classification_status: ClassificationStatus = (
        ClassificationStatus.UNKNOWN
    )
    sector_evidence: NonEmptyString | None = None
    market_cap_classification: MarketCapClassification | None = None
    market_cap_classification_status: ClassificationStatus = (
        ClassificationStatus.UNKNOWN
    )
    market_cap_evidence: NonEmptyString | None = None

    @model_validator(mode="after")
    def validate_holding(self) -> "Holding":
        if not self.holding_weight_pct.is_finite():
            raise ValueError("holding_weight_pct must be finite.")
        if (
            self.holding_weight_pct < 0
            and self.asset_class not in _NEGATIVE_WEIGHT_ASSET_CLASSES
        ):
            raise ValueError(
                f"Negative holding weights are not permitted for "
                f"{self.asset_class.value}."
            )
        if (self.security_identifier is None) != (
            self.security_identifier_type is None
        ):
            raise ValueError(
                "security_identifier and security_identifier_type must be "
                "provided together."
            )
        if self.sector_classification_status == ClassificationStatus.VERIFIED:
            if self.sector is None or self.sector_evidence is None:
                raise ValueError(
                    "A verified sector requires a sector value and evidence."
                )
        if (
            self.market_cap_classification_status
            == ClassificationStatus.VERIFIED
            and (
                self.market_cap_classification is None
                or self.market_cap_evidence is None
            )
        ):
            raise ValueError(
                "A verified market-cap classification requires a value and evidence."
            )
        return self


class FundHoldingsSnapshot(AnalyticsModel):
    fund_identifier: NonEmptyString
    reporting_date: date
    disclosure_status: DisclosureStatus
    reconciliation_status: InputReconciliationStatus
    analysis_readiness_status: AnalysisReadinessStatus
    reported_total_weight_pct: Decimal | None = None
    reconciliation_tolerance_pct: Decimal = Field(
        default=Decimal("0.05"),
        ge=0,
    )
    positions: tuple[Holding, ...]
    notes: tuple[str, ...] = ()

    @field_validator("reported_total_weight_pct", "reconciliation_tolerance_pct")
    @classmethod
    def weights_must_be_finite(cls, value: Decimal | None):
        if value is not None and not value.is_finite():
            raise ValueError("Reported weights and tolerances must be finite.")
        return value

    @model_validator(mode="after")
    def reported_total_must_not_be_negative(self) -> "FundHoldingsSnapshot":
        if (
            self.reported_total_weight_pct is not None
            and self.reported_total_weight_pct < 0
        ):
            raise ValueError("reported_total_weight_pct cannot be negative.")
        return self


class DataQualitySummary(AnalyticsModel):
    total_allocated_investment_inr: Decimal
    total_holdings_coverage_pct: Decimal | None
    unclassified_exposure_amount_inr: Decimal | None
    missing_identifier_exposure_amount_inr: Decimal | None
    missing_sector_exposure_amount_inr: Decimal | None
    missing_market_cap_exposure_amount_inr: Decimal | None
    reconciliation_status: OverallReconciliationStatus
    readiness_status: OverallReadinessStatus
    blocking_issues: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    measurements_note: str


class UnresolvedPosition(AnalyticsModel):
    fund_identifier: str
    security_name: str
    asset_class: AssetClass
    holding_weight_pct: Decimal
    exposure_amount_inr: Decimal
    reason: str


class StockExposure(AnalyticsModel):
    security_identifier: str
    security_identifier_type: SecurityIdentifierType
    security_name: str
    reported_names: tuple[str, ...]
    combined_exposure_pct: Decimal
    exposure_amount_inr: Decimal
    number_of_funds: int
    contributing_funds: tuple[str, ...]


class CombinedStockExposureResult(AnalyticsModel):
    status: ResultStatus
    denominator_description: str
    exposures: tuple[StockExposure, ...] = ()
    excluded_positions: tuple[UnresolvedPosition, ...] = ()
    blocking_issues: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()


class ExposureAllocation(AnalyticsModel):
    category: str
    exposure_pct_of_portfolio: Decimal
    exposure_amount_inr: Decimal
    number_of_funds: int


class SectorExposureResult(AnalyticsModel):
    status: ResultStatus
    denominator_description: str
    allocations: tuple[ExposureAllocation, ...] = ()
    non_sector_exposure_amount_inr: Decimal | None
    blocking_issues: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()


class MarketCapExposureResult(AnalyticsModel):
    status: ResultStatus
    denominator_description: str
    allocations: tuple[ExposureAllocation, ...] = ()
    non_equity_exposure_amount_inr: Decimal | None
    blocking_issues: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()


class PairwiseOverlapResult(AnalyticsModel):
    fund_a_identifier: str
    fund_b_identifier: str
    reporting_date: str | None
    status: ResultStatus
    overlap_pct: Decimal | None
    fund_a_equity_weight_pct: Decimal | None
    fund_b_equity_weight_pct: Decimal | None
    common_security_count: int
    limitations: tuple[str, ...] = ()
    blocking_issues: tuple[str, ...] = ()


class ConcentrationResult(AnalyticsModel):
    status: ResultStatus
    denominator_description: str
    top_5_stock_concentration_pct: Decimal | None
    top_10_stock_concentration_pct: Decimal | None
    herfindahl_hirschman_index: Decimal | None
    effective_number_of_holdings: Decimal | None
    unidentified_exposure_amount_inr: Decimal | None
    warnings: tuple[str, ...] = ()
    blocking_issues: tuple[str, ...] = ()


class PortfolioAnalysisResult(AnalyticsModel):
    data_quality: DataQualitySummary
    combined_stock_exposure: CombinedStockExposureResult
    sector_exposure: SectorExposureResult
    market_cap_exposure: MarketCapExposureResult
    pairwise_overlaps: tuple[PairwiseOverlapResult, ...]
    concentration: ConcentrationResult
