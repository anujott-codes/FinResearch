from contextlib import AsyncExitStack, asynccontextmanager

import httpx

from app.ai.research_model import GeminiResearchModel
from app.core.config import ResearchSettings, RetrievalSettings
from app.services.cache import Cache
from app.services.retrieval import retrieval_resources


@asynccontextmanager
async def research_resources(cache: Cache | None):
    async with AsyncExitStack() as stack:
        retrieval = model = None
        try:
            settings = RetrievalSettings()
        except ValueError:
            pass
        else:
            retrieval = await stack.enter_async_context(
                retrieval_resources(settings, cache)
            )
        try:
            research = ResearchSettings()
        except ValueError:
            pass
        else:
            key = research.gemini_api_key.get_secret_value().strip()
            if research.research_hosted_enabled and research.research_model and key:
                http = await stack.enter_async_context(
                    httpx.AsyncClient(timeout=10, trust_env=False)
                )
                model = GeminiResearchModel(http, key, research.research_model)
        yield retrieval, model
