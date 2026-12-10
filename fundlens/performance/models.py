from datetime import date
from decimal import Decimal
from enum import Enum
from typing import Annotated

from pydantic import (
    BaseModel,
    ConfigDict,
    StringConstraints,
    field_validator,
)


NonEmptyString = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class PerformanceModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class NavOptionType(str, Enum):
    GROWTH = "GROWTH"
    IDCW = "IDCW"


class ReturnBasis(str, Enum):
    NAV_ONLY = "NAV_ONLY"
    DISTRIBUTION_ADJUSTED_TOTAL_RETURN = "DISTRIBUTION_ADJUSTED_TOTAL_RETURN"


class CalculationStatus(str, Enum):
    AVAILABLE = "AVAILABLE"
    INVALID = "INVALID"
    UNSUPPORTED = "UNSUPPORTED"


class SeriesValidationStatus(str, Enum):
    VALID = "VALID"
    VALID_WITH_GAPS = "VALID_WITH_GAPS"
    INVALID = "INVALID"


class NavObservation(PerformanceModel):
    observation_date: date
    nav: Decimal

    @field_validator("nav")
    @classmethod
    def nav_must_be_finite_and_positive(cls, value: Decimal) -> Decimal:
        if not value.is_finite():
            raise ValueError("NAV must be finite.")
        if value <= 0:
            raise ValueError("NAV must be greater than zero.")
        return value


class NavSeries(PerformanceModel):
    series_id: NonEmptyString
    option_type: NavOptionType
    observations: tuple[NavObservation, ...]


class SeriesValidationResult(PerformanceModel):
    status: SeriesValidationStatus
    observation_count: int
    beginning_observation_date: date | None
    ending_observation_date: date | None
    missing_expected_dates: tuple[date, ...] | None = None
    issues: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()


class CagrResult(PerformanceModel):
    series_id: str
    status: CalculationStatus
    option_type: NavOptionType
    return_basis: ReturnBasis
    cagr_rate: Decimal | None
    beginning_nav: Decimal | None
    beginning_observation_date: date | None
    ending_nav: Decimal | None
    ending_observation_date: date | None
    elapsed_calendar_days: int | None
    validation: SeriesValidationResult
    issues: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
