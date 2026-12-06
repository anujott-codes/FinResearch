import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import BinaryIO, Protocol

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from starlette.concurrency import run_in_threadpool

from app.core.config import StorageSettings


class StorageUnavailable(Exception):
    pass


class StoredObjectInvalid(Exception):
    pass


class ObjectStorage(Protocol):
    async def put(
        self, key: str, stream: BinaryIO, size: int, content_type: str
    ) -> None: ...
    async def delete(self, key: str) -> None: ...
    async def get(self, key: str, maximum: int) -> bytes: ...


StorageFactory = Callable[[], AbstractAsyncContextManager[ObjectStorage]]


async def storage_call[T](operation: Callable[[], T]) -> T:
    # A cancelled request must keep its stream and workspace lock until the SDK stops.
    worker = asyncio.create_task(run_in_threadpool(operation))
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        while not worker.done():
            try:
                await asyncio.wait({worker})
            except asyncio.CancelledError:
                continue
        if not worker.cancelled():
            worker.exception()
        raise


class S3Storage:
    def __init__(self, settings: StorageSettings) -> None:
        self.bucket = settings.storage_bucket
        local = settings.storage_mode == "minio"
        connection = (
            {
                "endpoint_url": settings.storage_endpoint_url,
                "aws_access_key_id": settings.storage_access_key_id.get_secret_value(),
                "aws_secret_access_key": settings.storage_secret_access_key.get_secret_value(),
            }
            if local
            else {}
        )
        self.client = boto3.client(
            "s3",
            region_name=settings.storage_region,
            config=Config(
                s3={"addressing_style": "path"} if local else None,
                connect_timeout=3,
                read_timeout=10,
                retries={"mode": "standard", "total_max_attempts": 2},
                request_checksum_calculation="when_required",
                response_checksum_validation="when_required",
            ),
            **connection,
        )

    async def put(
        self, key: str, stream: BinaryIO, size: int, content_type: str
    ) -> None:
        try:
            await storage_call(
                lambda: self.client.put_object(
                    Bucket=self.bucket,
                    Key=key,
                    Body=stream,
                    ContentLength=size,
                    ContentType=content_type,
                )
            )
        except (BotoCoreError, ClientError, OSError) as exc:
            raise StorageUnavailable from exc

    async def delete(self, key: str) -> None:
        try:
            await storage_call(
                lambda: self.client.delete_object(Bucket=self.bucket, Key=key)
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "NoSuchKey":
                raise StorageUnavailable from exc
        except (BotoCoreError, OSError) as exc:
            raise StorageUnavailable from exc

    async def get(self, key: str, maximum: int) -> bytes:
        def read() -> bytes:
            response = self.client.get_object(Bucket=self.bucket, Key=key)
            body = response["Body"]
            try:
                if response["ContentLength"] > maximum:
                    raise StoredObjectInvalid
                data = body.read(maximum + 1)
                if len(data) > maximum or len(data) != response["ContentLength"]:
                    raise StoredObjectInvalid
                return data
            finally:
                body.close()

        try:
            return await storage_call(read)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in {"NoSuchKey", "404"}:
                raise StoredObjectInvalid from exc
            raise StorageUnavailable from exc
        except (BotoCoreError, OSError) as exc:
            raise StorageUnavailable from exc


@asynccontextmanager
async def open_storage() -> AsyncIterator[ObjectStorage]:
    try:
        storage = S3Storage(StorageSettings())
    except (ValueError, BotoCoreError, ClientError, OSError) as exc:
        raise StorageUnavailable from exc
    try:
        yield storage
    finally:
        storage.client.close()
