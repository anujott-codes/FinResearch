import asyncio
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from email.utils import parsedate_to_datetime
from hashlib import sha256
from typing import Any

import httpx
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.services.ingestion_errors import IngestionError

DATA = "https://data.sec.gov"
ARCHIVES = "https://www.sec.gov/Archives/edgar/data"
JSON_LIMIT = 32 * 1024 * 1024
HTML_LIMIT = 16 * 1024 * 1024
CACHE_TTL = 86_400
CACHE_KEYS = 16
CIK = re.compile(r"[0-9]{10}")
ACCESSION = re.compile(r"[0-9]{10}-[0-9]{2}-[0-9]{6}")
FILENAME = re.compile(
    r"[A-Za-z0-9][A-Za-z0-9_.-]{0,239}\.html?", re.ASCII | re.IGNORECASE
)
HISTORY = re.compile(r"CIK[0-9]{10}-submissions-[0-9]{3}\.json")
FISCAL_END = {
    "AAPL": (
        date(2021, 9, 25),
        date(2022, 9, 24),
        date(2023, 9, 30),
        date(2024, 9, 28),
    ),
    "MSFT": tuple(date(year, 6, 30) for year in range(2021, 2025)),
}


def retry_after(header: str | None) -> float:
    if not header:
        return 0
    if header.isascii() and header.isdecimal() and len(header) <= 10:
        return float(header)
    try:
        deadline = parsedate_to_datetime(header)
        return max(0, (deadline - datetime.now(UTC)).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return 0


def companyfacts_url(cik: str) -> str:
    if not CIK.fullmatch(cik):
        raise IngestionError("sec_invalid_payload")
    return f"{DATA}/api/xbrl/companyfacts/CIK{cik}.json"


@dataclass(frozen=True)
class Filing:
    cik: str
    accession: str
    form: str
    report_date: date
    filed_date: date
    primary_document: str

    @property
    def url(self) -> str:
        if (
            not CIK.fullmatch(self.cik)
            or not ACCESSION.fullmatch(self.accession)
            or not FILENAME.fullmatch(self.primary_document)
            or ".." in self.primary_document
        ):
            raise IngestionError("sec_invalid_payload")
        return f"{ARCHIVES}/{int(self.cik)}/{self.accession.replace('-', '')}/{self.primary_document}"


def filing_rows(cik: str, rows: dict[str, Any]) -> dict[str, Filing]:
    fields = ("accessionNumber", "form", "reportDate", "filingDate", "primaryDocument")
    try:
        columns = [rows[name] for name in fields]
        if not all(isinstance(column, list) for column in columns):
            raise ValueError
        filings: dict[str, Filing] = {}
        for accession, form, report, filed, primary in zip(*columns, strict=True):
            if form not in ("10-K", "10-K/A"):
                continue
            filing = Filing(
                cik,
                accession,
                form,
                date.fromisoformat(report),
                date.fromisoformat(filed),
                primary,
            )
            _ = filing.url
            if filing.filed_date <= filing.report_date or (
                accession in filings and filings[accession] != filing
            ):
                raise ValueError
            filings[accession] = filing
        return filings
    except (KeyError, TypeError, ValueError) as exc:
        raise IngestionError("sec_invalid_payload") from exc


def original_filing(filings: dict[str, Filing], ticker: str, year: int) -> Filing:
    end = FISCAL_END[ticker][year - 2021]
    candidates = [
        f for f in filings.values() if f.form == "10-K" and f.report_date == end
    ]
    if not candidates:
        raise IngestionError("sec_filing_missing")
    return min(candidates, key=lambda filing: (filing.filed_date, filing.accession))


class SECClient:
    def __init__(self, http: httpx.AsyncClient, redis: Redis, user_agent: str) -> None:
        self.http = http
        self.redis = redis
        self.headers = {"User-Agent": user_agent, "Accept-Encoding": "identity"}

    async def _limit(self) -> None:
        try:
            while not await self.redis.set(
                "finresearch:sec:rate:v1", b"1", nx=True, px=500
            ):
                await asyncio.sleep(0.5)
        except RedisError as exc:
            raise IngestionError("sec_limiter_unavailable", retryable=True) from exc

    async def _fetch(self, url: str, maximum: int, *, html: bool = False) -> bytes:
        try:
            async with asyncio.timeout(30):
                await self._limit()
                async with self.http.stream(
                    "GET", url, headers=self.headers
                ) as response:
                    status = response.status_code
                    if status == 429 or status >= 500:
                        raise IngestionError(
                            "sec_unavailable",
                            retryable=True,
                            retry_after=retry_after(
                                response.headers.get("retry-after")
                            ),
                        )
                    if status == 403:
                        raise IngestionError("sec_blocked")
                    if status == 404:
                        raise IngestionError("sec_filing_missing")
                    expected = (
                        {"text/html", "application/xhtml+xml"}
                        if html
                        else {"application/json"}
                    )
                    if (
                        status != 200
                        or response.headers.get("content-type", "")
                        .split(";")[0]
                        .strip()
                        .lower()
                        not in expected
                        or response.headers.get("content-encoding", "identity").lower()
                        != "identity"
                    ):
                        raise IngestionError("sec_invalid_payload")
                    payload = bytearray()
                    async for part in response.aiter_bytes(64 * 1024):
                        if len(payload) + len(part) > maximum:
                            raise IngestionError("sec_payload_too_large")
                        payload.extend(part)
                    return bytes(payload)
        except (httpx.TransportError, TimeoutError) as exc:
            raise IngestionError("sec_unavailable", retryable=True) from exc

    async def _json[T](self, url: str, validate: Callable[[Any], T]) -> T:
        slot = int.from_bytes(sha256(url.encode()).digest()[:4]) % CACHE_KEYS
        slot_key = f"finresearch:sec:slot:v1:{slot}"
        try:
            cached_url, cached = await self.redis.hmget(slot_key, ["url", "data"])
            if cached_url != url.encode():
                cached = None
        except RedisError:
            cached = None
        if cached is not None and len(cached) <= JSON_LIMIT:
            try:
                return validate(json.loads(cached, parse_float=Decimal))
            except (IngestionError, UnicodeError, ValueError):
                pass
        data = await self._fetch(url, JSON_LIMIT)
        try:
            value = validate(json.loads(data, parse_float=Decimal))
        except (ValueError, UnicodeError) as exc:
            raise IngestionError("sec_invalid_payload") from exc
        try:
            # Fixed buckets cap cache cardinality across recent and historical data.
            async with self.redis.pipeline(transaction=True) as pipe:
                pipe.hset(slot_key, mapping={"url": url, "data": data})
                pipe.expire(slot_key, CACHE_TTL)
                await pipe.execute()
        except RedisError:
            pass
        return value

    async def filings(self, cik: str, earliest: date) -> dict[str, Filing]:
        if not CIK.fullmatch(cik):
            raise IngestionError("sec_invalid_payload")

        def recent(data: Any) -> tuple[dict[str, Filing], list[dict]]:
            try:
                if int(data["cik"]) != int(cik):
                    raise ValueError
                submissions = data["filings"]
                history = submissions["files"]
                if not isinstance(history, list):
                    raise TypeError
                return filing_rows(cik, submissions["recent"]), history
            except (KeyError, TypeError, ValueError) as exc:
                raise IngestionError("sec_invalid_payload") from exc

        filings, history = await self._json(f"{DATA}/submissions/CIK{cik}.json", recent)
        try:
            for item in history:
                if date.fromisoformat(item["filingTo"]) < earliest:
                    continue
                name = item["name"]
                if not HISTORY.fullmatch(name) or not name.startswith(f"CIK{cik}-"):
                    raise ValueError
                additional = await self._json(
                    f"{DATA}/submissions/{name}", lambda rows: filing_rows(cik, rows)
                )
                if any(
                    key in filings and filings[key] != info
                    for key, info in additional.items()
                ):
                    raise ValueError
                filings.update(additional)
        except (KeyError, TypeError, ValueError) as exc:
            raise IngestionError("sec_invalid_payload") from exc
        return filings

    async def facts(self, cik: str) -> dict:
        def validate(data: Any) -> dict:
            try:
                if int(data["cik"]) != int(cik) or not isinstance(
                    data["facts"]["us-gaap"], dict
                ):
                    raise ValueError
                return data["facts"]["us-gaap"]
            except (KeyError, TypeError, ValueError) as exc:
                raise IngestionError("sec_invalid_payload") from exc

        return await self._json(companyfacts_url(cik), validate)

    async def original(self, filing: Filing) -> bytes:
        content = await self._fetch(filing.url, HTML_LIMIT, html=True)
        if not re.search(rb"<(?:html|body)\b", content[:65536], re.IGNORECASE):
            raise IngestionError("sec_invalid_payload")
        return content
