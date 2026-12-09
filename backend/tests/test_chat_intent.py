import pytest

from app.ai.chat_intent import interpret
from app.ai.research_intent import comparative_plan
from app.schemas.chat import ChatInterpretation

PAIRS = frozenset(
    (ticker, year) for ticker in ("AAPL", "MSFT") for year in (2022, 2023, 2024)
)


def test_financial_follow_ups_and_comparison_share_resolved_scope():
    history = []
    for question, expected in (
        ("What was Apple's revenue in FY2024?", "revenue for AAPL in FY2024"),
        ("What about the previous year?", "revenue for AAPL in FY2023"),
        ("Calculate the growth percentage.", "revenue growth for AAPL in FY2024"),
    ):
        decision = interpret(question, PAIRS, history)
        assert decision.request.query == expected
        history.insert(0, decision.context)

    decision = interpret(
        "Compare its major business risks with Microsoft.", PAIRS, history
    )
    plan = comparative_plan(decision.request)
    assert plan.intent == "comparative"
    assert plan.companies == ["AAPL", "MSFT"]
    assert plan.years == [2024]
    assert plan.risks
    prior_risks = interpret("What about the previous year?", PAIRS, [decision.context])
    assert comparative_plan(prior_risks.request).years == [2023]


def test_multiple_requested_financial_metrics_are_carried_into_report():
    decision = interpret(
        "What were Apple's revenue and net income in FY2024?", PAIRS, []
    )
    plan = comparative_plan(decision.request)
    assert plan.intent == "comparative"
    assert set(plan.metrics) == {"revenue", "net_income"}


def test_clarification_collects_missing_scope_and_metric_over_several_turns():
    first = interpret("Calculate the growth percentage.", PAIRS, [])
    assert first.code == "clarify_metric"
    second = interpret("Revenue", PAIRS, [first.context])
    assert second.code == "clarify_scope"
    third = interpret("Apple", PAIRS, [second.context])
    assert third.code == "clarify_year"
    last = interpret("FY2024", PAIRS, [third.context])
    assert last.request.query == "revenue growth for AAPL in FY2024"
    # An explicit calculation is still routed directly after scope is known.
    cagr = interpret("Apple's revenue CAGR from FY2022 to FY2024", PAIRS, [])
    assert cagr.request.query == "revenue CAGR for AAPL from FY2022 to FY2024"


@pytest.mark.parametrize(
    "message",
    [
        "What was Tesla's revenue in FY2024?",
        "Compare Apple's revenue with Tesla's in FY2024",
        "Compare Apple and MSFT earnings per share and risks in FY2024",
        "What was Apple's revenue in FY2025?",
        "Calculate Apple's net income growth in FY2024",
        "What was Apple's net income growth in FY2024?",
        "What was growth in Apple’s net income in FY2024?",
        "What was Apple's operating income year-over-year growth in FY2024?",
        "What was Apple and Tesla's revenue in FY2024?",
        "What was Apple's revenue and Tesla's revenue in FY2024?",
        "What was revenue for Apple and Tesla in FY2024?",
        "What was revenue for Apple, Tesla, and Microsoft in FY2024?",
    ],
)
def test_unsupported_requests_are_clarified_before_any_pipeline(message):
    decision = interpret(message, PAIRS, [])
    assert decision.code in {"out_of_scope", "unsupported_question"}
    assert decision.request is None


def test_growth_modifier_keeps_its_metric_and_explanation_stays_document_research():
    lookup = interpret("What was Apple's net income in FY2024?", PAIRS, [])
    assert lookup.request.query == "net income for AAPL in FY2024"
    inverse = interpret("What was growth in Apple's revenue in FY2024?", PAIRS, [])
    assert inverse.request.query == "revenue growth for AAPL in FY2024"
    mixed = interpret(
        "What were Apple's revenue growth and net income in FY2024?", PAIRS, []
    )
    assert set(comparative_plan(mixed.request).metrics) == {
        "revenue",
        "revenue_yoy",
        "net_income",
    }
    explanation = interpret(
        "Why did Apple's net income growth slow in FY2024?", PAIRS, []
    )
    assert explanation.context.route == "document"
    assert explanation.request.filters.companies == ["AAPL"]


def test_company_scope_does_not_treat_filing_subject_as_a_target():
    decision = interpret(
        "What did Apple disclose about Tesla's revenue in FY2024?", PAIRS, []
    )
    assert decision.context.route == "document"
    assert decision.request.filters.companies == ["AAPL"]
    assert "Tesla" in decision.request.query


@pytest.mark.parametrize(
    "question",
    [
        "Compare its major business risks with Microsoft in FY2024.",
        "Compare Microsoft's major business risks with them in FY2024.",
    ],
)
def test_comparison_pronoun_requires_one_referent_or_a_reply(question):
    earlier = interpret("Compare Apple and Microsoft revenue in FY2024", PAIRS, [])
    for history in ([], [earlier.context]):
        clarification = interpret(question, PAIRS, history)
        assert clarification.code == "clarify_company"
        assert clarification.request is None
        reply = interpret("Apple", PAIRS, [clarification.context])
        plan = comparative_plan(reply.request)
        assert plan.companies == ["AAPL", "MSFT"]
        assert plan.years == [2024]
        assert plan.risks


def test_document_scope_reuses_prior_topic_and_preserves_source_permissions():
    first = interpret("What were Apple's key business risks in FY2024?", PAIRS, [])
    second = interpret("What about Microsoft in 2023?", PAIRS, [first.context])
    assert second.request.query == "What were MSFT's key business risks in FY2023?"
    assert second.request.filters.model_dump(exclude_none=True) == {
        "companies": ["MSFT"],
        "fiscal_years": [2023],
        "document_type": "sec_10k",
    }
    general = interpret("What operational risks were disclosed?", PAIRS, [])
    assert general.request.filters.model_dump(exclude_none=True) == {}
    pdf = interpret("What are the FY2025 risks in private.pdf?", PAIRS, [])
    assert pdf.request.filters.model_dump(exclude_none=True) == {
        "document_type": "uploaded_pdf"
    }


def test_hosted_proposal_cannot_choose_ambiguous_financial_scope_or_invent_metric():
    decision = interpret(
        "How much did they make?",
        PAIRS,
        [],
        proposal=ChatInterpretation(
            route="financial", companies=["AAPL"], years=[2024], metric="revenue"
        ),
        fallback_done=True,
    )
    assert decision.code == "clarify_metric" and decision.request is None
