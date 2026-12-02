import asyncio
import gzip
from datetime import date

import httpx
import pytest
from m3_support import fixture_response
from redis.exceptions import ConnectionError as RedisConnectionError

from app.services.ingestion_errors import IngestionError
from app.services.sec import Filing, SECClient, filing_rows, original_filing


class MemoryCache:
    def __init__(self):
        self.data = {}
        self.requests = 0
        self.available = True

    async def set(self, *_args, **options):
        assert options == {"nx": True, "px": 500}
        if not self.available:
            raise RedisConnectionError
        self.requests += 1
        return True

    async def hmget(self, slot, _fields):
        return self.data.get(slot, (None, None))

    def pipeline(self, *, transaction):
        assert transaction
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    def hset(self, key, *, mapping):
        self.data[key] = (mapping["url"].encode(), mapping["data"])

    def expire(self, _key, ttl):
        assert ttl == 86400

    async def execute(self):
        return None


def test_sec_limits_cache_and_both_hosts():
    async def run():
        redis = MemoryCache()

        def response(request):
            assert (
                request.headers["user-agent"]
                == "FinResearch fixtures fixtures@example.test"
            )
            assert request.headers["accept-encoding"] == "identity"
            return fixture_response(request)

        async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as http:
            sec = SECClient(http, redis, "FinResearch fixtures fixtures@example.test")
            filings = await sec.filings("0000320193", date(2022, 1, 1))
            assert await sec.facts("0000320193")
            assert await sec.facts("0000320193")
            assert await sec.original(original_filing(filings, "AAPL", 2024))
            assert redis.requests == 3
            redis.available = False
            assert await sec.facts("0000320193")
            with pytest.raises(IngestionError, match="sec_limiter_unavailable"):
                await sec.facts("0000789019")

    asyncio.run(run())


@pytest.mark.parametrize(
    ("status", "headers", "content", "code"),
    [
        (429, {"Retry-After": "60"}, b"", "sec_unavailable"),
        (403, {}, b"", "sec_blocked"),
        (302, {"Location": "http://localhost"}, b"", "sec_invalid_payload"),
        (200, {"Content-Type": "application/json"}, b"123456", "sec_payload_too_large"),
        (
            200,
            {"Content-Type": "application/json", "Content-Encoding": "gzip"},
            gzip.compress(b"12345"),
            "sec_invalid_payload",
        ),
    ],
)
def test_response_classification(status, headers, content, code):
    async def run():
        def response(_request):
            return httpx.Response(status, headers=headers, content=content)

        async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as http:
            sec = SECClient(
                http, MemoryCache(), "FinResearch fixtures fixtures@example.test"
            )
            with pytest.raises(IngestionError, match=code) as raised:
                await sec._fetch("https://data.sec.gov/example", 5)
            if status == 429:
                assert raised.value.retryable and raised.value.retry_after == 60

    asyncio.run(run())


def test_invalid_filing_paths_and_misaligned_metadata():
    filing = Filing(
        "0000320193",
        "0000320193-24-000123",
        "10-K",
        date(2024, 9, 28),
        date(2024, 11, 1),
        "../filing.htm",
    )
    with pytest.raises(IngestionError, match="sec_invalid_payload"):
        _ = filing.url
    with pytest.raises(IngestionError, match="sec_invalid_payload"):
        filing_rows(
            "0000320193",
            {
                "accessionNumber": [],
                "form": ["10-K"],
                "reportDate": [],
                "filingDate": [],
                "primaryDocument": [],
            },
        )
