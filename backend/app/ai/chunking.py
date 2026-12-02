from collections.abc import Iterator
from dataclasses import dataclass
from hashlib import sha256
from uuid import UUID, uuid5

from app.ai.parsing import Block
from app.services.ingestion_errors import IngestionError

CHUNK_SIZE = 1500
OVERLAP = 150
MAX_CHUNKS = 1000
CHUNKER_VERSION = "section-page-1"


@dataclass(frozen=True)
class Chunk:
    id: UUID
    position: int
    content: str
    content_hash: str
    section: str | None
    locator: dict[str, str | int]


def config_id(parser: str, embedding: str) -> str:
    return sha256(f"{parser}|{CHUNKER_VERSION}|{embedding}".encode()).hexdigest()


def pieces(content: str, size: int) -> Iterator[str]:
    start = 0
    while start < len(content):
        end = min(start + size, len(content))
        if end < len(content):
            boundary = max(
                content.rfind(" ", start + size // 2, end),
                content.rfind("\n", start + size // 2, end),
            )
            if boundary != -1:
                end = boundary
        if value := content[start:end].strip():
            yield value
        if end == len(content):
            break
        start = end - OVERLAP


def table_pieces(content: str, size: int) -> Iterator[str]:
    group = []
    length = 0
    for row in content.splitlines():
        if group and length + len(row) + 1 > size:
            yield "\n".join(group)
            group = []
            length = 0
        if len(row) > size:
            yield from pieces(row, size)
        elif row:
            length += len(row) + bool(group)
            group.append(row)
    if group:
        yield "\n".join(group)


def make_chunks(
    document_id: UUID, digest: str, config: str, blocks: list[Block]
) -> list[Chunk]:
    def segments():
        pending = ""
        previous = None
        for block in blocks:
            key = (block.section, block.locator)
            if pending and (
                key != previous
                or block.table_header
                or len(pending) + len(block.text) > CHUNK_SIZE
            ):
                yield pending, *previous, ""
                pending = ""
            if block.table_header or len(block.text) >= CHUNK_SIZE:
                yield block.text, block.section, block.locator, block.table_header
            else:
                pending = f"{pending}\n{block.text}".strip()
            previous = key
        if pending:
            yield pending, *previous, ""

    chunks = []
    for content, section, locator, header in segments():
        if len(header) >= CHUNK_SIZE // 2:
            raise IngestionError("document_extraction_limit")
        if header:
            parts = table_pieces(content, CHUNK_SIZE - len(header) - 1)
        else:
            parts = pieces(content, CHUNK_SIZE)
        for part in parts:
            text = f"{header}\n{part}" if header else part
            position = len(chunks)
            if position >= MAX_CHUNKS:
                raise IngestionError("document_extraction_limit")
            chunks.append(
                Chunk(
                    uuid5(document_id, f"{digest}|{config}|{position}"),
                    position,
                    text,
                    sha256(text.encode()).hexdigest(),
                    section,
                    locator,
                )
            )
    return chunks
