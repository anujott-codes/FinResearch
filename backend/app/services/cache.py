import json
from contextlib import asynccontextmanager
from hashlib import sha256

from pydantic import TypeAdapter, ValidationError
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.telemetry import record

CACHE_TIMEOUT = 0.15
MAX_VALUE_BYTES = 128 * 1024


@asynccontextmanager
async def redis_client(url):
    async with Redis.from_url(
        url.get_secret_value(),
        socket_connect_timeout=CACHE_TIMEOUT,
        socket_timeout=CACHE_TIMEOUT,
        max_connections=64,
    ) as client:
        yield client


def cache_key(kind: str, *parts) -> str:
    canonical = json.dumps(parts, separators=(",", ":"), sort_keys=True, default=str)
    return f"finresearch:m6:cache:v1:{kind}:{sha256(canonical.encode()).hexdigest()}"


class Cache:
    def __init__(self, redis: Redis) -> None:
        self.redis = redis

    async def get[T](self, key: str, schema: TypeAdapter[T]) -> T | None:
        try:
            value = await self.redis.get(key)
            if value is not None and len(value) <= MAX_VALUE_BYTES:
                result = schema.validate_json(value)
                record("cache_read", cache="hit", phase=key.split(":")[4])
                return result
        except (RedisError, ValidationError):
            pass
        record("cache_read", cache="miss", phase=key.split(":")[4])
        return None

    async def put[T](
        self, key: str, schema: TypeAdapter[T], value: T, ttl: int
    ) -> None:
        encoded = schema.dump_json(value)
        if len(encoded) <= MAX_VALUE_BYTES:
            try:
                await self.redis.set(key, encoded, ex=ttl)
            except RedisError:
                record("cache_write", cache="unavailable", phase=key.split(":")[4])
