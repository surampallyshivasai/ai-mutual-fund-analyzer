from collections import Counter
from datetime import date, datetime
from typing import Sequence

from .models import (
    NavSeries,
    SeriesValidationResult,
    SeriesValidationStatus,
)


def validate_nav_series(
    series: NavSeries,
    *,
    expected_observation_dates: Sequence[date] | None = None,
) -> SeriesValidationResult:
    """Validate observation ordering and report gaps against an optional calendar."""
    observations = series.observations
    dates = tuple(item.observation_date for item in observations)
    issues: list[str] = []
    warnings: list[str] = []

    if not dates:
        issues.append("NAV series is empty.")
        beginning_date = None
        ending_date = None
    else:
        beginning_date = min(dates)
        ending_date = max(dates)

    duplicate_dates = sorted(
        observation_date
        for observation_date, count in Counter(dates).items()
        if count > 1
    )
    if duplicate_dates:
        formatted_dates = ", ".join(item.isoformat() for item in duplicate_dates)
        issues.append(f"NAV series has duplicate observation dates: {formatted_dates}.")
    if dates != tuple(sorted(dates)):
        issues.append("NAV observations must be sorted by date in ascending order.")
    if len(set(dates)) < 2:
        issues.append("At least two distinct NAV observation dates are required.")

    missing_expected_dates: tuple[date, ...] | None
    if expected_observation_dates is None:
        missing_expected_dates = None
        warnings.append(
            "No expected observation calendar was supplied; date gaps were not assessed."
        )
    else:
        expected_dates = tuple(expected_observation_dates)
        invalid_expected_dates = any(
            not isinstance(item, date) or isinstance(item, datetime)
            for item in expected_dates
        )
        if invalid_expected_dates:
            issues.append("Expected observation dates must be calendar dates.")
            missing_expected_dates = None
        elif not expected_dates:
            issues.append("Expected observation calendar cannot be empty.")
            missing_expected_dates = ()
        elif expected_dates != tuple(sorted(set(expected_dates))):
            issues.append(
                "Expected observation dates must be unique and sorted in ascending order."
            )
            missing_expected_dates = None
        elif beginning_date is None or ending_date is None:
            missing_expected_dates = ()
        else:
            observed_dates = set(dates)
            missing_expected_dates = tuple(
                item
                for item in expected_dates
                if beginning_date <= item <= ending_date
                and item not in observed_dates
            )
            if missing_expected_dates:
                warnings.append(
                    "Expected NAV observations are missing; no values were "
                    "interpolated or replaced with zero."
                )

    if issues:
        status = SeriesValidationStatus.INVALID
    elif missing_expected_dates:
        status = SeriesValidationStatus.VALID_WITH_GAPS
    else:
        status = SeriesValidationStatus.VALID

    return SeriesValidationResult(
        status=status,
        observation_count=len(observations),
        beginning_observation_date=beginning_date,
        ending_observation_date=ending_date,
        missing_expected_dates=missing_expected_dates,
        issues=tuple(issues),
        warnings=tuple(warnings),
    )
