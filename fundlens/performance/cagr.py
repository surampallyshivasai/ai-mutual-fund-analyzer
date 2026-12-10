from datetime import date
from decimal import Decimal, DecimalException, localcontext
from typing import Sequence

from .models import (
    CalculationStatus,
    CagrResult,
    NavOptionType,
    NavSeries,
    ReturnBasis,
    SeriesValidationResult,
    SeriesValidationStatus,
)
from .validation import validate_nav_series


_DAYS_PER_CAGR_YEAR = Decimal("365")
_DECIMAL_PRECISION = 34


def _result(
    series: NavSeries,
    *,
    status: CalculationStatus,
    return_basis: ReturnBasis,
    validation: SeriesValidationResult,
    cagr_rate: Decimal | None = None,
    beginning_nav: Decimal | None = None,
    beginning_date: date | None = None,
    ending_nav: Decimal | None = None,
    ending_date: date | None = None,
    elapsed_days: int | None = None,
    issues: tuple[str, ...] = (),
    warnings: tuple[str, ...] = (),
) -> CagrResult:
    return CagrResult(
        series_id=series.series_id,
        status=status,
        option_type=series.option_type,
        return_basis=return_basis,
        cagr_rate=cagr_rate,
        beginning_nav=beginning_nav,
        beginning_observation_date=beginning_date,
        ending_nav=ending_nav,
        ending_observation_date=ending_date,
        elapsed_calendar_days=elapsed_days,
        validation=validation,
        issues=issues,
        warnings=warnings,
    )


def calculate_cagr(
    series: NavSeries,
    *,
    return_basis: ReturnBasis = ReturnBasis.NAV_ONLY,
    expected_observation_dates: Sequence[date] | None = None,
) -> CagrResult:
    """Calculate endpoint NAV CAGR using actual elapsed calendar days.

    The result is a decimal rate (for example, -0.10 means -10%). IDCW NAV
    results are NAV-only changes and do not include distributions.
    """
    validation = validate_nav_series(
        series,
        expected_observation_dates=expected_observation_dates,
    )
    if validation.status == SeriesValidationStatus.INVALID:
        return _result(
            series,
            status=CalculationStatus.INVALID,
            return_basis=return_basis,
            validation=validation,
            issues=validation.issues,
            warnings=validation.warnings,
        )

    beginning = series.observations[0]
    ending = series.observations[-1]
    elapsed_days = (ending.observation_date - beginning.observation_date).days
    common_result = {
        "beginning_nav": beginning.nav,
        "beginning_date": beginning.observation_date,
        "ending_nav": ending.nav,
        "ending_date": ending.observation_date,
        "elapsed_days": elapsed_days,
    }

    if return_basis == ReturnBasis.DISTRIBUTION_ADJUSTED_TOTAL_RETURN:
        return _result(
            series,
            status=CalculationStatus.UNSUPPORTED,
            return_basis=return_basis,
            validation=validation,
            **common_result,
            issues=(
                "Distribution-adjusted total return requires distribution and "
                "reinvestment data, which this series does not contain.",
            ),
            warnings=validation.warnings,
        )
    if return_basis != ReturnBasis.NAV_ONLY:
        raise ValueError(f"Unsupported return basis: {return_basis!r}.")
    if elapsed_days <= 0:
        return _result(
            series,
            status=CalculationStatus.INVALID,
            return_basis=return_basis,
            validation=validation,
            **common_result,
            issues=("Ending NAV date must be later than beginning NAV date.",),
            warnings=validation.warnings,
        )

    try:
        with localcontext() as context:
            context.prec = _DECIMAL_PRECISION
            nav_ratio = ending.nav / beginning.nav
            annualization_exponent = (
                _DAYS_PER_CAGR_YEAR / Decimal(elapsed_days)
            )
            cagr_rate = nav_ratio**annualization_exponent - Decimal("1")
    except (DecimalException, OverflowError) as exc:
        return _result(
            series,
            status=CalculationStatus.INVALID,
            return_basis=return_basis,
            validation=validation,
            **common_result,
            issues=(f"CAGR calculation failed: {exc}",),
            warnings=validation.warnings,
        )

    if not cagr_rate.is_finite():
        return _result(
            series,
            status=CalculationStatus.INVALID,
            return_basis=return_basis,
            validation=validation,
            **common_result,
            issues=("CAGR calculation produced a non-finite result.",),
            warnings=validation.warnings,
        )

    warnings = list(validation.warnings)
    if series.option_type == NavOptionType.IDCW:
        warnings.append(
            "Raw IDCW NAV CAGR is NAV change only; it excludes distributions "
            "and is not a total return."
        )

    return _result(
        series,
        status=CalculationStatus.AVAILABLE,
        return_basis=return_basis,
        validation=validation,
        **common_result,
        cagr_rate=cagr_rate,
        warnings=tuple(warnings),
    )
