import math
from datetime import date
from decimal import Decimal, localcontext
from typing import Callable

from .xirr_models import (
    Currency,
    InvestorCashFlow,
    InvestorCashFlowSeries,
    TerminalValuation,
    TransactionType,
    XirrResult,
    XirrSolverMethod,
    XirrStatus,
)


_MIN_RATE = -0.999999
_MAX_RATE = 1_000_000.0
_SCAN_INTERVALS = 4096
_LOG_RATE_TOLERANCE = 1e-12
_ENDPOINT_NPV_RELATIVE_TOLERANCE = 1e-10
_MAX_ITERATIONS = 200
_DAYS_PER_YEAR = 365.0


def _result(
    series: InvestorCashFlowSeries,
    *,
    status: XirrStatus,
    rate: Decimal | None = None,
    beginning_date: date | None = None,
    ending_date: date | None = None,
    external_cash_flow_count: int = 0,
    iterations: int = 0,
    issues: tuple[str, ...] = (),
    warnings: tuple[str, ...] = (),
) -> XirrResult:
    return XirrResult(
        series_id=series.series_id,
        status=status,
        xirr_rate=rate,
        currency=series.currency,
        beginning_date=beginning_date,
        ending_date=ending_date,
        external_cash_flow_count=external_cash_flow_count,
        terminal_value_included=series.terminal_valuation is not None,
        solver_method=XirrSolverMethod.LOG_RATE_BRACKET_SCAN_AND_BISECTION,
        iterations=iterations,
        issues=issues,
        warnings=warnings,
    )


def _bisect_root(
    left: float,
    right: float,
    left_value: float,
    npv_at_log_rate: Callable[[float], float],
) -> tuple[float, int] | None:
    for iteration in range(1, _MAX_ITERATIONS + 1):
        middle = (left + right) / 2.0
        middle_value = npv_at_log_rate(middle)
        if middle_value == 0.0 or right - left <= _LOG_RATE_TOLERANCE:
            return middle, iteration
        if (left_value < 0.0 and middle_value > 0.0) or (
            left_value > 0.0 and middle_value < 0.0
        ):
            right = middle
        else:
            left = middle
            left_value = middle_value
    return None


def calculate_xirr(series: InvestorCashFlowSeries) -> XirrResult:
    """Calculate cash-flow XIRR using a bounded log-rate scan and bisection.

    The solver searches rates from -99.9999% through 100,000,000%, scans 4096
    equal intervals in log(1 + rate), and bisects brackets to a 1e-12
    log-rate-width tolerance (at most 200 iterations per root). Domain
    endpoints use a 1e-10 relative NPV tolerance to account for float
    evaluation. The finite search can miss roots outside this range, tangential
    roots, or closely spaced roots that do not cross the NPV axis between scan
    points. Multiple detected roots are reported as ambiguous; no root in the
    search domain is a failure, not a zero-return fallback. Flows are netted by
    date in Decimal before conversion, and a net amount that does not
    round-trip through the float solver is rejected.
    """
    input_records: list[tuple[date, str, Decimal]] = [
        (flow.flow_date, flow.transaction_id, flow.amount)
        for flow in series.cash_flows
        if flow.amount != 0
    ]
    if series.terminal_valuation is not None:
        input_records.append(
            (
                series.terminal_valuation.valuation_date,
                "__terminal_valuation__",
                series.terminal_valuation.market_value,
            )
        )

    input_records.sort(key=lambda item: (item[0], item[1]))
    flow_count = len(input_records)
    for _, _, amount in input_records:
        try:
            converted = float(amount)
        except (OverflowError, ValueError):
            converted = math.inf
        if not math.isfinite(converted) or converted == 0.0:
            return _result(
                series,
                status=XirrStatus.INVALID,
                external_cash_flow_count=flow_count,
                issues=(
                    "A cash-flow amount is outside the finite float solver range.",
                ),
            )

    amounts_by_date: dict[date, list[Decimal]] = {}
    for flow_date, _, amount in input_records:
        amounts_by_date.setdefault(flow_date, []).append(amount)

    decimal_precision = 28
    for amounts in amounts_by_date.values():
        highest_adjusted = max(amount.adjusted() for amount in amounts)
        lowest_exponent = min(amount.as_tuple().exponent for amount in amounts)
        required_precision = (
            highest_adjusted - lowest_exponent + len(str(len(amounts))) + 2
        )
        if required_precision > 10_000:
            return _result(
                series,
                status=XirrStatus.INVALID,
                external_cash_flow_count=flow_count,
                issues=(
                    "Same-date flows exceed the supported exact Decimal aggregation precision.",
                ),
            )
        decimal_precision = max(decimal_precision, required_precision)

    with localcontext() as context:
        context.prec = decimal_precision
        records = [
            (flow_date, sum(amounts, Decimal("0")))
            for flow_date, amounts in sorted(amounts_by_date.items())
        ]
    records = [(flow_date, amount) for flow_date, amount in records if amount != 0]

    if not records:
        return _result(
            series,
            status=XirrStatus.INVALID,
            external_cash_flow_count=flow_count,
            issues=("All external cash flows net to zero on their respective dates.",),
        )

    beginning_date = records[0][0]
    ending_date = records[-1][0]
    negative_exists = any(amount < 0 for _, amount in records)
    positive_exists = any(amount > 0 for _, amount in records)
    if not negative_exists:
        return _result(
            series,
            status=XirrStatus.INVALID,
            beginning_date=beginning_date,
            ending_date=ending_date,
            external_cash_flow_count=flow_count,
            issues=("At least one negative investor cash flow is required.",),
        )
    if not positive_exists:
        return _result(
            series,
            status=XirrStatus.INVALID,
            beginning_date=beginning_date,
            ending_date=ending_date,
            external_cash_flow_count=flow_count,
            issues=("At least one positive investor cash flow is required.",),
        )

    if len(records) < 2:
        return _result(
            series,
            status=XirrStatus.INVALID,
            beginning_date=beginning_date,
            ending_date=ending_date,
            external_cash_flow_count=flow_count,
            issues=("At least two distinct external cash-flow dates are required.",),
        )

    float_amounts: list[float] = []
    for _, amount in records:
        try:
            converted = float(amount)
        except (OverflowError, ValueError):
            converted = math.inf
        if not math.isfinite(converted) or converted == 0.0:
            return _result(
                series,
                status=XirrStatus.INVALID,
                beginning_date=beginning_date,
                ending_date=ending_date,
                external_cash_flow_count=flow_count,
                issues=(
                    "A cash-flow amount is outside the finite float solver range.",
                ),
            )
        if Decimal(str(converted)) != amount:
            return _result(
                series,
                status=XirrStatus.INVALID,
                beginning_date=beginning_date,
                ending_date=ending_date,
                external_cash_flow_count=flow_count,
                issues=(
                    "A net cash flow loses Decimal precision in the float solver.",
                ),
            )
        float_amounts.append(converted)

    scale = max(abs(amount) for amount in float_amounts)
    normalized_amounts = [amount / scale for amount in float_amounts]
    if any(value == 0.0 for value in normalized_amounts):
        return _result(
            series,
            status=XirrStatus.INVALID,
            beginning_date=beginning_date,
            ending_date=ending_date,
            external_cash_flow_count=flow_count,
            issues=(
                "Cash-flow magnitudes exceed the solver's relative float precision.",
            ),
        )

    time_years = [
        (flow_date - beginning_date).days / _DAYS_PER_YEAR
        for flow_date, _ in records
    ]

    def npv_components_at_log_rate(log_rate: float) -> tuple[float, float]:
        exponents = [-years * log_rate for years in time_years]
        shift = max(exponents)
        terms = [
            amount * math.exp(exponent - shift)
            for amount, exponent in zip(normalized_amounts, exponents)
        ]
        return math.fsum(terms), math.fsum(abs(term) for term in terms)

    def npv_at_log_rate(log_rate: float) -> float:
        return npv_components_at_log_rate(log_rate)[0]

    low = math.log1p(_MIN_RATE)
    high = math.log1p(_MAX_RATE)
    scan_step = (high - low) / _SCAN_INTERVALS
    previous_x = low
    previous_value, low_scale = npv_components_at_log_rate(previous_x)
    roots: list[tuple[float, int]] = []

    if (
        low_scale > 0.0
        and abs(previous_value)
        <= _ENDPOINT_NPV_RELATIVE_TOLERANCE * low_scale
    ):
        roots.append((previous_x, 0))

    for index in range(1, _SCAN_INTERVALS + 1):
        current_x = low + index * scan_step
        current_value, _ = npv_components_at_log_rate(current_x)
        if current_value == 0.0:
            roots.append((current_x, 0))
        elif (previous_value < 0.0 < current_value) or (
            current_value < 0.0 < previous_value
        ):
            root = _bisect_root(
                previous_x,
                current_x,
                previous_value,
                npv_at_log_rate,
            )
            if root is None:
                return _result(
                    series,
                    status=XirrStatus.NO_CONVERGENCE,
                    beginning_date=beginning_date,
                    ending_date=ending_date,
                    external_cash_flow_count=flow_count,
                    issues=("Bisection did not converge within the iteration limit.",),
                )
            roots.append(root)
        previous_x = current_x
        previous_value = current_value

    high_value, high_scale = npv_components_at_log_rate(high)
    if (
        high_scale > 0.0
        and abs(high_value)
        <= _ENDPOINT_NPV_RELATIVE_TOLERANCE * high_scale
    ):
        roots.append((high, 0))

    unique_roots: list[tuple[float, int]] = []
    for root in sorted(roots):
        if not unique_roots or abs(root[0] - unique_roots[-1][0]) > (
            _LOG_RATE_TOLERANCE * 8
        ):
            unique_roots.append(root)

    if not unique_roots:
        return _result(
            series,
            status=XirrStatus.NO_CONVERGENCE,
            beginning_date=beginning_date,
            ending_date=ending_date,
            external_cash_flow_count=flow_count,
            issues=(
                "No XIRR root was found within the supported return domain.",
            ),
        )
    if len(unique_roots) > 1:
        return _result(
            series,
            status=XirrStatus.AMBIGUOUS,
            beginning_date=beginning_date,
            ending_date=ending_date,
            external_cash_flow_count=flow_count,
            iterations=sum(iterations for _, iterations in unique_roots),
            issues=(
                f"Multiple XIRR roots ({len(unique_roots)}) were detected; "
                "a single rate cannot be selected safely.",
            ),
        )

    root_log_rate, iterations = unique_roots[0]
    rate_float = math.expm1(root_log_rate)
    if not math.isfinite(rate_float) or rate_float <= -1.0:
        return _result(
            series,
            status=XirrStatus.NO_CONVERGENCE,
            beginning_date=beginning_date,
            ending_date=ending_date,
            external_cash_flow_count=flow_count,
            iterations=iterations,
            issues=("The solved XIRR is not finite within the supported domain.",),
        )
    rate = Decimal(str(rate_float))

    warnings = []
    if series.terminal_valuation is not None:
        warnings.append(
            "Terminal value is externally supplied; unit-level reconciliation "
            "was not performed."
        )
    if any(
        flow.transaction_type == TransactionType.IDCW_REINVESTMENT
        for flow in series.cash_flows
    ):
        warnings.append(
            "Reinvested IDCW is excluded as an external cash flow; its value "
            "must be reflected in later redemption proceeds or terminal value."
        )

    return _result(
        series,
        status=XirrStatus.AVAILABLE,
        rate=rate,
        beginning_date=beginning_date,
        ending_date=ending_date,
        external_cash_flow_count=flow_count,
        iterations=iterations,
        warnings=tuple(warnings),
    )


__all__ = [
    "Currency",
    "InvestorCashFlow",
    "InvestorCashFlowSeries",
    "TerminalValuation",
    "TransactionType",
    "XirrResult",
    "XirrSolverMethod",
    "XirrStatus",
    "calculate_xirr",
]
