import asyncio
from uuid import UUID

import asyncpg
from kombu.exceptions import OperationalError as BrokerUnavailable
from redis.exceptions import RedisError
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.core.telemetry import record
from app.services.research_runs import Delivery, mark_published

TASK = "finresearch.research"
QUEUE = "finresearch_research"


def progress_channel(run_id: UUID) -> str:
    return f"finresearch:m6:progress:{run_id}"


def publish(delivery: Delivery) -> bool:
    try:
        from app.workers.celery_app import app

        with app.connection_for_write() as connection:
            app.send_task(
                TASK,
                args=[str(delivery.run_id), delivery.generation],
                queue=QUEUE,
                retry=False,
                connection=connection,
            )
    except (BrokerUnavailable, RedisError, OSError, ValueError):
        record("research_publish_unavailable", run_id=str(delivery.run_id))
        return False
    return True


async def dispatch(db: AsyncSession, delivery: Delivery) -> bool:
    if not await run_in_threadpool(publish, delivery):
        return False
    try:
        async with asyncio.timeout(2):
            await mark_published(db, delivery)
    except (
        OperationalError,
        PoolTimeout,
        asyncpg.PostgresConnectionError,
        OSError,
        TimeoutError,
    ):
        await db.rollback()
        record("research_publish_marker_unavailable", run_id=str(delivery.run_id))
    return True
