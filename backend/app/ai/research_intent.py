import re
from itertools import product

from app.schemas.research import Clarification, ClarificationCode, Plan, Target
from app.schemas.retrieval import SearchRequest
from app.schemas.workspaces import FISCAL_YEARS
from app.services.research_errors import (
    InvalidResearchOutput,
    ResearchRouteMismatch,
    UnsupportedResearchItem,
)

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
COMPARISON = re.compile(
    r"\b(?:compare|comparing|comparison|comparative|versus|vs\.?|report on)\b"
)
PERFORMANCE = re.compile(r"\bfinancial (?:performance|results)\b")
REPORT_REQUEST = re.compile(
    r"\b(?:generate|prepare|write|produce|create)\b[^.;!?]*\breport\b"
)
GROWTH_TRENDS = re.compile(r"\b(?:revenue )?growth trends?\b")
BUSINESS_TOPIC = re.compile(
    r"\b(?:business performance|business drivers|(?:revenue|growth|performance) drivers)\b"
)
UNSUPPORTED_METRIC = re.compile(
    r"\b(?:ebitda|eps|earnings per share|gross (?:profit |operating )?margin|"
    r"(?:free |operating )?cash flow|return on (?:equity|assets)|debt.to.equity|current ratio)\b"
)
PERFORMANCE_METRICS = {
    "revenue",
    "net_income",
    "operating_income",
    "net_profit_margin",
    "operating_margin",
}
QUESTION_START = r"what|why|how|which|calculate|compute|quantify|compare|explain|describe|discuss|show|list|summarize"
CLAUSE_BREAK = re.compile(rf"[;!?]+|\s*,?\s*\band\s+(?=(?:{QUESTION_START})\b)")
EXPLANATION = re.compile(
    r"(?:^|,\s*)(?:why|how(?!\s+(?:much|many)\b)|explain|describe|discuss|summarize|"
    r"tell me about|what (?:caused|drove|led to|factors (?:caused|drove|affected)))\b"
)
NUMERIC_REQUEST = re.compile(
    r"\b(?:what (?:was|is|were|are)|how (?:much|many)|calculate|compute|quantify|"
    r"compare|comparing|comparison|comparative|versus|vs\.?|report on|show|give me|find|list)\b"
)
RISK_LIST = re.compile(
    r"(?:,|\band\b)\s*(?:the\s+)?(?:(?:key|main|major|principal|business|reported)\s+)*risks?\b"
)
LIST_CONNECTOR = re.compile(r"(?:,|\band\b)\s*(?:the\s+)?$")
RISK_CONTEXT = re.compile(
    r"\brisks?\s+(?:to|from|around|of|related to|associated with|affecting)\s+"
    r"(?:(?:the|reported|future|expected|apple|microsoft|aapl|msft)(?:'s)?\s+)*$",
)
COMPANY_LIST_SEPARATOR = re.compile(
    r"\s*(?:,\s*(?:and\b\s*)?|\b(?:and|versus|with|against|to)\b|\bvs\.?\s+)\s*",
    re.IGNORECASE,
)
SCOPE_INTRO = re.compile(
    r"\b(?P<marker>of|for|between|across|among|on|by)\s+", re.IGNORECASE
)
SCOPE_END = re.compile(
    rf"\b(?:{YEAR}|fiscal years?|in|from|during|over|covering|on|about|around|regarding|"
    r"within|using|reported|disclosed|do|did|have|has|face|related|associated|"
    r"exposure|for|of|between|across|among|by|with\s+(?:evidence|citations|sources)|"
    r"to\s+(?:understand|identify|evaluate|assess|see|explain|determine|find))\b|[;!?]"
)
COMPANY_NAME = re.compile(r"[\w&.-]+(?:\s+[\w&.-]+){0,4}")
GENERIC_SCOPE = re.compile(
    r"\b(?:companies|company|peers?|competitors?|workspace|selected|both|their|them|those|each|one|others?)\b"
)
SCOPE_PREAMBLE = re.compile(
    r"(?:(?:the|major|main|key|principal|business|financial)\b\s*)+"
)
SCOPE_OUTPUT = re.compile(
    r"\b(?:profitability|(?:(?:major|key|main|principal|business|reported)\s+)*risks?)\b"
)
MESSAGES = {
    "clarify_scope": "Specify the company or companies and fiscal years for this question.",
    "conflicting_filters": "Align the company, fiscal year and section filters with the question.",
    "unsupported_question": "Ask for a supported financial metric or evidence from the selected SEC filings.",
}


def clarification(code: ClarificationCode) -> Clarification:
    return Clarification(code=code, message=MESSAGES[code])


def normalized(text: str) -> str:
    return " ".join(text.casefold().replace("’", "'").split())


def comparison_requested(query: str) -> bool:
    return bool(COMPARISON.search(query) or REPORT_REQUEST.search(query))


def mentioned_scope(query: str) -> tuple[set[str], set[int]]:
    companies = {COMPANIES[match.group()] for match in COMPANY_PATTERN.finditer(query)}
    years = {int(match.group(1)) for match in YEAR_PATTERN.finditer(query)}
    for pattern in RANGES:
        for match in pattern.finditer(query):
            start, end = map(int, match.groups())
            if start <= end:
                years.update(range(start, end + 1))
    return companies, years


def with_workspace_scope(
    request: SearchRequest, pairs: frozenset[tuple[str, int]]
) -> SearchRequest:
    companies, years = requested_scope(request.query)
    candidates = [
        (ticker, year)
        for ticker, year in pairs
        if (not companies or ticker in companies) and (not years or year in years)
    ] or pairs
    filters = request.filters.model_copy(
        update={
            "companies": request.filters.companies
            or (
                sorted({ticker for ticker, _ in candidates}) if not companies else None
            ),
            "fiscal_years": request.filters.fiscal_years
            or (sorted({year for _, year in candidates}) if not years else None),
        }
    )
    return request.model_copy(update={"filters": filters})


def unsupported_metrics(query: str) -> list[UnsupportedResearchItem]:
    items: list[UnsupportedResearchItem] = []
    reporting = comparison_requested(query)
    for clause in CLAUSE_BREAK.split(query):
        clause = clause.strip(" ,.?!")
        if EXPLANATION.search(clause) or (
            not reporting and not NUMERIC_REQUEST.search(clause)
        ):
            continue
        context_end = None
        unsupported = list(UNSUPPORTED_METRIC.finditer(clause))
        if not unsupported:
            continue
        mentions = sorted(
            [*unsupported, *METRIC_PATTERN.finditer(clause)],
            key=lambda match: match.start(),
        )
        for match in mentions:
            prefix = clause[: match.start()]
            if RISK_CONTEXT.search(prefix) or (
                context_end is not None
                and LIST_CONNECTOR.fullmatch(prefix[context_end:].strip())
            ):
                context_end = match.end()
                continue
            context_end = None
            if match.re is not UNSUPPORTED_METRIC:
                continue
            label = match.group()
            items.append(
                {
                    "kind": "metric",
                    "label": label.upper() if label in {"eps", "ebitda"} else label,
                }
            )
    return items


def comparison_companies(question: str) -> tuple[list[tuple[str, str]], bool]:
    """Identify explicit company slots without treating other filing subjects as scope."""
    companies = []
    ambiguous = False
    for clause in re.split(
        CLAUSE_BREAK.pattern, question.replace("’", "'"), flags=re.IGNORECASE
    ):
        if EXPLANATION.search(clause.casefold().strip()):
            continue
        lead = re.match(r"\s*(?:compare|comparing)\s+", clause, re.IGNORECASE)
        suffixes = sorted(
            SCOPE_INTRO.finditer(clause),
            key=lambda match: match["marker"].casefold() in {"of", "on"},
        )
        spans = ([lead.end()] if lead else []) + [match.end() for match in suffixes]
        for start in spans:
            part = clause[start:]
            ends = [
                match.start()
                for pattern in (
                    SCOPE_END,
                    PERFORMANCE,
                    METRIC_PATTERN,
                    UNSUPPORTED_METRIC,
                    BUSINESS_TOPIC,
                    GROWTH_TRENDS,
                    SCOPE_OUTPUT,
                )
                if (
                    match := re.search(
                        pattern.pattern, part, pattern.flags | re.IGNORECASE
                    )
                )
            ]
            end = min(ends, default=len(part))
            scope = part[:end].strip(" ,.")
            if not scope or SCOPE_PREAMBLE.fullmatch(scope.casefold()):
                continue
            labels = [
                re.sub(r"'s$", "", name.strip(" ,.$"), flags=re.IGNORECASE)
                for name in COMPANY_LIST_SEPARATOR.split(scope)
            ]
            names = [" ".join(label.casefold().split()) for label in labels]
            if any(GENERIC_SCOPE.search(name) for name in names):
                if len(names) > 1 and any(name in COMPANIES for name in names):
                    ambiguous = True
                    break
                continue
            if not all(COMPANY_NAME.fullmatch(name) for name in names):
                continue
            leading_output = (
                lead
                and start == lead.end()
                and PERFORMANCE.match(part[end:].casefold())
            )
            trailing_performance = re.search(
                r"\bfinancial (?:performance|results)\s+(?:of|for)\s*$",
                clause[:start],
                re.IGNORECASE,
            )
            if (
                any(name in COMPANIES for name in names)
                or len(names) > 1
                or scope[0].isupper()
                or scope.casefold().endswith("'s")
                or leading_output
                or trailing_performance
            ):
                companies.extend(zip(labels, names, strict=True))
                break
    return companies, ambiguous


def requested_scope(question: str) -> tuple[set[str], set[int]]:
    query = normalized(question)
    companies, years = mentioned_scope(query)
    if comparison_requested(query):
        slots, _ = comparison_companies(question)
        if slots:
            companies = {COMPANIES[name] for _, name in slots if name in COMPANIES}
    return companies, years


def prepare_report_request(
    request: SearchRequest, pairs: frozenset[tuple[str, int]]
) -> SearchRequest:
    query = normalized(request.query)
    metrics = unsupported_metrics(query)
    companies, ambiguous = (
        comparison_companies(request.query)
        if comparison_requested(query)
        else ([], False)
    )
    items = metrics.copy()
    items.extend(
        {"kind": "company", "label": label}
        for label, name in companies
        if name not in COMPANIES
    )
    items = list(
        {(item["kind"], item["label"].casefold()): item for item in items}.values()
    )
    if items:
        raise ResearchRouteMismatch("unsupported_question", unsupported_items=items)
    if ambiguous:
        raise ResearchRouteMismatch("clarify_scope")
    return with_workspace_scope(request, pairs)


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


def comparative_plan(request: SearchRequest) -> Plan | None:
    query = normalized(request.query)
    if not comparison_requested(query):
        return None
    if unsupported_metrics(query):
        return Plan(intent="clarification", clarification="unsupported_question")
    outputs = requested_outputs(request)
    if outputs is None:
        return None
    metrics, risks, topic_requested = outputs
    business = BUSINESS_TOPIC.search(query)
    if not (metrics or risks or business) or (topic_requested and not business):
        return None
    companies, years = requested_scope(request.query)
    if conflicting_filters(request, companies, years):
        return Plan(intent="clarification", clarification="conflicting_filters")
    if any(year not in FISCAL_YEARS for year in years):
        return Plan(intent="clarification", clarification="unsupported_question")
    companies = companies or set(request.filters.companies or ())
    years = years or set(request.filters.fiscal_years or ())
    if not companies or not years:
        return None
    if "revenue_yoy" in metrics:
        metrics.add("revenue")
    return validate_plan(
        request,
        Plan(
            intent="comparative",
            companies=sorted(companies),
            years=sorted(years),
            metrics=[metric for metric in CATALOG if metric in metrics],
            risks=risks,
            topic=business.group() if business else None,
        ),
    )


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
    return bool(
        re.fullmatch(r"item\s+1a(?:\s*[.\-:–—]?\s*risk factors[.]?|[.]?)", heading)
    )


def requested_outputs(request: SearchRequest) -> tuple[set[str], bool, bool] | None:
    """Find explicit outputs without letting the proposed intent define them."""
    metrics = set()
    risks = topic = False
    for clause in CLAUSE_BREAK.split(normalized(request.query)):
        clause = clause.strip(" ,.?!")
        business = BUSINESS_TOPIC.search(clause)
        matches = [
            match
            for match in METRIC_PATTERN.finditer(clause)
            if not business or not business.start() <= match.start() < business.end()
        ]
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
        numeric_request = NUMERIC_REQUEST.search(clause) or REPORT_REQUEST.search(
            clause
        )
        compare = comparison_requested(clause) and numeric_request
        if risk_focused and not compare:
            risks = True
            if not LIST_CONNECTOR.search(clause[:first_metric]):
                continue
        risks |= bool(risk and (compare or RISK_LIST.search(clause)))
        performance = compare and PERFORMANCE.search(clause)
        growth = compare and GROWTH_TRENDS.search(clause)
        topic |= bool(business)
        if not (matches or profitability or performance or growth):
            topic |= bool(re.match(r"(?:what|which|how)\b", clause))
            continue
        if (
            not numeric_request
            and local_plan(request.model_copy(update={"query": clause})) is None
        ):
            return None
        metrics.update(match.lastgroup for match in matches)
        if profitability:
            metrics.update(("net_profit_margin", "operating_margin"))
        if performance:
            metrics.update(PERFORMANCE_METRICS)
        if growth and "revenue" in metrics:
            metrics.add("revenue_yoy")
    return metrics, risks, topic


def validate_plan(request: SearchRequest, plan: Plan) -> Plan:
    query = normalized(request.query)
    companies, years = requested_scope(request.query)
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
        comparison_requested(query)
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
    documents = []
    if plan.risks:
        documents.append("risk")
    if plan.topic:
        documents.append("business")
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
    for ticker, year, topic in product(sorted(plan.companies), years, documents):
        targets.append(
            Target(
                id=len(targets) + 1,
                ticker=ticker,
                year=year,
                metric="document",
                document_topic=topic,
            )
        )
    return targets
