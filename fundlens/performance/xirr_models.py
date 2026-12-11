from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Annotated

from pydantic import (
    BaseModel,
    ConfigDict,
    StringConstraints,
    field_validator,
    model_validator,
)


NonEmptyString = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class XirrModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Currency(str, Enum):
    INR = "INR"


class TransactionType(str, Enum):
    INITIAL_INVESTMENT = "INITIAL_INVESTMENT"
    ADDITIONAL_INVESTMENT = "ADDITIONAL_INVESTMENT"
    SIP_INVESTMENT = "SIP_INVESTMENT"
    PARTIAL_REDEMPTION = "PARTIAL_REDEMPTION"
    FULL_REDEMPTION = "FULL_REDEMPTION"
    IDCW_PAID = "IDCW_PAID"
    IDCW_REINVESTMENT = "IDCW_REINVESTMENT"


class XirrStatus(str, Enum):
    AVAILABLE = "AVAILABLE"
    INVALID = "INVALID"
    AMBIGUOUS = "AMBIGUOUS"
    NO_CONVERGENCE = "NO_CONVERGENCE"


class XirrSolverMethod(str, Enum):
    LOG_RATE_BRACKET_SCAN_AND_BISECTION = "LOG_RATE_BRACKET_SCAN_AND_BISECTION"


_NEGATIVE_FLOW_TYPES = {
    TransactionType.INITIAL_INVESTMENT,
    TransactionType.ADDITIONAL_INVESTMENT,
    TransactionType.SIP_INVESTMENT,
}
_POSITIVE_FLOW_TYPES = {
    TransactionType.PARTIAL_REDEMPTION,
    TransactionType.FULL_REDEMPTION,
    TransactionType.IDCW_PAID,
}


class InvestorCashFlow(XirrModel):
    transaction_id: NonEmptyString
    flow_date: date
    transaction_type: TransactionType
    amount: Decimal
    currency: Currency = Currency.INR
    units: Decimal | None = None
    nav_per_unit: Decimal | None = None
    reinvested_amount: Decimal | None = None

    @field_validator("flow_date", mode="before")
    @classmethod
    def flow_date_must_be_calendar_date(cls, value: object) -> object:
        if isinstance(value, datetime):
            raise ValueError("Cash-flow date must be a calendar date, not datetime.")
        return value

    @field_validator("amount")
    @classmethod
    def amount_must_be_finite(cls, value: Decimal) -> Decimal:
        if not value.is_finite():
            raise ValueError("Cash-flow amount must be finite.")
        return value

    @field_validator("units", "nav_per_unit", "reinvested_amount")
    @classmethod
    def optional_amounts_must_be_finite_and_positive(
        cls,
        value: Decimal | None,
    ) -> Decimal | None:
        if value is not None and (not value.is_finite() or value <= 0):
            raise ValueError("Optional units, NAV, and reinvested amount must be finite and positive.")
        return value

    @model_validator(mode="after")
    def validate_transaction_sign_and_reinvestment(self) -> "InvestorCashFlow":
        if self.transaction_type in _NEGATIVE_FLOW_TYPES:
            if self.amount >= 0:
                raise ValueError("Investment cash flows must be negative.")
            if self.reinvested_amount is not None:
                raise ValueError("Reinvested amount is only valid for IDCW reinvestment.")
        elif self.transaction_type in _POSITIVE_FLOW_TYPES:
            if self.amount <= 0:
                raise ValueError("Redemption and paid IDCW cash flows must be positive.")
            if self.reinvested_amount is not None:
                raise ValueError("Reinvested amount is only valid for IDCW reinvestment.")
        else:
            if self.amount != 0:
                raise ValueError(
                    "IDCW reinvestment must have zero external cash flow to avoid double-counting."
                )
            if self.reinvested_amount is None:
                raise ValueError("IDCW reinvestment requires a positive reinvested amount.")
        return self


class TerminalValuation(XirrModel):
    valuation_date: date
    market_value: Decimal
    remaining_units: Decimal
    currency: Currency = Currency.INR
    nav_per_unit: Decimal | None = None

    @field_validator("valuation_date", mode="before")
    @classmethod
    def valuation_date_must_be_calendar_date(cls, value: object) -> object:
        if isinstance(value, datetime):
            raise ValueError("Valuation date must be a calendar date, not datetime.")
        return value

    @field_validator("market_value", "remaining_units", "nav_per_unit")
    @classmethod
    def valuation_amounts_must_be_finite_and_positive(
        cls,
        value: Decimal | None,
    ) -> Decimal | None:
        if value is not None and (not value.is_finite() or value <= 0):
            raise ValueError("Terminal value, remaining units, and NAV must be finite and positive.")
        return value


class InvestorCashFlowSeries(XirrModel):
    series_id: NonEmptyString
    currency: Currency = Currency.INR
    cash_flows: tuple[InvestorCashFlow, ...] = ()
    terminal_valuation: TerminalValuation | None = None

    @model_validator(mode="after")
    def validate_cash_flow_set(self) -> "InvestorCashFlowSeries":
        ids = tuple(flow.transaction_id for flow in self.cash_flows)
        if len(set(ids)) != len(ids):
            raise ValueError("Cash-flow transaction IDs must be unique.")

        if any(flow.currency != self.currency for flow in self.cash_flows):
            raise ValueError("All cash flows must use the series currency.")

        terminal = self.terminal_valuation
        if terminal is not None:
            if terminal.currency != self.currency:
                raise ValueError("Terminal valuation must use the series currency.")
            if any(flow.flow_date > terminal.valuation_date for flow in self.cash_flows):
                raise ValueError("Terminal valuation cannot precede a cash-flow transaction.")
            if any(
                flow.transaction_type == TransactionType.FULL_REDEMPTION
                and flow.flow_date == terminal.valuation_date
                for flow in self.cash_flows
            ):
                raise ValueError(
                    "A full redemption on the valuation date cannot be combined with terminal value."
                )
            full_redemption_dates = tuple(
                flow.flow_date
                for flow in self.cash_flows
                if flow.transaction_type == TransactionType.FULL_REDEMPTION
            )
            if full_redemption_dates:
                latest_full_redemption = max(full_redemption_dates)
                later_investments = any(
                    flow.transaction_type in _NEGATIVE_FLOW_TYPES
                    and latest_full_redemption < flow.flow_date <= terminal.valuation_date
                    for flow in self.cash_flows
                )
                if not later_investments:
                    raise ValueError(
                        "Terminal value after a full redemption requires a later investment."
                    )
        return self


class XirrResult(XirrModel):
    series_id: str
    status: XirrStatus
    xirr_rate: Decimal | None
    currency: Currency
    beginning_date: date | None
    ending_date: date | None
    external_cash_flow_count: int
    terminal_value_included: bool
    solver_method: XirrSolverMethod
    iterations: int
    issues: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()

    @field_validator("xirr_rate")
    @classmethod
    def rate_must_be_finite(cls, value: Decimal | None) -> Decimal | None:
        if value is not None and not value.is_finite():
            raise ValueError("XIRR result must be finite.")
        return value

    @model_validator(mode="after")
    def validate_result_status(self) -> "XirrResult":
        if (self.status == XirrStatus.AVAILABLE) != (self.xirr_rate is not None):
            raise ValueError("Only an available XIRR result may contain a rate.")
        return self
