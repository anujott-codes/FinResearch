import re
from collections.abc import Iterator
from dataclasses import dataclass
from io import BytesIO

import pdfplumber
from lxml import etree
from pdfminer.pdfdocument import PDFEncryptionError, PDFPasswordIncorrect
from pdfminer.pdfparser import PDFSyntaxError
from pdfminer.psparser import PSEOF
from pdfplumber.utils.exceptions import MalformedPDFException, PdfminerException

from app.services.ingestion_errors import IngestionError

MAX_PAGES = 200
MAX_TEXT_BYTES = 1024 * 1024
HTML_PARSER_VERSION = "lxml-html-3"
PDF_PARSER_VERSION = "pdfplumber-1"
HTML_HEADINGS = tuple(f"h{level}" for level in range(1, 7))
HTML_BLOCKS = {
    *HTML_HEADINGS,
    "p",
    "div",
    "li",
    "pre",
    "body",
    "table",
    "ul",
    "ol",
    "main",
    "section",
    "article",
    "header",
    "footer",
    "aside",
    "nav",
}
ITEM = re.compile(r"^item\s+\d+[a-z]?\s*[.\u2013:\-]", re.IGNORECASE)
UNITS = re.compile(
    r"\b(?:in|amounts in|dollars in) (?:millions|billions|thousands)\b", re.IGNORECASE
)
ANCHOR = re.compile(r"[A-Za-z0-9_.:-]{1,256}")


@dataclass(frozen=True)
class Block:
    text: str
    section: str | None
    locator: dict[str, str | int]
    table_header: str = ""


def clean(value: str) -> str:
    return " ".join(value.replace("\x00", "").split())


def tag_name(element: etree._Element) -> str:
    if not isinstance(element.tag, str):
        return ""
    return element.tag.rsplit("}", 1)[-1].lower()


def source_anchor(node: etree._Element) -> str | None:
    targets = (node.get("id"), node.get("name") if tag_name(node) == "a" else None)
    return next(
        (target for target in targets if target and ANCHOR.fullmatch(target)), None
    )


def leading_inline_anchor(element: etree._Element) -> str | None:
    for event, node in etree.iterwalk(element, events=("start", "end")):
        if event == "start":
            if tag_name(node) == "a" and (target := source_anchor(node)):
                return target
            if clean(node.text or ""):
                break
        elif node is not element and clean(node.tail or ""):
            break
    return None


def bounded_blocks(blocks) -> list[Block]:
    result = []
    size = 0
    for block in blocks:
        size += len(block.text.encode()) + len(block.table_header.encode())
        if size > MAX_TEXT_BYTES:
            raise IngestionError("document_extraction_limit")
        if block.text:
            result.append(block)
    if not result:
        raise IngestionError("document_text_missing")
    return result


def html_table_rows(table: etree._Element) -> tuple[list[str], list[str]]:
    headers = []
    rows = []
    fallback = False
    for row in table.xpath(".//tr"):
        cells = row.xpath("./th|./td")
        line = " | ".join(clean(" ".join(cell.itertext())) for cell in cells).strip(
            " |"
        )
        if not line:
            continue
        scopes = {
            cell.get("scope", "").strip().lower()
            for cell in cells
            if tag_name(cell) == "th"
        }
        row_header = bool(scopes & {"row", "rowgroup"})
        if not row_header and (
            tag_name(row.getparent()) == "thead"
            or scopes & {"col", "colgroup"}
            or (not rows and all(tag_name(cell) == "th" for cell in cells))
        ):
            headers.append(line)
        else:
            if not rows and not headers:
                fallback = len(cells) > 1 and all(
                    tag_name(cell) == "td" for cell in cells
                )
            rows.append(line)
    if not headers and fallback:
        headers.append(rows.pop(0))
    return headers, rows


def html_blocks(original: bytes) -> list[Block]:
    try:
        root = etree.fromstring(
            original,
            etree.HTMLParser(
                no_network=True, recover=True, huge_tree=False, remove_comments=True
            ),
        )
    except etree.LxmlError as exc:
        raise IngestionError("unsupported_html") from exc
    if root is None:
        raise IngestionError("unsupported_html")
    for node in tuple(root.iter()):
        name = tag_name(node)
        style = (node.get("style") or "").replace(" ", "").lower()
        if (
            name in {"head", "script", "style", "ix:header", "ix:hidden", "noscript"}
            or "display:none" in style
            or "visibility:hidden" in style
            or node.get("hidden") is not None
        ):
            parent = node.getparent()
            if parent is not None:
                previous = node.getprevious()
                if node.tail:
                    if previous is None:
                        parent.text = (parent.text or "") + node.tail
                    else:
                        previous.tail = (previous.tail or "") + node.tail
                parent.remove(node)

    # Identify block descendants before emitting text so a wrapper never
    # absorbs headings or tables, even through several intervening elements.
    containers = set()
    for node in reversed(list(root.iter())):
        parent = node.getparent()
        if parent is not None and (tag_name(node) in HTML_BLOCKS or node in containers):
            containers.add(parent)

    section = None
    section_anchor = None
    pending_anchor = None
    units = ""

    def emit(
        value: str,
        node: etree._Element,
        wrapper_anchor: str | None,
        anchor: str | None = None,
    ) -> Block | None:
        nonlocal section, section_anchor, pending_anchor, units
        if not value:
            if anchor:
                pending_anchor = anchor
            return None
        if tag_name(node) in HTML_HEADINGS or (
            len(value) <= 180 and ITEM.match(value) and not node.xpath(".//a[@href]")
        ):
            section = value[:256]
            section_anchor = anchor or pending_anchor or wrapper_anchor
            units = ""
        target = anchor or pending_anchor or section_anchor or wrapper_anchor
        pending_anchor = None
        if len(value) <= 180 and UNITS.search(value):
            units = value
        return Block(value, section, {"anchor": target} if target else {})

    def walk(node: etree._Element, wrapper_anchor: str | None) -> Iterator[Block]:
        nonlocal pending_anchor
        name = tag_name(node)
        anchor = source_anchor(node)
        if name == "table":
            headers, rows = html_table_rows(node)
            context = "\n".join(filter(None, (units, *headers)))
            if rows or context:
                target = anchor or pending_anchor or section_anchor or wrapper_anchor
                pending_anchor = None
                locator = {"anchor": target} if target else {}
                if rows:
                    yield Block("\n".join(rows), section, locator, context)
                else:
                    yield Block(context, section, locator)
            return
        if name in HTML_HEADINGS or node not in containers:
            value = clean(" ".join(node.itertext()))
            if block := emit(
                value, node, wrapper_anchor, anchor or leading_inline_anchor(node)
            ):
                yield block
            return

        context_anchor = anchor or wrapper_anchor
        fragments = [node.text or ""]
        inline_anchor = None

        def flush() -> Block | None:
            nonlocal inline_anchor
            block = emit(
                clean(" ".join(fragments)), node, context_anchor, inline_anchor
            )
            fragments.clear()
            inline_anchor = None
            return block

        for child in node:
            if child in containers or tag_name(child) in HTML_BLOCKS:
                if block := flush():
                    yield block
                yield from walk(child, context_anchor)
            else:
                content = " ".join(child.itertext())
                target = leading_inline_anchor(child)
                if target and not clean(content):
                    if block := flush():
                        yield block
                    pending_anchor = target
                else:
                    if (
                        target
                        and inline_anchor is None
                        and not any(clean(part) for part in fragments)
                    ):
                        inline_anchor = target
                    fragments.append(content)
            fragments.append(child.tail or "")
        if block := flush():
            yield block

    return bounded_blocks(walk(root, None))


def pdf_blocks(original: bytes) -> list[Block]:
    def walk():
        with pdfplumber.open(BytesIO(original)) as pdf:
            if pdf.doc.encryption:
                raise IngestionError("unsupported_pdf")
            if len(pdf.pages) > MAX_PAGES:
                raise IngestionError("document_extraction_limit")
            for page in pdf.pages:
                try:
                    # Limit layout work before table extraction on unusually dense pages.
                    if len(page.chars) > 60_000 or len(page.edges) > 3_000:
                        raise IngestionError("document_extraction_limit")
                    locator = {"page": page.page_number}
                    value = clean(page.extract_text() or "")
                    if value:
                        yield Block(value, None, locator)
                    for table in page.extract_tables():
                        rows = [
                            " | ".join(clean(cell or "") for cell in row).strip(" |")
                            for row in table
                            if sum(bool(cell) for cell in row) >= 2
                        ]
                        if len(rows) >= 2:
                            yield Block("\n".join(rows[1:]), None, locator, rows[0])
                finally:
                    page.close()

    try:
        return bounded_blocks(walk())
    except (
        PDFSyntaxError,
        PDFPasswordIncorrect,
        PDFEncryptionError,
        PSEOF,
        MalformedPDFException,
        PdfminerException,
        ValueError,
        TypeError,
    ) as exc:
        raise IngestionError("unsupported_pdf") from exc
