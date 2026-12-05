from decimal import (
    ROUND_HALF_EVEN,
    Context,
    Decimal,
    DivisionByZero,
    InvalidOperation,
    Overflow,
    localcontext,
)

from app.schemas.research import FactCitation, FinancialValue, Gap, Target
from app.schemas.workspaces import FISCAL_YEARS
from app.services.financial_facts import CONCEPTS, annual_period
from app.services.financial_lookup import FactKey

MARGINS = {"net_profit_margin": "net_income", "operating_margin": "operating_income"}
CALCULATION_CONTEXT = Context(
    prec=80,
    rounding=ROUND_HALF_EVEN,
    Emin=-999999,
    Emax=999999,
    capitals=1,
    clamp=0,
    flags=[],
    traps=[InvalidOperation, DivisionByZero, Overflow],
)


def fact_keys(target: Target) -> tuple[FactKey, ...]:
    ticker, year, metric = target.ticker, target.year, target.metric
    if metric in CONCEPTS:
        return (FactKey(ticker, year, metric),)
    if metric in MARGINS:
        return (
            FactKey(ticker, year, MARGINS[metric]),
            FactKey(ticker, year, "revenue"),
        )
    if metric == "revenue_yoy":
        return (FactKey(ticker, year, "revenue"), FactKey(ticker, year - 1, "revenue"))
    if metric == "revenue_cagr" and target.start_year is not None:
        return (
            FactKey(ticker, year, "revenue"),
            FactKey(ticker, target.start_year, "revenue"),
        )
    return ()


def calculate_metrics(
    target: Target, facts: tuple[FactCitation, FactCitation]
) -> FinancialValue | Gap:
    keys = fact_keys(target)
    if target.metric == "revenue_yoy" and keys and keys[-1].year not in FISCAL_YEARS:
        return Gap(
            target_id=target.id,
            code="prior_period_outside_dataset",
            dependency=keys[-1].year,
        )
    if (
        not keys
        or len(keys) != len(facts)
        or any(
            key.year not in FISCAL_YEARS
            or (fact.ticker, fact.fiscal_year, fact.metric)
            != (key.ticker, key.year, key.metric)
            or fact.unit != "USD"
            or (fact.period_start, fact.period_end)
            != annual_period(key.ticker, key.year, key.metric)
            for key, fact in zip(keys, facts, strict=True)
        )
    ):
        return Gap(target_id=target.id, code="incompatible_inputs")
    operation = target.metric
    span = keys[0].year - keys[1].year
    with localcontext(CALCULATION_CONTEXT):
        try:
            current, base = (Decimal(fact.value) for fact in facts)
        except InvalidOperation:
            return Gap(target_id=target.id, code="incompatible_inputs")
        if (
            not current.is_finite()
            or not base.is_finite()
            or base <= 0
            or (operation == "revenue_yoy" and current < 0)
            or (operation == "revenue_cagr" and (current <= 0 or span <= 0))
        ):
            return Gap(target_id=target.id, code="invalid_domain")
        ratio = current / base
        if operation == "revenue_cagr":
            ratio = ratio ** (Decimal(1) / span)
        if operation in {"revenue_yoy", "revenue_cagr"}:
            ratio -= 1
        value = (ratio * 100).quantize(Decimal("0.0001"), rounding=ROUND_HALF_EVEN)
    return FinancialValue(
        target_id=target.id,
        value=format(value, "f"),
        unit="percent",
        citation_ids=[fact.id for fact in facts],
        period_end=facts[0].period_end,
    )
