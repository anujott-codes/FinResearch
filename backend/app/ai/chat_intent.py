import re
from dataclasses import dataclass

from app.ai.research_intent import (
    CATALOG,
    CLAUSE_BREAK,
    COMPANIES,
    COMPANY_LIST_SEPARATOR,
    COMPANY_PATTERN,
    EXPLANATION,
    METRIC_PATTERN,
    NUMERIC_REQUEST,
    QUESTION_START,
    REPORT_REQUEST,
    RISK_CONTEXT,
    YEAR_PATTERN,
    comparison_companies,
    comparison_requested,
    mentioned_scope,
    normalized,
    prepare_report_request,
    requested_outputs,
    unsupported_metrics,
)
from app.schemas.chat import ChatContext, ChatInterpretation, ChatRoute
from app.schemas.research import NumericalMetric
from app.schemas.retrieval import Filters, SearchRequest
from app.schemas.workspaces import FISCAL_YEARS
from app.services.research_errors import ResearchRouteMismatch

PRIVATE = re.compile(
    r"\b(?:pdfs?|uploads?|uploaded (?:documents?|files?))\b", re.IGNORECASE
)
FILE_REFERENCE = re.compile(r"\b(?:this|that|the same) (?:file|document|pdf)\b")
SEC = re.compile(r"\b(?:sec|10-k|10k|filings?|annual reports?)\b")
SOURCE_REPLY = re.compile(
    r"(?:the )?(?:sec filings?|filings?|10-ks?|uploaded pdfs?|pdfs?)"
)
PREVIOUS = re.compile(r"\b(?:previous|prior|preceding) (?:fiscal )?year\b")
FOLLOW_UP = re.compile(
    r"^(?:and\b|what about\b|how about\b)|"
    r"\b(?:it|its|they|their|them|those|same|previous year|prior year)\b"
)
GROWTH = re.compile(r"\b(?:growth (?:percentage|rate)|percent(?:age)? growth)\b")
GROWTH_AFTER_METRIC = re.compile(
    r"\s+(?:(?:year.over.year|yoy|annual)\s+)?growth\b", re.IGNORECASE
)
METRIC_IN_TEXT = re.compile(METRIC_PATTERN.pattern, re.IGNORECASE)
GROWTH_BEFORE_METRIC = re.compile(
    r"\bgrowth(?: percentage| rate)?\s+(?:in|of)\s+(?P<owner>(?:[\w.-]+['’]s\s+|the\s+)?)$",
    re.IGNORECASE,
)
FILING_TOPIC = re.compile(
    r"\b(?:risks?|explain|describe|discuss|summari[sz]e|disclos\w*|"
    r"business segments?|competition|strategy|competitive|management|"
    r"operations|customers?|supply chain|products?|notes? to|legal proceedings|"
    r"employees?|full.time staff|litigation|what did .{1,50} say about)\b"
)
OTHER_DOMAIN = re.compile(
    r"\b(?:stock (?:price|tips?)|share price|buy shares?|investment advice|"
    r"weather|recipe|write (?:a |some )?code|predict|forecast)\b"
)
PDF_NAME = re.compile(r"\.pdf\b", re.IGNORECASE)
COMPANY_PRONOUNS = {"its", "it", "their", "theirs", "they", "them", "those"}
SCOPE_METRIC = "(?:" + "|".join(CATALOG.values()) + r"|(?:business )?risks?)"
COMPARISON_PRONOUN = re.compile(
    r"\b(?:(?:compare|comparing|with|against|versus|vs\.?|to|between)\s+"
    r"|(?:compare|comparing|between)\s+(?:apple|aapl|microsoft|msft)\s+and\s+)"
    r"(?P<pronoun>its|it|their|theirs|they|them|those)\b"
    rf"(?=\s*(?:[?.!,;]|$)|\s+(?:in|from|for|during|with|against|versus|to|and|fy\s*\d|"
    rf"20\d{{2}}|(?:major |key |main |principal )?{SCOPE_METRIC}|financial performance)\b)",
    re.IGNORECASE,
)
POSSESSIVE_COMPARISON = re.compile(
    r"^compare\s+(?P<first>[\w.& -]+?)['’]s\s+(?P<topic>.+?)"
    r"\s+(?:with|against|versus|vs\.?)\s+(?P<second>[\w.& -]+?)"
    r"(?=(?:['’]s\b|\s+(?:in|for|from|during|between|fy\s*\d|20\d{2})\b|[.?!,]|$))",
    re.IGNORECASE,
)
SEC_SCOPE_SLOT = re.compile(
    r"(?=(?:\b(?:what (?:was|is|were|are)|how much (?:was|is)|"
    r"calculate|compute|show(?: me)?|give me)\s+"
    rf"|\b{SCOPE_METRIC}\s*(?:,\s*(?:and\s+)?|\s+(?:and|or)\s+))"
    r"(?:(?:the\s+)?growth(?: percentage| rate)?\s+(?:in|of)\s+)?"
    r"(?:the\s+)?(?P<possessor>[\w&$., '-]{1,60}?)'s\s+"
    rf"(?:major |key |main )?{SCOPE_METRIC}\b"
    rf"|\b{SCOPE_METRIC}\s+(?:of|for)\s+"
    r"(?P<object>[\w&.$, -]{1,60}?)(?=\s+(?:in|for|during|from|fy\s*\d|20\d{2})\b|[?.!;]|$))",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Decision:
    context: ChatContext | None = None
    request: SearchRequest | None = None
    code: str | None = None
    text: str | None = None


def clarify(code: str, text: str, context: ChatContext | None = None) -> Decision:
    return Decision(context=context, code=code, text=text)


def short_reply(query: str) -> bool:
    residue = COMPANY_PATTERN.sub("", query)
    residue = YEAR_PATTERN.sub("", residue)
    residue = re.sub(
        r"\b(?:and|or|in|for|please|both|companies|all|selected|years|fy)\b",
        "",
        residue,
    )
    return not residue.strip(" ,.!?-–—")


def unsupported_company(query: str) -> str | None:
    if comparison := POSSESSIVE_COMPARISON.search(query):
        for slot in ("first", "second"):
            name = normalized(comparison[slot])
            if name not in COMPANIES and name not in COMPANY_PRONOUNS:
                return comparison[slot]
    for clause in CLAUSE_BREAK.split(query.replace("’", "'")):
        if EXPLANATION.search(normalized(clause)):
            continue
        # A metric ending one target can also introduce the next target.
        for match in SEC_SCOPE_SLOT.finditer(clause):
            slot = re.sub(
                r"\bor\b",
                "and",
                match["possessor"] or match["object"],
                flags=re.IGNORECASE,
            )
            for item in COMPANY_LIST_SEPARATOR.split(slot):
                label = re.sub(r"'s$", "", item.strip(" ,.$"), flags=re.IGNORECASE)
                key = normalized(label)
                if (
                    key
                    and key not in COMPANIES
                    and not re.search(
                        r"\b(?:they|their|this|that|the|our|its|both|selected|previous|prior|it)\b",
                        key,
                    )
                    and not YEAR_PATTERN.search(key)
                ):
                    return label
    if comparison_requested(query):
        slots, _ = comparison_companies(query)
        for label, name in slots:
            if name not in COMPANIES and name not in COMPANY_PRONOUNS:
                return label
    return None


def normalize_growth_requests(question: str) -> tuple[str, bool] | None:
    """Rewrite supported numeric growth phrasing and detect an unspecified growth metric."""
    if "growth" not in question.casefold():
        return question, False
    parts = re.split(f"({CLAUSE_BREAK.pattern})", question, flags=re.IGNORECASE)
    unspecified = False
    for index in range(0, len(parts), 2):
        clause = parts[index]
        base = normalized(clause)
        if "growth" not in base or EXPLANATION.search(base):
            continue
        outputs = requested_outputs(SearchRequest(query=clause[:1000]))
        mentions = list(METRIC_IN_TEXT.finditer(clause))
        metrics = outputs[0] if outputs else {match.lastgroup for match in mentions}
        edits = []
        attached = bool(metrics & {"revenue_yoy", "revenue_cagr"})
        for match in mentions:
            metric = match.lastgroup
            if metric not in metrics or RISK_CONTEXT.search(
                clause[: match.start()].casefold()
            ):
                continue
            prefix = GROWTH_BEFORE_METRIC.search(clause[: match.start()])
            suffix = GROWTH_AFTER_METRIC.match(clause, match.end())
            if not prefix and not suffix:
                continue
            attached = True
            if metric not in {"revenue", "revenue_yoy", "revenue_cagr"}:
                return None
            if prefix and metric == "revenue":
                edits.append(
                    (prefix.start(), match.end(), f"{prefix['owner']}revenue growth")
                )
            elif suffix and metric == "revenue":
                edits.append((match.start(), suffix.end(), "revenue growth"))
        for start, end, replacement in reversed(edits):
            clause = clause[:start] + replacement + clause[end:]
        parts[index] = clause
        unspecified |= not attached and bool(
            GROWTH.search(base)
            or re.search(r"\b(?:calculate|compute)\b.*\bgrowth\b", base)
        )
    return "".join(parts), unspecified


def document_follow_up(question: str, topic: str | None) -> str:
    if topic:
        return f"{question.rstrip(' ?.!')} about {topic}?"
    return question


def metric_label(metric: str) -> str:
    return {"revenue_yoy": "revenue growth", "revenue_cagr": "revenue CAGR"}.get(
        metric, metric.replace("_", " ")
    )


def replace_year(question: str, year: int) -> str:
    return re.sub(YEAR_PATTERN.pattern, f"FY{year}", question, flags=re.IGNORECASE)


def available_pairs(
    pairs: frozenset[tuple[str, int]], companies: set[str], years: set[int]
) -> frozenset[tuple[str, int]]:
    return frozenset(
        (company, year)
        for company, year in pairs
        if (not companies or company in companies) and (not years or year in years)
    )


def financial_decision(
    question: str,
    metric: NumericalMetric,
    candidates: frozenset[tuple[str, int]],
    companies: set[str],
    years: set[int],
    *,
    unresolved_growth_period: bool,
) -> Decision:
    possible_companies = companies or {company for company, _ in candidates}
    possible_years = years or {year for _, year in candidates}
    if unresolved_growth_period:
        possible_years = set()
    expected = 2 if metric == "revenue_cagr" else 1
    company_unclear = len(possible_companies) != 1
    year_unclear = len(possible_years) != expected
    if company_unclear or year_unclear:
        ctx = ChatContext(
            route="financial",
            companies=sorted(companies),
            years=sorted(years),
            metric=metric,
            pending=question,
        )
        if company_unclear and year_unclear:
            return clarify(
                "clarify_scope", "Which company and fiscal year should I use?", ctx
            )
        if company_unclear:
            return clarify("clarify_company", "Which company should I use?", ctx)
        label = (
            "Which fiscal years should I use as the start and end?"
            if expected == 2
            else "Which fiscal year should I use?"
        )
        return clarify("clarify_year", label, ctx)
    company = next(iter(possible_companies))
    ordered = sorted(possible_years)
    fiscal = (
        f"from FY{ordered[0]} to FY{ordered[1]}"
        if expected == 2
        else f"in FY{ordered[0]}"
    )
    label = metric_label(metric)
    return Decision(
        ChatContext(
            route="financial", companies=[company], years=ordered, metric=metric
        ),
        SearchRequest(query=f"{label} for {company} {fiscal}"),
    )


def growth_end_year(history: list[ChatContext], companies: set[str]) -> int | None:
    if len(history) < 2:
        return None
    recent = history[0]
    if (
        len(recent.companies) != 1
        or set(recent.companies) != companies
        or len(recent.years) != 1
    ):
        return None
    for item in history[1:]:
        if (
            item.route != "financial"
            or item.companies != recent.companies
            or item.metric != "revenue"
            or len(item.years) != 1
        ):
            break
        start, end = sorted((recent.years[0], item.years[0]))
        if start != end:
            return end if end - start == 1 else None
    return None


def interpret(
    message: str,
    pairs: frozenset[tuple[str, int]],
    history: list[ChatContext],
    *,
    proposal: ChatInterpretation | None = None,
    fallback_done: bool = False,
) -> Decision | None:
    query = normalized(message)
    previous = history[0] if history else None
    source_reply = bool(
        previous
        and previous.pending
        and (PDF_NAME.search(query) or SOURCE_REPLY.fullmatch(query.rstrip(" .?!")))
    )
    metric_reply = bool(
        previous and previous.pending and METRIC_PATTERN.fullmatch(query.rstrip(" .?!"))
    )
    resuming = bool(
        previous
        and previous.pending
        and (short_reply(query) or source_reply or metric_reply)
    )
    question = previous.pending if resuming else message
    base = normalized(question)
    follow_up = bool(previous and not resuming and FOLLOW_UP.search(query))
    if OTHER_DOMAIN.search(base) and not (PRIVATE.search(base) or SEC.search(base)):
        return clarify(
            "unsupported_question",
            "Ask about financial results, filings, or workspace documents.",
        )

    companies, years = mentioned_scope(base)
    companies_reply, years_reply = set(), set()
    if resuming:
        companies_reply, years_reply = mentioned_scope(query)
        companies = companies_reply or set(previous.companies) or companies
        years = years_reply or set(previous.years) or years
        if "both companies" in query:
            companies = {ticker for ticker, _ in pairs}
        if "all years" in query or "all selected years" in query:
            years = {year for _, year in pairs}

    source = None
    source_id = None
    explicit_pdf = bool(PRIVATE.search(base) or PDF_NAME.search(base))
    explicit_sec = bool(SEC.search(base))
    if source_reply:
        explicit_pdf = bool(PDF_NAME.search(query) or PRIVATE.search(query))
        explicit_sec = not explicit_pdf
        if PDF_NAME.search(query):
            question = f"{question[: max(1, 999 - len(message))]} {message}"[:1000]
    if explicit_pdf and explicit_sec:
        return clarify(
            "clarify_source",
            "Should I use SEC filings or uploaded PDFs for this question?",
            ChatContext(
                route="document",
                companies=sorted(companies),
                years=sorted(years),
                pending=question,
            ),
        )
    if explicit_pdf:
        source = "uploaded_pdf"
    elif explicit_sec:
        source = "sec_10k"
    elif previous and (
        FILE_REFERENCE.search(base)
        or (follow_up and previous.route == "document" and not companies and not years)
    ):
        source = previous.document_type
        source_id = previous.source_document_id
    elif FILE_REFERENCE.search(base):
        source = "uploaded_pdf"

    report_requested = bool(
        REPORT_REQUEST.search(base)
        or re.match(
            r"^(?:generate |prepare |write |create |produce )?(?:an? )?"
            r"(?:detailed |comparative |research )*report (?:on|about|for)\b",
            base,
        )
    )
    comparing = comparison_requested(base)
    growth_topic = False
    if source != "uploaded_pdf":
        unknown = unsupported_company(question)
        if unknown:
            return clarify(
                "out_of_scope",
                f"{unknown} is outside the supported company scope. Use a company selected in this workspace.",
            )
        if years.difference(FISCAL_YEARS) and (
            companies or source or not FILE_REFERENCE.search(base)
        ):
            return clarify(
                "out_of_scope",
                "Use fiscal years selected in this workspace from FY2022 through FY2024.",
            )
        if comparing and (references := list(COMPARISON_PRONOUN.finditer(question))):
            explicit_companies, _ = mentioned_scope(base)
            referents = (
                companies_reply
                if resuming
                else set(previous.companies)
                if previous and not previous.pending
                else set()
            )
            if len(references) != 1:
                return clarify(
                    "clarify_company", "Name the companies you want to compare."
                )
            if len(referents) != 1 or referents & explicit_companies:
                return clarify(
                    "clarify_company",
                    "Which company should I compare?",
                    ChatContext(
                        route="report",
                        companies=sorted(explicit_companies),
                        years=sorted(years),
                        pending=question,
                    ),
                )
            reference = references[0]
            ticker = next(iter(referents))
            possessive = (
                "'s"
                if reference["pronoun"].casefold() in {"its", "their", "theirs"}
                else ""
            )
            start, end = reference.span("pronoun")
            question = f"{question[:start]}{ticker}{possessive}{question[end:]}"
            companies = explicit_companies | referents
        growth = normalize_growth_requests(question)
        if growth is None:
            return clarify(
                "unsupported_question", "The supported growth calculations use revenue."
            )
        question, growth_topic = growth
        question = question[:1000]
        base = normalized(question)

    outputs = requested_outputs(SearchRequest(query=question))
    metrics, risks, topic_required = outputs or (set(), False, False)
    metric = next(iter(metrics)) if len(metrics) == 1 else None
    if metric_reply:
        metric = METRIC_PATTERN.fullmatch(query.rstrip(" .?!")).lastgroup
        if previous.route == "report":
            question = f"{question.rstrip(' ?.')} about {message.rstrip(' ?.')}"[:1000]
            metrics = {metric}
    if not metrics and not metric and not EXPLANATION.search(base) and not risks:
        match = METRIC_PATTERN.search(base)
        if match and (
            NUMERIC_REQUEST.search(base) or short_reply(METRIC_PATTERN.sub("", base))
        ):
            metric = match.lastgroup
    if source != "uploaded_pdf" and unsupported_metrics(base):
        return clarify(
            "unsupported_question",
            "That financial metric is unavailable. Ask for a supported metric or about evidence in a filing.",
        )

    inherited_route = previous.route if resuming else None
    if growth_topic and source != "uploaded_pdf":
        if not metric and previous and previous.metric in {"revenue", "revenue_yoy"}:
            metric = "revenue_yoy"
        if not metric:
            pending = ChatContext(
                route="financial",
                companies=sorted(companies),
                years=sorted(years),
                pending=question,
            )
            return clarify(
                "clarify_metric",
                "Which metric should I use to calculate growth?",
                pending,
            )
        if metric == "revenue":
            metric = "revenue_yoy"
        if metric not in {"revenue_yoy", "revenue_cagr"}:
            return clarify(
                "unsupported_question", "The supported growth calculations use revenue."
            )
    if metric == "revenue_cagr" and not comparing:
        years = {int(match.group(1)) for match in YEAR_PATTERN.finditer(base)} or years

    route: ChatRoute | None = None
    repeated_topic = False
    if source == "uploaded_pdf":
        if report_requested:
            return clarify(
                "unsupported_document_type",
                "Comparative reports use SEC evidence. Ask a document question to research an uploaded PDF.",
            )
        route = "document"
    elif (
        inherited_route == "report"
        or report_requested
        or len(metrics) > 1
        or (metrics and (risks or topic_required))
        or (comparing and (metrics or risks))
    ):
        route = "report"
    elif metric:
        route = "financial"
    elif inherited_route:
        route = inherited_route
        metric = previous.metric
        repeated_topic = route == "document"
    elif (
        (follow_up or short_reply(query)) and previous and not FILING_TOPIC.search(base)
    ):
        route = previous.route
        metric = previous.metric
        repeated_topic = True
    elif (
        SEC.search(base)
        or FILING_TOPIC.search(base)
        or (companies and EXPLANATION.search(base))
    ):
        route = "document"
    elif proposal and proposal.route in {"financial", "document"}:
        route = proposal.route
    elif proposal and proposal.route == "report" and comparing:
        route = "report"
    elif not fallback_done:
        return None

    if route is None:
        return clarify(
            "clarify_intent",
            "Which financial figure, filing topic, or document would you like to research?",
        )
    if route == "financial" and metric is None:
        return clarify(
            "clarify_metric",
            "Which financial figure or calculation would you like?",
            ChatContext(
                route=route,
                companies=sorted(companies),
                years=sorted(years),
                pending=question,
            ),
        )

    if (
        route != "report"
        and not companies
        and not years
        and source != "uploaded_pdf"
        and not previous
        and not re.search(r"\b(?:" + QUESTION_START + r")\b", base)
        and not metric
        and not explicit_sec
    ):
        return clarify(
            "clarify_intent",
            "What would you like to learn from the workspace documents?",
        )

    prior_companies = set(previous.companies) if previous else set()
    prior_years = set(previous.years) if previous else set()
    if route == "document" and source == "uploaded_pdf":
        ctx = ChatContext(
            route=route,
            companies=[],
            years=[],
            topic=question[:200],
            document_type=source,
            source_document_id=source_id,
        )
        return Decision(
            ctx,
            SearchRequest(
                query=document_follow_up(question, previous.topic)[:1000]
                if previous and repeated_topic
                else question,
                filters=Filters(document_type=source),
            ),
        )

    if previous and (
        follow_up
        or growth_topic
        or repeated_topic
        or (not companies and not years and route == "financial")
    ):
        companies = companies or prior_companies
        if not years and len(prior_years) == 1:
            years = prior_years
    if PREVIOUS.search(base):
        anchor = next(iter(prior_years)) if len(prior_years) == 1 else None
        if anchor is None:
            return clarify(
                "clarify_year", "Which fiscal year should I use as the reference?"
            )
        years = {anchor - 1}
    if growth_topic and not mentioned_scope(base)[1] and not resuming:
        year = growth_end_year(history, companies or prior_companies)
        years = {year} if year is not None else set()

    required = {(company, year) for company in companies for year in years}
    candidates = available_pairs(pairs, companies, years)
    if (required - pairs) or (not candidates and (companies or years)):
        return clarify(
            "out_of_scope", "Use companies and fiscal years selected in this workspace."
        )

    if route == "financial":
        return financial_decision(
            question,
            metric,
            candidates,
            companies,
            years,
            unresolved_growth_period=growth_topic and not years,
        )

    if companies or years:
        source = source or "sec_10k"
    if route == "report":
        companies = companies or {company for company, _ in candidates}
        years = years or {year for _, year in candidates}
        if repeated_topic and previous and previous.topic:
            question = previous.topic
            if len(years) == 1:
                question = replace_year(question, next(iter(years)))
            metrics, risks, topic_required = requested_outputs(
                SearchRequest(query=question)
            ) or (set(), False, False)
        if (
            not companies
            or not years
            or not (metrics or risks or topic_required or FILING_TOPIC.search(base))
        ):
            return clarify(
                "clarify_report",
                "Which financial metrics or filing topics should the report cover?",
                ChatContext(
                    route=route,
                    companies=sorted(companies),
                    years=sorted(years),
                    pending=question,
                ),
            )
        if len(metrics) > 1 and not (
            risks or topic_required or comparison_requested(normalized(question))
        ):
            outputs = " and ".join(
                metric_label(value) for value in CATALOG if value in metrics
            )
            names = " and ".join(sorted(companies))
            fiscal_years = " and ".join(f"FY{year}" for year in sorted(years))
            question = f"Compare {names} {outputs} in {fiscal_years}"
        if comparison := POSSESSIVE_COMPARISON.match(question):
            tail = re.sub(r"^['’]s\b", "", question[comparison.end() :])
            question = (
                f"Compare {comparison['first']} and {comparison['second']} "
                f"{comparison['topic']}{tail}"
            )[:1000]
        request = SearchRequest(
            query=question,
            filters=Filters(companies=sorted(companies), fiscal_years=sorted(years)),
        )
        try:
            request = prepare_report_request(request, pairs)
        except ResearchRouteMismatch as error:
            return clarify(
                error.code,
                "Specify the selected companies, fiscal years, and topics to compare.",
            )
        return Decision(
            ChatContext(
                route=route,
                companies=sorted(companies),
                years=sorted(years),
                topic=question[:200],
                document_type="sec_10k",
            ),
            request,
        )

    if previous and previous.topic and repeated_topic:
        question = previous.topic
        if len(companies) == 1:
            question = re.sub(
                COMPANY_PATTERN.pattern,
                next(iter(companies)),
                question,
                flags=re.IGNORECASE,
            )
        if len(years) == 1:
            question = replace_year(question, next(iter(years)))
    elif previous and follow_up and previous.route == "document":
        topic = re.sub(
            COMPANY_PATTERN.pattern, "", previous.topic or "", flags=re.IGNORECASE
        )
        topic = re.sub(YEAR_PATTERN.pattern, "", topic, flags=re.IGNORECASE).strip()
        question = document_follow_up(question, topic)
    if PREVIOUS.search(base) and years:
        question = PREVIOUS.sub(f"FY{next(iter(years))}", question)
    filters = Filters(
        companies=sorted(companies) or None,
        fiscal_years=sorted(years) or None,
        document_type=source,
    )
    return Decision(
        ChatContext(
            route=route,
            companies=sorted(companies),
            years=sorted(years),
            topic=question[:200],
            document_type=source,
        ),
        SearchRequest(query=question[:1000], filters=filters),
    )
