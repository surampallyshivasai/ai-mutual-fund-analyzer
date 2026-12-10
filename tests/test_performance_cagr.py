from datetime import date, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError

from fundlens.performance import (
    CalculationStatus,
    NavObservation,
    NavOptionType,
    NavSeries,
    ReturnBasis,
    SeriesValidationStatus,
    calculate_cagr,
    validate_nav_series,
)


def make_series(
    observations: tuple[tuple[date, str], ...],
    *,
    option_type: NavOptionType = NavOptionType.GROWTH,
) -> NavSeries:
    return NavSeries(
        series_id="synthetic-scheme-growth",
        option_type=option_type,
        observations=tuple(
            NavObservation(observation_date=observed_on, nav=Decimal(nav))
            for observed_on, nav in observations
        ),
    )


def test_positive_cagr_matches_independent_two_year_calculation() -> None:
    series = make_series(
        (
            (date(2023, 1, 1), "100"),
            (date(2024, 12, 31), "121"),
        )
    )

    result = calculate_cagr(series)

    assert result.status == CalculationStatus.AVAILABLE
    assert result.elapsed_calendar_days == 730
    assert result.cagr_rate == Decimal("0.1")


def test_zero_cagr_for_unchanged_nav() -> None:
    series = make_series(
        (
            (date(2025, 1, 1), "123.45"),
            (date(2026, 1, 1), "123.45"),
        )
    )

    result = calculate_cagr(series)

    assert result.status == CalculationStatus.AVAILABLE
    assert result.cagr_rate == Decimal("0")


def test_negative_cagr_is_valid_when_ending_nav_is_lower() -> None:
    series = make_series(
        (
            (date(2025, 1, 1), "100"),
            (date(2026, 1, 1), "90"),
        )
    )

    result = calculate_cagr(series)

    assert result.status == CalculationStatus.AVAILABLE
    assert result.elapsed_calendar_days == 365
    assert result.cagr_rate == Decimal("-0.10")


def test_leap_year_uses_actual_calendar_day_count() -> None:
    series = make_series(
        (
            (date(2024, 2, 28), "1"),
            (date(2025, 2, 28), "2"),
        )
    )

    result = calculate_cagr(series)

    assert result.elapsed_calendar_days == 366
    assert result.cagr_rate == pytest.approx(Decimal("0.996215895"), abs=Decimal("1e-9"))


@pytest.mark.parametrize("nav", ["0", "-1"])
def test_non_positive_nav_is_rejected(nav: str) -> None:
    with pytest.raises(ValidationError, match="greater than zero"):
        NavObservation(
            observation_date=date(2025, 1, 1),
            nav=Decimal(nav),
        )


@pytest.mark.parametrize("nav", [Decimal("NaN"), Decimal("Infinity"), Decimal("-Infinity")])
def test_non_finite_nav_is_rejected(nav: Decimal) -> None:
    with pytest.raises(ValidationError, match="finite number"):
        NavObservation(observation_date=date(2025, 1, 1), nav=nav)


def test_invalid_observation_date_is_rejected() -> None:
    with pytest.raises(ValidationError, match="observation_date"):
        NavObservation(observation_date="2025-13-40", nav=Decimal("10"))


def test_duplicate_observation_dates_block_calculation() -> None:
    series = make_series(
        (
            (date(2025, 1, 1), "10"),
            (date(2025, 1, 1), "11"),
        )
    )

    validation = validate_nav_series(series)
    result = calculate_cagr(series)

    assert validation.status == SeriesValidationStatus.INVALID
    assert "duplicate observation dates" in validation.issues[0]
    assert result.status == CalculationStatus.INVALID
    assert result.cagr_rate is None


def test_unsorted_observations_block_calculation() -> None:
    series = make_series(
        (
            (date(2025, 2, 1), "11"),
            (date(2025, 1, 1), "10"),
        )
    )

    result = calculate_cagr(series)

    assert result.status == CalculationStatus.INVALID
    assert any("sorted by date" in issue for issue in result.issues)
    assert result.beginning_observation_date is None
    assert result.ending_observation_date is None


def test_empty_and_insufficient_series_are_invalid() -> None:
    empty = NavSeries(
        series_id="empty",
        option_type=NavOptionType.GROWTH,
        observations=(),
    )
    one_observation = make_series(((date(2025, 1, 1), "10"),))

    empty_result = calculate_cagr(empty)
    one_observation_result = calculate_cagr(one_observation)

    assert empty_result.status == CalculationStatus.INVALID
    assert "NAV series is empty." in empty_result.issues
    assert one_observation_result.status == CalculationStatus.INVALID
    assert any(
        "two distinct NAV observation dates" in issue
        for issue in one_observation_result.issues
    )


def test_expected_missing_observations_are_reported_without_imputation() -> None:
    start = date(2025, 1, 1)
    missing = start + timedelta(days=30)
    end = start + timedelta(days=60)
    series = make_series(((start, "100"), (end, "110")))

    result = calculate_cagr(
        series,
        expected_observation_dates=(start, missing, end),
    )

    assert result.status == CalculationStatus.AVAILABLE
    assert result.validation.status == SeriesValidationStatus.VALID_WITH_GAPS
    assert result.validation.missing_expected_dates == (missing,)
    assert "no values were interpolated or replaced with zero" in result.warnings[0]
    assert result.beginning_observation_date == start
    assert result.ending_observation_date == end


def test_actual_endpoint_dates_are_preserved() -> None:
    start = date(2025, 1, 2)
    end = date(2026, 1, 4)
    series = make_series(((start, "100"), (end, "110")))

    result = calculate_cagr(series)

    assert result.beginning_observation_date == start
    assert result.ending_observation_date == end
    assert result.elapsed_calendar_days == (end - start).days


def test_repeated_calculations_are_reproducible() -> None:
    series = make_series(
        (
            (date(2023, 1, 1), "100"),
            (date(2024, 12, 31), "117.25"),
        )
    )

    assert calculate_cagr(series) == calculate_cagr(series)


def test_cagr_keeps_decimal_precision_without_presentation_rounding() -> None:
    series = make_series(
        (
            (date(2025, 1, 1), "100"),
            (date(2026, 1, 1), "100.123456789"),
        )
    )

    result = calculate_cagr(series)

    assert result.cagr_rate == Decimal("0.00123456789")


def test_idcw_nav_is_labeled_nav_only_and_adjusted_return_is_unsupported() -> None:
    series = make_series(
        (
            (date(2025, 1, 1), "100"),
            (date(2026, 1, 1), "90"),
        ),
        option_type=NavOptionType.IDCW,
    )

    nav_only_result = calculate_cagr(series)
    adjusted_result = calculate_cagr(
        series,
        return_basis=ReturnBasis.DISTRIBUTION_ADJUSTED_TOTAL_RETURN,
    )

    assert nav_only_result.status == CalculationStatus.AVAILABLE
    assert nav_only_result.return_basis == ReturnBasis.NAV_ONLY
    assert any("excludes distributions" in warning for warning in nav_only_result.warnings)
    assert adjusted_result.status == CalculationStatus.UNSUPPORTED
    assert adjusted_result.cagr_rate is None
    assert any("reinvestment data" in issue for issue in adjusted_result.issues)


def test_non_finite_cagr_calculation_is_reported_as_invalid() -> None:
    series = make_series(
        (
            (date(2025, 1, 1), "1"),
            (date(2025, 1, 2), "1e999999"),
        )
    )

    result = calculate_cagr(series)

    assert result.status == CalculationStatus.INVALID
    assert result.cagr_rate is None
    assert result.issues
