import json
from hashlib import sha256
from pathlib import Path

import httpx

FIXTURES = Path(__file__).parent / "fixtures" / "m3"
MANIFEST = json.loads((FIXTURES / "manifest.json").read_text())


def fixture_response(request: httpx.Request) -> httpx.Response:
    url = str(request.url)
    for row in MANIFEST:
        cik = row["cik"]
        ticker = row["ticker"].lower()
        if url == row["url"]:
            return httpx.Response(
                200,
                content=(FIXTURES / row["fixture"]).read_bytes(),
                headers={"Content-Type": "text/html"},
            )
        if url == f"https://data.sec.gov/submissions/CIK{cik}.json":
            return httpx.Response(
                200,
                content=(FIXTURES / f"{ticker}-submissions.json").read_bytes(),
                headers={"Content-Type": "application/json"},
            )
        if url == f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json":
            return httpx.Response(
                200,
                content=(FIXTURES / f"{ticker}-companyfacts.json").read_bytes(),
                headers={"Content-Type": "application/json"},
            )
    return httpx.Response(404)


class TestEmbedder:
    __test__ = False
    identity = "test:sha256:8:v1"
    dimensions = 8

    async def embed(self, contents, title):
        return [
            [(value + 1) / 256 for value in sha256(text.encode()).digest()[:8]]
            for text in contents
        ]


def text_pdf() -> bytes:
    parts = [b"%PDF-1.4\n"]
    offsets = [0]
    text = b"BT /F1 12 Tf 10 50 Td (Private PDF fixture text on page one) Tj ET"
    objects = (
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 400 72] /Contents 4 0 R "
            b"/Resources << /Font << /F1 5 0 R >> >> >>"
        ),
        f"<< /Length {len(text)} >>\nstream\n".encode() + text + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    )
    for index, obj in enumerate(objects, 1):
        offsets.append(sum(map(len, parts)))
        parts.append(f"{index} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = sum(map(len, parts))
    parts.append(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode())
    parts.extend(f"{offset:010d} 00000 n \n".encode() for offset in offsets[1:])
    parts.append(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return b"".join(parts)
