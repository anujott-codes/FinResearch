import asyncio
import json
from hashlib import sha256
from uuid import uuid4

import httpx
import pytest
from m3_support import FIXTURES, MANIFEST, text_pdf

from app.ai.chunking import CHUNK_SIZE, config_id, make_chunks
from app.ai.embeddings import (
    GEMINI_DIMENSIONS,
    GEMINI_IDENTITY,
    GeminiEmbedder,
    check_vectors,
)
from app.ai.parsing import HTML_PARSER_VERSION, Block, html_blocks, pdf_blocks
from app.services.ingestion_errors import IngestionError


def test_html_fixture_locations_and_table_units():
    for row in MANIFEST:
        data = (FIXTURES / row["fixture"]).read_bytes()
        assert sha256(data).hexdigest() == row["fixture_sha256"]
        blocks = html_blocks(data)
        assert all("Hidden XBRL fixture marker" not in block.text for block in blocks)
        table = next(block for block in blocks if block.table_header)
        assert table.locator == {"anchor": "financial-statements"}
        assert table.section == "Item 8. Financial Statements"
        assert "millions" in table.table_header
        assert "Total liabilities" in table.text


@pytest.mark.parametrize("container", ["body", "div"])
def test_html_lower_level_headings_keep_order_and_anchors(container):
    markup = (
        f"<{container}><h4 id='income'>Income statement</h4>"
        "<h5 id='balance'>Balance sheet</h5><h6 id='cash'>Cash flows</h6>"
        f"</{container}>"
    ).encode()
    expected = [
        Block("Income statement", "Income statement", {"anchor": "income"}),
        Block("Balance sheet", "Balance sheet", {"anchor": "balance"}),
        Block("Cash flows", "Cash flows", {"anchor": "cash"}),
    ]
    assert html_blocks(markup) == expected
    with_text = markup.replace(b"</h5>", b"</h5><p>Assets and liabilities.</p>")
    assert html_blocks(with_text) == [
        *expected[:2],
        Block("Assets and liabilities.", "Balance sheet", {"anchor": "balance"}),
        expected[2],
    ]


def test_html_semantic_wrappers_preserve_sections_through_chunking():
    markup = (
        b"<main><article><section><h4 id='income'>Income</h4>"
        b"<p>Operating income</p></section><section id='balance'>"
        b"<h4>Balance</h4><p>Total assets</p></section></article></main>"
    )
    blocks = html_blocks(markup)
    assert blocks == [
        Block("Income", "Income", {"anchor": "income"}),
        Block("Operating income", "Income", {"anchor": "income"}),
        Block("Balance", "Balance", {"anchor": "balance"}),
        Block("Total assets", "Balance", {"anchor": "balance"}),
    ]
    chunks = make_chunks(
        uuid4(), sha256(markup).hexdigest(), HTML_PARSER_VERSION, blocks
    )
    assert [(c.content, c.section, c.locator) for c in chunks] == [
        ("Income\nOperating income", "Income", {"anchor": "income"}),
        ("Balance\nTotal assets", "Balance", {"anchor": "balance"}),
    ]


@pytest.mark.parametrize("attribute", ["id", "name"])
def test_html_accepts_leading_inline_anchor_in_heading(attribute):
    markup = f"<h4><span><a {attribute}='income'></a></span>Income</h4><p>Operating income</p>"
    assert html_blocks(markup.encode()) == [
        Block("Income", "Income", {"anchor": "income"}),
        Block("Operating income", "Income", {"anchor": "income"}),
    ]


def test_html_mixed_wrapper_text_stays_in_order():
    markup = b"<div>Intro <strong>before</strong><h4 id='income'>Income</h4>After <em>the heading</em>.</div>"
    assert html_blocks(markup) == [
        Block("Intro before", None, {}),
        Block("Income", "Income", {"anchor": "income"}),
        Block("After the heading .", "Income", {"anchor": "income"}),
    ]


def test_html_heading_anchor_precedence_and_missing_targets():
    markup = b"""
        <section id="wrapper"><a name="before"></a>
          <h4 id="explicit"><a id="inline"></a>Income</h4><p>Operating income</p>
          <a name="later"></a><h4>Balance</h4><p>Total assets</p>
        </section>
        <section>
          <h4 id="bad target"><a hidden id="hidden"></a>Cash flows<a id="late"></a></h4>
          <p>Operating cash</p>
        </section>
    """
    assert html_blocks(markup) == [
        Block("Income", "Income", {"anchor": "explicit"}),
        Block("Operating income", "Income", {"anchor": "explicit"}),
        Block("Balance", "Balance", {"anchor": "later"}),
        Block("Total assets", "Balance", {"anchor": "later"}),
        Block("Cash flows", "Cash flows", {}),
        Block("Operating cash", "Cash flows", {}),
    ]


def test_html_standalone_sec_item_anchor_stays_with_section():
    markup = b"<a name='statements'></a><div>Item 8. Financial Statements</div><p>Operating income</p>"
    assert html_blocks(markup) == [
        Block(
            "Item 8. Financial Statements",
            "Item 8. Financial Statements",
            {"anchor": "statements"},
        ),
        Block(
            "Operating income", "Item 8. Financial Statements", {"anchor": "statements"}
        ),
    ]


@pytest.mark.parametrize(
    "header_markup",
    [
        "<thead><tr><th>Metric</th><th>FY2024</th></tr></thead>",
        "<tr><th scope='col'>Metric</th><th scope='col'>FY2024</th></tr>",
        "<tr><th>Metric</th><th>FY2024</th></tr>",
        "<tr><td>Metric</td><td>FY2024</td></tr>",
    ],
)
def test_html_column_headers_and_units_repeat_with_every_data_row(header_markup):
    rows = [(f"Metric {number:03}", f"{number:,}") for number in range(100, 400)]
    data = "".join(
        f"<tr><th scope='{'row' if number % 2 else 'rowgroup'}'>{label}</th>"
        f"<td>{value}</td></tr>"
        for number, (label, value) in enumerate(rows)
    )
    markup = (
        '<h4 id="statements">Financial statements</h4><p>Amounts in millions.</p>'
        f"<table>{header_markup}<tbody>{data}</tbody></table>"
    ).encode()
    blocks = html_blocks(markup)
    table = blocks[-1]
    expected_rows = [f"{label} | {value}" for label, value in rows]
    assert table.text.splitlines() == expected_rows
    assert table.table_header.splitlines() == [
        "Amounts in millions.",
        "Metric | FY2024",
    ]
    document_id = uuid4()
    digest = sha256(markup).hexdigest()
    current = config_id(HTML_PARSER_VERSION, GEMINI_IDENTITY)
    prior = config_id("lxml-html-2", GEMINI_IDENTITY)
    chunks = make_chunks(document_id, digest, current, blocks)
    assert chunks == make_chunks(document_id, digest, current, html_blocks(markup))
    assert {c.id for c in chunks}.isdisjoint(
        c.id for c in make_chunks(document_id, digest, prior, blocks)
    )
    table_chunks = [
        c for c in chunks if c.content.startswith(table.table_header + "\n")
    ]
    assert len(table_chunks) > 1
    assert [
        row for chunk in table_chunks for row in chunk.content.splitlines()[2:]
    ] == expected_rows
    assert all(
        c.locator == {"anchor": "statements"} and len(c.content) <= CHUNK_SIZE
        for c in table_chunks
    )


def test_html_row_labels_alone_do_not_create_a_column_header():
    (table,) = html_blocks(
        b"<table><tr><th scope='row'>Income</th><td>30</td></tr>"
        b"<tr><th scope='row'>Assets</th><td>200</td></tr></table>"
    )
    assert table.text == "Income | 30\nAssets | 200"
    assert table.table_header == ""


def test_pdf_text_locators_and_textless_input(pdf_bytes):
    blocks = pdf_blocks(text_pdf())
    assert blocks[0].locator == {"page": 1}
    assert "Private PDF fixture text" in blocks[0].text
    with pytest.raises(IngestionError, match="document_text_missing"):
        pdf_blocks(pdf_bytes)
    with pytest.raises(IngestionError, match="unsupported_pdf"):
        pdf_blocks(b"invalid PDF")


def test_repeat_table_headers_and_chunk_ids():
    doc_id = uuid4()
    blocks = [
        Block("revenue and income\n" * 300, "Statements", {"page": 1}, "USD millions")
    ]
    first = make_chunks(doc_id, "abc", "cfg", blocks)
    assert len(first) > 2
    assert first == make_chunks(doc_id, "abc", "cfg", blocks)
    assert first[0].id != make_chunks(doc_id, "abc", "cfg2", blocks)[0].id
    assert all(
        c.content.startswith("USD millions\n") and len(c.content) <= CHUNK_SIZE
        for c in first
    )


def test_gemini_batch_one_request_entry_per_chunk():
    def response(request):
        assert request.url.path.endswith("/gemini-embedding-2:batchEmbedContents")
        body = json.loads(request.content)["requests"]
        assert len(body) == 2
        assert [item["content"]["parts"][0]["text"] for item in body] == [
            "title: none | text: first",
            "title: none | text: second",
        ]
        assert all(item["outputDimensionality"] == GEMINI_DIMENSIONS for item in body)
        return httpx.Response(
            200,
            json={"embeddings": [{"values": [0.25] * 768}, {"values": [0.5] * 768}]},
        )

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as http:
            result = await GeminiEmbedder(http, "fixture-key").embed(
                ["first", "second"], None
            )
            check_vectors(result, 2, GEMINI_DIMENSIONS)
        with pytest.raises(IngestionError, match="embedding_invalid_response"):
            check_vectors([[float("inf")]], 1, 1)

    asyncio.run(run())
