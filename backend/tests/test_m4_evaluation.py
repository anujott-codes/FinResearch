import asyncio
from contextlib import asynccontextmanager
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.ai.evaluation import (
    Benchmark,
    EvaluationError,
    canonical_fingerprint,
    evaluate,
    resolve_labels,
)

MANIFEST = Path(__file__).parent / "fixtures/m4/questions.json"


class Snapshot:
    def __init__(self, rows):
        self.rows = rows
        self.queries = 0

    async def execute(self, statement):
        self.queries += 1
        return SimpleNamespace(all=lambda: self.rows)

    async def rollback(self):
        pass


@pytest.fixture
def corpus():
    benchmark = Benchmark.model_validate_json(MANIFEST.read_text())
    owner_id, collection_id = uuid4(), uuid4()
    rows = []
    for filing in benchmark.filings:
        document_id = uuid4()
        group = []
        for position, content in enumerate(("Labeled evidence.", "Unlabeled control.")):
            group.append(
                SimpleNamespace(
                    owner_id=owner_id,
                    index_version=6,
                    vector_config=benchmark.embedding_identity,
                    vector_collection_id=collection_id,
                    document_id=document_id,
                    document_type="sec_10k",
                    fiscal_year=filing.year,
                    accession_number=filing.accession,
                    source_url=filing.url,
                    file_hash="f" * 64,
                    published_config=benchmark.configuration,
                    eligible=True,
                    ticker=filing.ticker,
                    chunk_id=uuid4(),
                    position=position,
                    content=content,
                    content_hash=sha256(content.encode()).hexdigest(),
                    section="Business",
                    locator={"anchor": "business"},
                    parser_version=benchmark.parser,
                    chunker_version=benchmark.chunker,
                )
            )
        filing.chunks = len(group)
        filing.canonical_sha256 = canonical_fingerprint(
            (row.position, row.content_hash, row.section, row.locator) for row in group
        )
        for question in benchmark.questions:
            for label in question.labels:
                if label.accession == filing.accession:
                    label.content_sha256 = group[0].content_hash
                    label.section, label.anchor = (
                        group[0].section,
                        group[0].locator["anchor"],
                    )
        rows.extend(group)
    return benchmark, rows


def test_resolve_labels_accepts_raw_drift_and_workspace_local_ids(corpus):
    async def run():
        benchmark, rows = corpus
        session = Snapshot(rows)
        _, _, first, filings = await resolve_labels(session, uuid4(), benchmark)
        assert session.queries == 1
        assert all(
            f["observed_original_sha256"] != f["original_sha256"] for f in filings
        )
        for row in rows:
            row.document_id = document_ids.setdefault(row.document_id, uuid4())
            row.chunk_id = uuid4()
            row.file_hash = "e" * 64
        _, _, second, _ = await resolve_labels(Snapshot(rows), uuid4(), benchmark)
        assert first.keys() == second.keys()
        assert all(not first[q].intersection(second[q]) for q in first)
        assert (
            sum(bool(ids) for ids in first.values())
            == sum(bool(ids) for ids in second.values())
            == 18
        )

    document_ids = {}
    asyncio.run(run())


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ("unlabeled_text", "Canonical fingerprint differs"),
        ("section", "Canonical fingerprint differs"),
        ("locator", "Canonical fingerprint differs"),
        ("position", "Noncontiguous chunk positions"),
        ("bad_hash", "Incorrect stored text hash"),
        ("configuration", "incompatible configuration"),
        ("missing", "found 0"),
        ("extra", "Unexpected filing"),
        ("duplicate", "Duplicate published filing"),
        ("private", "published private"),
        ("label", "Unresolved label"),
    ],
)
def test_resolve_labels_rejects_corpus_drift(corpus, change, message):
    benchmark, rows = corpus
    unlabeled = rows[1]
    match change:
        case "unlabeled_text":
            unlabeled.content = "Changed unlabeled evidence."
            unlabeled.content_hash = sha256(unlabeled.content.encode()).hexdigest()
        case "section":
            unlabeled.section = "Changed heading"
        case "locator":
            unlabeled.locator = {"anchor": "other", "page": 2}
        case "position":
            unlabeled.position = 2
        case "bad_hash":
            unlabeled.content = "Changed without updating its hash"
        case "configuration":
            unlabeled.parser_version = "other"
        case "missing":
            del rows[:2]
        case "extra":
            rows.append(SimpleNamespace(**vars(unlabeled)))
            rows[-1].accession_number = "unexpected-filing"
        case "duplicate":
            rows.append(SimpleNamespace(**vars(unlabeled)))
            rows[-1].document_id = uuid4()
        case "private":
            rows.append(SimpleNamespace(**vars(unlabeled)))
            rows[-1].document_type = "uploaded_pdf"
        case "label":
            benchmark.questions[0].labels[0].content_sha256 = "0" * 64
    with pytest.raises(EvaluationError, match=message):
        asyncio.run(resolve_labels(Snapshot(rows), uuid4(), benchmark))


def test_validate_only_never_opens_hosted_clients(corpus, tmp_path, monkeypatch):
    benchmark, rows = corpus
    manifest = tmp_path / "questions.json"
    manifest.write_text(benchmark.model_dump_json())
    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setenv("RETRIEVAL_ENABLED", "false")

    @asynccontextmanager
    async def session():
        yield Snapshot(rows)

    @asynccontextmanager
    async def sessions():
        yield session

    def unexpected(*args):
        pytest.fail("Validation opened a hosted client")

    monkeypatch.setattr("app.ai.evaluation.standalone_sessions", sessions)
    monkeypatch.setattr("app.ai.evaluation.retrieval_resources", unexpected)
    report = asyncio.run(
        evaluate(
            SimpleNamespace(
                questions=manifest, workspace_id=uuid4(), validate_only=True
            )
        )
    )
    assert (report["status"], report["filing_count"], report["chunk_count"]) == (
        "validated",
        6,
        12,
    )
    assert report["positive_questions"] == 18
