import re
from itertools import product

from app.schemas.research import Clarification, ClarificationCode, Plan, Target
from app.schemas.retrieval import SearchRequest
from app.schemas.workspaces import FISCAL_YEARS
from app.services.research_errors import InvalidResearchOutput

COMPANIES = {"apple": "AAPL", "aapl": "AAPL", "microsoft": "MSFT", "msft": "MSFT"}
CATALOG = {
    "revenue_cagr": r"revenue cagr|compound annual (?:revenue )?growth(?: rate)?|cagr(?: of revenue)?",
    "revenue_yoy": r"(?:year.over.year |yoy )?revenue growth(?: rate)?|yoy revenue",
    "net_profit_margin": r"net (?:profit )?margin",
    "operating_margin": r"operating (?:profit )?margin",
    "net_income": r"net income|net profit",
    "operating_income": r"operating income|operating profit",
    "total_assets": r"total assets",
    "total_liabilities": r"total liabilities",
    "revenue": r"revenue|net sales",
}
METRIC_PATTERN = re.compile(
    r"\b(?:"
    + "|".join(f"(?P<{key}>{value})" for key, value in CATALOG.items())
    + r")\b"
)
COMPANY_PATTERN = re.compile(r"\b(?:apple|aapl|microsoft|msft)\b")
YEAR = r"(?:fy\s*)?(20\d{2})"
YEAR_PATTERN = re.compile(rf"\b{YEAR}\b")
RANGES = (
    re.compile(rf"\b{YEAR}\s*(?:to|through|[-–—])\s*{YEAR}\b"),
    re.compile(rf"\bbetween\s+{YEAR}\s+and\s+{YEAR}\b"),
)
RISK = re.compile(r"\b(?:risks?|risk factors?)\b")
COMPARISON = re.compile(r"\b(?:compare|comparison|comparative|versus|vs\.?|report)\b")
QUESTION_START = r"what|why|how|which|calculate|compute|quantify|compare|explain|describe|discuss|show|list|summarize"
CLAUSE_BREAK = re.compile(rf"[;!?]+|\s*,?\s*\band\s+(?=(?:{QUESTION_START})\b)")
EXPLANATION = re.compile(
    r"(?:^|,\s*)(?:why|how(?!\s+(?:much|many)\b)|explain|describe|discuss|summarize|"
    r"tell me about|what (?:caused|drove|led to|factors (?:caused|drove|affected)))\b"
)
NUMERIC_REQUEST = re.compile(
    r"\b(?:what (?:was|is|were|are)|how (?:much|many)|calculate|compute|quantify|"
    r"compare|comparison|comparative|versus|vs\.?|report on|show|give me|find|list)\b"
)
RISK_LIST = re.compile(
    r"(?:,|\band\b)\s*(?:the\s+)?(?:(?:key|main|major|principal|business|reported)\s+)*risks?\b"
)
LIST_CONNECTOR = re.compile(r"(?:,|\band\b)\s*(?:the\s+)?$")
MESSAGES = {
    "clarify_scope": "Specify the company or companies and fiscal years for this question.",
    "conflicting_filters": "Align the company, fiscal year and section filters with the question.",
    "unsupported_question": "Ask for a supported financial metric or evidence from the selected SEC filings.",
}


def clarification(code: ClarificationCode) -> Clarification:
    return Clarification(code=code, message=MESSAGES[code])


def normalized(text: str) -> str:
    return " ".join(text.casefold().replace("’", "'").split())


def mentioned_scope(query: str) -> tuple[set[str], set[int]]:
    companies = {COMPANIES[match.group()] for match in COMPANY_PATTERN.finditer(query)}
    years = {int(match.group(1)) for match in YEAR_PATTERN.finditer(query)}
    for pattern in RANGES:
        for match in pattern.finditer(query):
            start, end = map(int, match.groups())
            if start <= end:
                years.update(range(start, end + 1))
    return companies, years


def local_plan(request: SearchRequest) -> Plan | None:
    query = normalized(request.query).rstrip(" ?.!").strip()
    query = re.sub(
        r"^(?:what (?:was|is|were|are)|calculate|compute|show(?: me)?|give me|find)\s+",
        "",
        query,
    )
    company_mentions = list(COMPANY_PATTERN.finditer(query))
    year_mentions = list(YEAR_PATTERN.finditer(query))
    metrics = list(METRIC_PATTERN.finditer(query))
    if len(metrics) != 1 or len(company_mentions) > 1:
        return None
    metric = metrics[0].lastgroup
    # Only the three named components and ordinary question connectors can remain.
    spans = [*company_mentions, *year_mentions, *metrics]
    residue = query
    for span in sorted(spans, key=lambda item: item.start(), reverse=True):
        residue = residue[: span.start()] + " @ " + residue[span.end() :]
    residue = re.sub(r"\b(?:the|of|for|in|from|to|through|between|and)\b", "", residue)
    residue = residue.replace("'s", "").replace("@", "").strip(" \t,–—-")
    if residue:
        return None
    companies = (
        [COMPANIES[company_mentions[0].group()]]
        if company_mentions
        else request.filters.companies
    )
    years = [
        int(match.group(1)) for match in year_mentions
    ] or request.filters.fiscal_years
    if years and any(year not in FISCAL_YEARS for year in years):
        return Plan(intent="clarification", clarification="unsupported_question")
    if metric == "revenue_cagr" and (
        len(year_mentions) != 2
        or not any(pattern.search(query) for pattern in RANGES)
        or years[0] >= years[1]
    ):
        return Plan(intent="clarification", clarification="clarify_scope")
    if (
        not companies
        or len(companies) != 1
        or not years
        or (metric != "revenue_cagr" and len(years) != 1)
    ):
        return Plan(intent="clarification", clarification="clarify_scope")
    explicit_companies, explicit_years = mentioned_scope(query)
    if metric == "revenue_cagr":
        explicit_years = set(years)
    if conflicting_filters(request, explicit_companies, explicit_years):
        return Plan(intent="clarification", clarification="conflicting_filters")
    return Plan(intent="financial", companies=companies, years=years, metrics=[metric])


def conflicting_filters(
    request: SearchRequest, companies: set[str], years: set[int]
) -> bool:
    filters = request.filters
    return bool(
        (filters.companies and not companies <= set(filters.companies))
        or (filters.fiscal_years and not years <= set(filters.fiscal_years))
    )


def risk_heading(section: str | None) -> bool:
    heading = normalized(section or "")
    heading = re.sub(r"\bris\s+k\b", "risk", heading)
    return bool(re.fullmatch(r"item\s+1a\s*[.\-:–—]\s*risk factors[.]?", heading))


def requested_outputs(request: SearchRequest) -> tuple[set[str], bool, bool] | None:
    """Find explicit outputs without letting the proposed intent define them."""
    metrics = set()
    risks = topic = False
    for clause in CLAUSE_BREAK.split(normalized(request.query)):
        clause = clause.strip(" ,.?!")
        matches = list(METRIC_PATTERN.finditer(clause))
        profitability = re.search(r"\bprofitability\b", clause)
        first_metric = min(
            (match.start() for match in [*matches, profitability] if match),
            default=len(clause),
        )
        risk = RISK.search(clause)
        risk_focused = risk is not None and risk.start() < first_metric
        if EXPLANATION.search(clause):
            risks |= risk_focused
            topic |= not risk_focused
            continue
        compare = COMPARISON.search(clause) and NUMERIC_REQUEST.search(clause)
        if risk_focused and not compare:
            risks = True
            if not LIST_CONNECTOR.search(clause[:first_metric]):
                continue
        risks |= bool(risk and (compare or RISK_LIST.search(clause)))
        if not matches and not profitability:
            topic |= bool(re.match(r"(?:what|which|how)\b", clause))
            continue
        if (
            not NUMERIC_REQUEST.search(clause)
            and local_plan(request.model_copy(update={"query": clause})) is None
        ):
            return None
        metrics.update(match.lastgroup for match in matches)
        if profitability:
            metrics.update(("net_profit_margin", "operating_margin"))
    return metrics, risks, topic


def validate_plan(request: SearchRequest, plan: Plan) -> Plan:
    query = normalized(request.query)
    companies, years = mentioned_scope(query)
    cagr_only = plan.intent == "financial" and plan.metrics == ["revenue_cagr"]
    if cagr_only:
        years = {int(match.group(1)) for match in YEAR_PATTERN.finditer(query)}
        if len(years) != 2:
            return Plan(intent="clarification", clarification="clarify_scope")
    if any(year not in FISCAL_YEARS for year in years):
        return Plan(intent="clarification", clarification="unsupported_question")
    if conflicting_filters(request, companies, years):
        return Plan(intent="clarification", clarification="conflicting_filters")
    if plan.intent == "clarification":
        if (
            not plan.clarification
            or plan.companies
            or plan.years
            or plan.metrics
            or plan.topic
            or plan.risks
        ):
            raise InvalidResearchOutput
        return plan
    if plan.clarification:
        raise InvalidResearchOutput
    required_companies = companies or set(request.filters.companies or ())
    expected_years = years or set(request.filters.fiscal_years or ())
    if not required_companies or not expected_years:
        return Plan(intent="clarification", clarification="clarify_scope")
    if (
        set(plan.companies or ()) != required_companies
        or set(plan.years or ()) != expected_years
    ):
        raise InvalidResearchOutput
    if len(set(plan.companies)) != len(plan.companies) or len(set(plan.years)) != len(
        plan.years
    ):
        raise InvalidResearchOutput
    outputs = requested_outputs(request)
    if outputs is None:
        return Plan(intent="clarification", clarification="unsupported_question")
    metrics, risks_requested, topic_requested = outputs
    if plan.intent == "comparative" and "revenue_yoy" in metrics:
        metrics.add("revenue")
    if set(plan.metrics) != metrics or len(plan.metrics) != len(metrics):
        raise InvalidResearchOutput
    if (
        plan.risks != risks_requested
        or (topic_requested and not plan.topic)
        or (plan.topic and metrics and not topic_requested)
        or (plan.topic and normalized(plan.topic) not in query)
    ):
        raise InvalidResearchOutput
    if plan.intent == "financial" and (
        len(required_companies) != 1
        or len(expected_years) != (2 if cagr_only else 1)
        or len(metrics) != 1
        or plan.topic
        or plan.risks
    ):
        return Plan(intent="clarification", clarification="clarify_scope")
    if plan.intent == "qualitative" and (metrics or not (plan.topic or plan.risks)):
        raise InvalidResearchOutput
    if plan.intent == "comparative":
        if not (metrics or plan.topic or plan.risks):
            raise InvalidResearchOutput
        if (
            len(required_companies) == len(expected_years) == 1
            and not (metrics and (plan.topic or plan.risks))
            and len(metrics) < 2
        ):
            return Plan(intent="clarification", clarification="unsupported_question")
        if (
            plan.risks
            and request.filters.section
            and not risk_heading(request.filters.section)
        ):
            return Plan(intent="clarification", clarification="conflicting_filters")
        if "revenue_cagr" in metrics and len(list(YEAR_PATTERN.finditer(query))) != 2:
            return Plan(intent="clarification", clarification="clarify_scope")
    elif (
        COMPARISON.search(query)
        and (len(required_companies) > 1 or len(expected_years) > 1)
        and not cagr_only
    ):
        raise InvalidResearchOutput
    return plan


def plan_targets(plan: Plan) -> list[Target]:
    if plan.intent == "clarification":
        return []
    targets = []
    years = sorted(plan.years)
    metrics = [metric for metric in reversed(CATALOG) if metric in plan.metrics]
    if plan.topic or plan.risks:
        metrics.append("document")
    for ticker, year, metric in product(sorted(plan.companies), years, metrics):
        if metric == "revenue_cagr" and year != years[-1]:
            continue
        targets.append(
            Target(
                id=len(targets) + 1,
                ticker=ticker,
                year=year,
                metric=metric,
                start_year=years[0] if metric == "revenue_cagr" else None,
            )
        )
    return targets
