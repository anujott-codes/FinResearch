import logging
from collections.abc import Sequence

from kombu.exceptions import OperationalError
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.services.ingestion_jobs import Dispatch, mark_published

TASK_NAME = "finresearch.ingest"
MAX_COUNTDOWN = 120
logger = logging.getLogger(__name__)


def publish(messages: Sequence[Dispatch]) -> list[Dispatch]:
    if not messages:
        return []
    from app.workers.celery_app import app

    published = []
    with app.connection_for_write() as connection:
        for message in messages:
            if message.countdown > MAX_COUNTDOWN:
                continue
            try:
                app.send_task(
                    TASK_NAME,
                    args=[str(message.job_id), message.generation],
                    countdown=message.countdown or None,
                    connection=connection,
                    retry=False,
                )
            except (OperationalError, RedisError, OSError):
                logger.warning(
                    "Ingestion publication unavailable",
                    extra={"job_id": str(message.job_id)},
                )
                break
            published.append(message)
    return published


async def dispatch_jobs(db: AsyncSession, messages: Sequence[Dispatch]) -> None:
    for message in await run_in_threadpool(publish, messages):
        await mark_published(db, message)
