from decimal import ROUND_DOWN, Inexact, Rounded, localcontext
from uuid import uuid4

import pytest

from app.schemas.research import FactCitation, Target
from app.services.calculations import calculate_metrics
from app.services.financial_facts import annual_period


def make_fact(metric, year, value, ticker="MSFT"):
    start, end = annual_period(ticker, year, metric)
    return FactCitation(
        id=uuid4(),
        fact_id=uuid4(),
        ticker=ticker,
        fiscal_year=year,
        metric=metric,
        value=value,
        period_start=start,
        period_end=end,
        taxonomy="us-gaap",
        concept="example",
        accession="0000950170-24-087843",
        form="10-K",
        filed_date=end,
        url="https://www.sec.gov/example",
    )


@pytest.mark.parametrize(
    ("operation", "numerator", "base", "expected"),
    [
        (
            "revenue_yoy",
            ("revenue", 2024, "245122000000"),
            ("revenue", 2023, "211915000000"),
            "15.6700",
        ),
        (
            "net_profit_margin",
            ("net_income", 2024, "-1"),
            ("revenue", 2024, "8"),
            "-12.5000",
        ),
        (
            "operating_margin",
            ("operating_income", 2024, "10"),
            ("revenue", 2024, "80"),
            "12.5000",
        ),
        ("revenue_cagr", ("revenue", 2024, "121"), ("revenue", 2022, "100"), "10.0000"),
        ("revenue_yoy", ("revenue", 2024, "0"), ("revenue", 2023, "8"), "-100.0000"),
    ],
)
def test_decimal_calculations(operation, numerator, base, expected):
    target = Target(id=1, ticker="MSFT", year=2024, metric=operation, start_year=2022)
    inputs = (make_fact(*numerator), make_fact(*base))
    with localcontext() as ctx:
        ctx.prec = 6
        result = calculate_metrics(target, inputs)
    assert (result.value, result.unit, result.citation_ids) == (
        expected,
        "percent",
        [fact.id for fact in inputs],
    )


def test_invalid_financial_inputs():
    target = Target(id=1, ticker="MSFT", year=2024, metric="revenue_yoy")
    numerator = make_fact("revenue", 2024, "10")
    assert (
        calculate_metrics(target, (numerator, make_fact("revenue", 2023, "0"))).code
        == "invalid_domain"
    )
    assert (
        calculate_metrics(target, (numerator, make_fact("revenue", 2023, "-2"))).code
        == "invalid_domain"
    )
    assert (
        calculate_metrics(target, (numerator, make_fact("revenue", 2022, "8"))).code
        == "incompatible_inputs"
    )
    assert (
        calculate_metrics(
            target, (numerator, make_fact("revenue", 2023, "8", ticker="AAPL"))
        ).code
        == "incompatible_inputs"
    )
    assert (
        calculate_metrics(
            target,
            (
                numerator,
                make_fact("revenue", 2023, "8").model_copy(update={"unit": "EUR"}),
            ),
        ).code
        == "incompatible_inputs"
    )
    cagr = target.model_copy(update={"metric": "revenue_cagr", "start_year": 2024})
    assert calculate_metrics(cagr, (numerator, numerator)).code == "invalid_domain"


@pytest.mark.parametrize(
    ("current", "prior", "expected"),
    [
        ("4", "3", "33.3333"),
        ("10000015", "10000000", "0.0002"),
    ],
)
def test_growth_is_independent_of_the_caller_decimal_context(current, prior, expected):
    target = Target(id=1, ticker="MSFT", year=2024, metric="revenue_yoy")
    inputs = (make_fact("revenue", 2024, current), make_fact("revenue", 2023, prior))
    baseline = calculate_metrics(target, inputs)
    assert baseline.value == expected
    with localcontext() as caller:
        caller.prec = 3
        caller.rounding = ROUND_DOWN
        caller.Emin, caller.Emax = -2, 2
        caller.traps[Inexact] = caller.traps[Rounded] = True
        caller.flags[Rounded] = True
        snapshot = (
            caller.prec,
            caller.rounding,
            caller.Emin,
            caller.Emax,
            dict(caller.traps),
            dict(caller.flags),
        )
        assert calculate_metrics(target, inputs) == baseline
        assert (
            caller.prec,
            caller.rounding,
            caller.Emin,
            caller.Emax,
            dict(caller.traps),
            dict(caller.flags),
        ) == snapshot
