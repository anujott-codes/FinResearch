import asyncio
import re
from collections import Counter, OrderedDict
from collections.abc import Callable, Iterable
from math import log1p
from uuid import UUID
from weakref import WeakValueDictionary

from app.schemas.retrieval import CanonicalPassage
from app.services.retrieval_errors import RetrievalUnavailable

MAX_CHUNKS = 12_000
CANDIDATES = 20
TOKEN = re.compile(r"[^\W_]+")
CorpusKey = tuple[UUID, int]
SparseCorpus = dict[UUID, Counter[str]]
CanonicalRows = tuple[CanonicalPassage, ...]


def terms(text: str) -> list[str]:
    return TOKEN.findall(text.casefold())


def tokenize(rows: tuple[CanonicalPassage, ...]) -> SparseCorpus:
    return {
        row.passage.evidence_id: Counter(terms(row.passage.content)) for row in rows
    }


def bm25(corpus: SparseCorpus, eligible: Iterable[UUID], query: str) -> list[UUID]:
    query_terms = set(terms(query))
    if not query_terms:
        return []
    documents = {chunk: corpus[chunk] for chunk in eligible}
    lengths = {chunk: tf.total() for chunk, tf in documents.items()}
    total_length = sum(lengths.values())
    if not total_length:
        return []
    average = total_length / len(documents)
    df: Counter[str] = Counter()
    for tf in documents.values():
        df.update(query_terms.intersection(tf))
    idf = {
        term: log1p((len(documents) - count + 0.5) / (count + 0.5))
        for term, count in df.items()
    }
    scores = {}
    for chunk, tf in documents.items():
        matches = query_terms.intersection(tf)
        if matches:
            normalization = 1.2 * (0.25 + 0.75 * lengths[chunk] / average)
            scores[chunk] = sum(
                idf[term] * 2.2 * tf[term] / (tf[term] + normalization)
                for term in sorted(matches)
            )
    return sorted(scores, key=lambda chunk: (-scores[chunk], chunk))[:CANDIDATES]


def fuse(dense: list[UUID], sparse: list[UUID]) -> list[UUID]:
    scores: dict[UUID, float] = {}
    for ranks in (dense, sparse):
        for rank, chunk in enumerate(dict.fromkeys(ranks), start=1):
            scores[chunk] = scores.get(chunk, 0.0) + 1 / (60 + rank)
    return sorted(scores, key=lambda chunk: (-scores[chunk], chunk))


class RankingRuntime:
    """Process-local sparse corpus and CPU work shared by interactive requests."""

    def __init__(self) -> None:
        self.slots = asyncio.Semaphore(2)
        self.cache: OrderedDict[
            CorpusKey, tuple[tuple[CanonicalPassage, ...], SparseCorpus]
        ] = OrderedDict()
        self.build_locks: WeakValueDictionary[UUID, asyncio.Lock] = (
            WeakValueDictionary()
        )
        self.pending: dict[
            CorpusKey, tuple[CanonicalRows, asyncio.Task[SparseCorpus]]
        ] = {}

    async def run[T](self, operation: Callable[[], T]) -> T:
        await self.slots.acquire()
        job = asyncio.create_task(asyncio.to_thread(operation))

        def release(completed: asyncio.Task[T]) -> None:
            self.slots.release()
            if not completed.cancelled():
                completed.exception()

        job.add_done_callback(release)
        return await asyncio.shield(job)

    def lookup(self, key: CorpusKey) -> tuple[CanonicalRows, SparseCorpus] | None:
        workspace, version = key
        for old in [
            entry
            for entry in self.cache
            if entry[0] == workspace and entry[1] < version
        ]:
            del self.cache[old]
        cached = self.cache.get(key)
        if cached is not None:
            self.cache.move_to_end(key)
        return cached

    def lock(self, workspace_id: UUID) -> asyncio.Lock:
        return self.build_locks.setdefault(workspace_id, asyncio.Lock())

    def building(self, key: CorpusKey) -> CanonicalRows | None:
        pending = self.pending.get(key)
        return pending[0] if pending is not None else None

    async def build(
        self, key: CorpusKey, rows: tuple[CanonicalPassage, ...]
    ) -> SparseCorpus:
        cached = self.lookup(key)
        if cached is not None:
            return cached[1]
        pending = self.pending.get(key)
        if pending is None:
            if len(self.pending) >= 2:
                raise RetrievalUnavailable
            task = asyncio.create_task(self._build(key, rows))
            pending = self.pending[key] = (rows, task)
            task.add_done_callback(self._observe)
        return await asyncio.shield(pending[1])

    @staticmethod
    def _observe(task: asyncio.Task[SparseCorpus]) -> None:
        if not task.cancelled():
            task.exception()

    async def _build(
        self, key: CorpusKey, rows: tuple[CanonicalPassage, ...]
    ) -> SparseCorpus:
        try:
            sparse = await self.run(lambda: tokenize(rows))
            workspace, version = key
            if any(
                other == workspace and existing > version
                for other, existing in self.cache
            ):
                return sparse
            for stale in [k for k in self.cache if k[0] == workspace]:
                del self.cache[stale]
            self.cache[key] = (rows, sparse)
            while (
                len(self.cache) > 2
                or sum(len(entry[0]) for entry in self.cache.values()) > MAX_CHUNKS
            ):
                self.cache.popitem(last=False)
            return sparse
        finally:
            del self.pending[key]
