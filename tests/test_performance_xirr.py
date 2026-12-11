from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError

from fundlens.performance.xirr import (
    InvestorCashFlow,
    InvestorCashFlowSeries,
    TerminalValuation,
    TransactionType,
    XirrResult,
    XirrStatus,
    calculate_xirr,
)


START = date(2023, 1, 1)


def make_flow(
    transaction_id: str,
    flow_date: date | str | datetime,
    transaction_type: TransactionType,
    amount: str,
    **kwargs: object,
) -> InvestorCashFlow:
    return InvestorCashFlow(
        transaction_id=transaction_id,
        flow_date=flow_date,
        transaction_type=transaction_type,
        amount=Decimal(amount),
        **kwargs,
    )


def make_terminal(
    valuation_date: date,
    market_value: str,
    *,
    remaining_units: str = "100",
) -> TerminalValuation:
    return TerminalValuation(
        valuation_date=valuation_date,
        market_value=Decimal(market_value),
        remaining_units=Decimal(remaining_units),
    )


def make_series(
    cash_flows: tuple[InvestorCashFlow, ...],
    terminal_valuation: TerminalValuation | None = None,
) -> InvestorCashFlowSeries:
    return InvestorCashFlowSeries(
        series_id="synthetic-cash-flow-series",
        cash_flows=cash_flows,
        terminal_valuation=terminal_valuation,
    )


def assert_ten_percent(result: XirrResult) -> None:
    assert result.status == XirrStatus.AVAILABLE
    assert result.xirr_rate is not None
    assert abs(result.xirr_rate - Decimal("0.1")) < Decimal("1e-12")


def test_one_year_investment_and_terminal_value_has_ten_percent_xirr() -> None:
    series = make_series(
        (
            make_flow(
                "initial",
                START,
                TransactionType.INITIAL_INVESTMENT,
                "-10000",
            ),
        ),
        make_terminal(START + timedelta(days=365), "11000"),
    )

    result = calculate_xirr(series)

    assert_ten_percent(result)
    assert result.terminal_value_included
    assert result.external_cash_flow_count == 2
    assert result.beginning_date == START
    assert result.ending_date == START + timedelta(days=365)


def test_multiple_sip_cash_flows_match_independent_ten_percent_value() -> None:
    # At 10%, 1000 invested at years 0, 1, and 2 grows to 3641 at year 3.
    series = make_series(
        tuple(
            make_flow(
                f"sip-{year}",
                START + timedelta(days=365 * year),
                TransactionType.SIP_INVESTMENT,
                "-1000",
            )
            for year in range(3)
        ),
        make_terminal(START + timedelta(days=1095), "3641"),
    )

    assert_ten_percent(calculate_xirr(series))


def test_additional_lump_sum_is_included_in_xirr() -> None:
    # -10000 - 5000/1.1 + 17600/(1.1**2) = 0.
    series = make_series(
        (
            make_flow("initial", START, TransactionType.INITIAL_INVESTMENT, "-10000"),
            make_flow(
                "additional",
                START + timedelta(days=365),
                TransactionType.ADDITIONAL_INVESTMENT,
                "-5000",
            ),
        ),
        make_terminal(START + timedelta(days=730), "17600"),
    )

    assert_ten_percent(calculate_xirr(series))


def test_partial_redemption_is_a_positive_investor_cash_flow() -> None:
    # -10000 + 2000/1.1 + 9900/(1.1**2) = 0.
    series = make_series(
        (
            make_flow("initial", START, TransactionType.INITIAL_INVESTMENT, "-10000"),
            make_flow(
                "partial",
                START + timedelta(days=365),
                TransactionType.PARTIAL_REDEMPTION,
                "2000",
            ),
        ),
        make_terminal(START + timedelta(days=730), "9900"),
    )

    assert_ten_percent(calculate_xirr(series))


def test_full_redemption_without_terminal_value_has_ten_percent_xirr() -> None:
    series = make_series(
        (
            make_flow("initial", START, TransactionType.INITIAL_INVESTMENT, "-10000"),
            make_flow(
                "full",
                START + timedelta(days=365),
                TransactionType.FULL_REDEMPTION,
                "11000",
            ),
        )
    )

    result = calculate_xirr(series)

    assert_ten_percent(result)
    assert not result.terminal_value_included


def test_full_redemption_followed_by_new_investment_can_have_terminal_value() -> None:
    series = make_series(
        (
            make_flow("initial", START, TransactionType.INITIAL_INVESTMENT, "-10000"),
            make_flow(
                "full",
                START + timedelta(days=365),
                TransactionType.FULL_REDEMPTION,
                "11000",
            ),
            make_flow(
                "reinvest",
                START + timedelta(days=730),
                TransactionType.ADDITIONAL_INVESTMENT,
                "-5000",
            ),
        ),
        make_terminal(START + timedelta(days=1095), "5500"),
    )

    assert_ten_percent(calculate_xirr(series))


def test_same_date_transactions_are_combined_deterministically() -> None:
    terminal = make_terminal(START + timedelta(days=365), "11000")
    flows = (
        make_flow("purchase-b", START, TransactionType.ADDITIONAL_INVESTMENT, "-4000"),
        make_flow("purchase-a", START, TransactionType.INITIAL_INVESTMENT, "-6000"),
    )

    result = calculate_xirr(make_series(flows, terminal))
    reversed_result = calculate_xirr(make_series(tuple(reversed(flows)), terminal))

    assert_ten_percent(result)
    assert result == reversed_result


def test_same_date_decimal_netting_precedes_float_conversion() -> None:
    series = make_series(
        (
            make_flow(
                "large-investment",
                START,
                TransactionType.INITIAL_INVESTMENT,
                "-10000000000000000",
            ),
            make_flow(
                "offsetting-redemption",
                START,
                TransactionType.PARTIAL_REDEMPTION,
                "9999999999999999",
            ),
            make_flow(
                "final-redemption",
                START + timedelta(days=365),
                TransactionType.FULL_REDEMPTION,
                "1.1",
            ),
        )
    )

    assert_ten_percent(calculate_xirr(series))


def test_unrepresentable_net_decimal_is_rejected_before_returning_a_rate() -> None:
    series = make_series(
        (
            make_flow(
                "investment",
                START,
                TransactionType.INITIAL_INVESTMENT,
                "-10000000000000000",
            ),
            make_flow(
                "redemption",
                START + timedelta(days=365),
                TransactionType.FULL_REDEMPTION,
                "10000000000000001",
            ),
        )
    )

    result = calculate_xirr(series)

    assert result.status == XirrStatus.INVALID
    assert result.xirr_rate is None
    assert "loses Decimal precision" in result.issues[0]


def test_paid_idcw_is_a_positive_cash_flow() -> None:
    valuation_date = START + timedelta(days=365)
    series = make_series(
        (
            make_flow("initial", START, TransactionType.INITIAL_INVESTMENT, "-10000"),
            make_flow("distribution", valuation_date, TransactionType.IDCW_PAID, "500"),
        ),
        make_terminal(valuation_date, "10500"),
    )

    assert_ten_percent(calculate_xirr(series))


def test_reinvested_idcw_is_not_double_counted_as_external_receipt() -> None:
    valuation_date = START + timedelta(days=365)
    series = make_series(
        (
            make_flow("initial", START, TransactionType.INITIAL_INVESTMENT, "-10000"),
            make_flow(
                "reinvested-idcw",
                valuation_date,
                TransactionType.IDCW_REINVESTMENT,
                "0",
                reinvested_amount=Decimal("500"),
                units=Decimal("5"),
                nav_per_unit=Decimal("100"),
            ),
        ),
        make_terminal(valuation_date, "11550"),
    )

    result = calculate_xirr(series)

    assert result.status == XirrStatus.AVAILABLE
    assert abs(result.xirr_rate - Decimal("0.155")) < Decimal("1e-12")
    assert result.external_cash_flow_count == 2
    assert any("excluded as an external cash flow" in item for item in result.warnings)


def test_terminal_value_is_added_as_separate_terminal_cash_flow() -> None:
    series = make_series(
        (
            make_flow("initial", START, TransactionType.INITIAL_INVESTMENT, "-10000"),
        ),
        make_terminal(START + timedelta(days=365), "11000"),
    )

    result = calculate_xirr(series)

    assert result.terminal_value_included
    assert result.external_cash_flow_count == 2
    assert any("externally supplied" in item for item in result.warnings)


def test_full_redemption_cannot_be_double_counted_with_same_day_terminal_value() -> None:
    valuation_date = START + timedelta(days=365)

    with pytest.raises(ValidationError, match="full redemption"):
        make_series(
            (
                make_flow("initial", START, TransactionType.INITIAL_INVESTMENT, "-10000"),
                make_flow("full", valuation_date, TransactionType.FULL_REDEMPTION, "11000"),
            ),
            make_terminal(valuation_date, "11000"),
        )


def test_cash_flow_after_terminal_valuation_is_rejected() -> None:
    with pytest.raises(ValidationError, match="cannot precede"):
        make_series(
            (
                make_flow(
                    "initial",
                    START + timedelta(days=366),
                    TransactionType.INITIAL_INVESTMENT,
                    "-10000",
                ),
            ),
            make_terminal(START + timedelta(days=365), "11000"),
        )


def test_terminal_value_after_full_redemption_requires_a_later_investment() -> None:
    redemption_date = START + timedelta(days=365)

    with pytest.raises(ValidationError, match="requires a later investment"):
        make_series(
            (
                make_flow("initial", START, TransactionType.INITIAL_INVESTMENT, "-10000"),
                make_flow(
                    "full",
                    redemption_date,
                    TransactionType.FULL_REDEMPTION,
                    "11000",
                ),
            ),
            make_terminal(redemption_date + timedelta(days=1), "100"),
        )


@pytest.mark.parametrize("units", ("0", "-1"))
def test_terminal_value_rejects_non_positive_remaining_units(units: str) -> None:
    with pytest.raises(ValidationError, match="finite and positive"):
        make_terminal(START + timedelta(days=365), "11000", remaining_units=units)


def test_no_positive_cash_flow_is_invalid() -> None:
    series = make_series(
        (make_flow("initial", START, TransactionType.INITIAL_INVESTMENT, "-10000"),)
    )

    result = calculate_xirr(series)

    assert result.status == XirrStatus.INVALID
    assert "positive investor cash flow" in result.issues[0]
    assert result.xirr_rate is None


def test_no_negative_cash_flow_is_invalid() -> None:
    series = make_series(
        (
            make_flow("redemption", START, TransactionType.FULL_REDEMPTION, "10000"),
            make_flow(
                "distribution",
                START + timedelta(days=365),
                TransactionType.IDCW_PAID,
                "100",
            ),
        )
    )

    result = calculate_xirr(series)

    assert result.status == XirrStatus.INVALID
    assert "negative investor cash flow" in result.issues[0]


def test_invalid_cash_flow_date_is_rejected() -> None:
    with pytest.raises(ValidationError, match="flow_date"):
        make_flow("bad-date", "2025-02-30", TransactionType.INITIAL_INVESTMENT, "-1")

    with pytest.raises(ValidationError, match="calendar date"):
        make_flow(
            "datetime",
            datetime(2025, 1, 1),
            TransactionType.INITIAL_INVESTMENT,
            "-1",
        )


@pytest.mark.parametrize(
    "amount",
    ("0", "NaN", "Infinity", "-Infinity"),
)
def test_zero_and_non_finite_cash_flows_are_rejected(amount: str) -> None:
    with pytest.raises(ValidationError):
        make_flow("invalid", START, TransactionType.INITIAL_INVESTMENT, amount)


def test_investments_and_redemptions_enforce_investor_perspective_signs() -> None:
    with pytest.raises(ValidationError, match="must be negative"):
        make_flow("bad-investment", START, TransactionType.SIP_INVESTMENT, "100")

    with pytest.raises(ValidationError, match="must be positive"):
        make_flow("bad-redemption", START, TransactionType.PARTIAL_REDEMPTION, "-100")


def test_idcw_reinvestment_requires_zero_external_amount_and_positive_reinvestment() -> None:
    with pytest.raises(ValidationError, match="zero external cash flow"):
        make_flow(
            "counted-twice",
            START,
            TransactionType.IDCW_REINVESTMENT,
            "500",
            reinvested_amount=Decimal("500"),
        )

    with pytest.raises(ValidationError, match="requires a positive reinvested amount"):
        make_flow("missing-value", START, TransactionType.IDCW_REINVESTMENT, "0")


def test_multiple_roots_are_reported_as_ambiguous() -> None:
    # -100 + 230/(1+r) - 132/(1+r)^2 has roots 10% and 20%.
    series = make_series(
        (
            make_flow("initial", START, TransactionType.INITIAL_INVESTMENT, "-100"),
            make_flow(
                "redemption",
                START + timedelta(days=365),
                TransactionType.PARTIAL_REDEMPTION,
                "230",
            ),
            make_flow(
                "additional",
                START + timedelta(days=730),
                TransactionType.ADDITIONAL_INVESTMENT,
                "-132",
            ),
        )
    )

    result = calculate_xirr(series)

    assert result.status == XirrStatus.AMBIGUOUS
    assert result.xirr_rate is None
    assert "Multiple XIRR roots" in result.issues[0]


def test_no_root_inside_supported_rate_domain_reports_non_convergence() -> None:
    series = make_series(
        (
            make_flow("initial", START, TransactionType.INITIAL_INVESTMENT, "-1"),
            make_flow(
                "redemption",
                START + timedelta(days=365),
                TransactionType.FULL_REDEMPTION,
                "0.00000001",
            ),
        )
    )

    result = calculate_xirr(series)

    assert result.status == XirrStatus.NO_CONVERGENCE
    assert "supported return domain" in result.issues[0]


@pytest.mark.parametrize(
    ("terminal_amount", "expected_rate"),
    (
        ("0.000001", Decimal("-0.999999")),
        ("1000001", Decimal("1000000")),
    ),
)
def test_roots_at_supported_domain_boundaries_are_retained(
    terminal_amount: str,
    expected_rate: Decimal,
) -> None:
    series = make_series(
        (
            make_flow("initial", START, TransactionType.INITIAL_INVESTMENT, "-1"),
            make_flow(
                "terminal",
                START + timedelta(days=365),
                TransactionType.FULL_REDEMPTION,
                terminal_amount,
            ),
        )
    )

    result = calculate_xirr(series)

    assert result.status == XirrStatus.AVAILABLE
    assert result.xirr_rate is not None
    assert abs(result.xirr_rate - expected_rate) < Decimal("1e-6")


def test_xirr_is_reproducible_and_preserves_solver_precision() -> None:
    series = make_series(
        (
            make_flow("initial", START, TransactionType.INITIAL_INVESTMENT, "-10000"),
            make_flow(
                "redemption",
                START + timedelta(days=365),
                TransactionType.FULL_REDEMPTION,
                "11000.123456789",
            ),
        )
    )

    first = calculate_xirr(series)
    second = calculate_xirr(series)

    assert first == second
    assert first.status == XirrStatus.AVAILABLE
    assert first.xirr_rate is not None
    assert Decimal("0.100012345678") < first.xirr_rate < Decimal("0.100012345680")
