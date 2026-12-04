import math
from pathlib import Path
from threading import Lock
from typing import Protocol
from uuid import UUID

from app.schemas.retrieval import Passage
from app.services.retrieval_errors import RetrievalUnavailable

RERANK_MODEL = "ms-marco-TinyBERT-L-2-v2"
MODEL_FILES = (
    "flashrank-TinyBERT-L-2-v2.onnx",
    "config.json",
    "tokenizer.json",
    "tokenizer_config.json",
    "special_tokens_map.json",
)


class Reranker(Protocol):
    def rank(self, query: str, passages: list[Passage]) -> list[UUID]: ...


class FlashRankReranker:
    def __init__(self, cache_dir: str) -> None:
        self.cache_dir = Path(cache_dir).expanduser() if cache_dir else None
        self._model = None
        self._lock = Lock()

    def rank(self, query: str, passages: list[Passage]) -> list[UUID]:
        try:
            import onnxruntime
            from flashrank import Ranker, RerankRequest

            with self._lock:
                if self._model is None:
                    if self.cache_dir is None or not all(
                        (self.cache_dir / RERANK_MODEL / filename).is_file()
                        for filename in MODEL_FILES
                    ):
                        raise RetrievalUnavailable

                    class ProvisionedRanker(Ranker):
                        def _download_model_files(self, model_name: str) -> None:
                            raise RetrievalUnavailable

                    onnxruntime.disable_telemetry_events()
                    self._model = ProvisionedRanker(
                        model_name=RERANK_MODEL,
                        cache_dir=str(self.cache_dir),
                        max_length=512,
                    )
            by_id = {
                str(passage.evidence_id): passage.evidence_id for passage in passages
            }
            model_input = [
                {"id": str(passage.evidence_id), "text": passage.content}
                for passage in passages
            ]
            results = self._model.rerank(
                RerankRequest(query=query, passages=model_input)
            )
            scores = {item["id"]: float(item["score"]) for item in results}
            if (
                len(results) != len(by_id)
                or scores.keys() != by_id.keys()
                or not all(math.isfinite(score) for score in scores.values())
            ):
                raise RetrievalUnavailable
            return [
                by_id[chunk]
                for chunk in sorted(by_id, key=lambda chunk: -scores[chunk])
            ]
        except Exception as exc:
            raise RetrievalUnavailable from exc
