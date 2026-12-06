from hashlib import sha256
from hmac import digest
from ipaddress import ip_address

from fastapi import HTTPException, Request
from redis.exceptions import RedisError

WINDOW_MS = 60_000
LIMIT = """
local denied = 0
for i, key in ipairs(KEYS) do
    local count = redis.call('INCR', key)
    if count == 1 then redis.call('PEXPIRE', key, ARGV[1]) end
    if count > tonumber(ARGV[i+1]) then
        denied = math.max(denied, redis.call('PTTL', key))
    end
end
return denied
"""


async def check_limits(
    request: Request, buckets: dict[str, int], *, production: bool = False
) -> None:
    settings = request.app.state.operations
    if not (settings.m6_rate_limits_enabled or production):
        return
    keys = [f"finresearch:m6:limit:{key}" for key in buckets]
    try:
        delay = await request.app.state.control.eval(
            LIMIT, len(keys), *keys, WINDOW_MS, *buckets.values()
        )
    except RedisError:
        raise HTTPException(503, {"code": "limiter_unavailable"}) from None
    if delay > 0:
        raise HTTPException(
            429,
            {"code": "rate_limited"},
            headers={"Retry-After": str((delay + 999) // 1000)},
        )


async def login_limits(
    request: Request, email: str, signing_key: bytes, *, production: bool
) -> None:
    host = request.client.host if request.client else ""
    try:
        source = ip_address(host).compressed
    except ValueError:
        source = "unknown"
    settings = request.app.state.operations
    account = digest(signing_key, email.encode(), "sha256").hex()
    ip = sha256(source.encode()).hexdigest()
    await check_limits(
        request,
        {
            f"login:ip:{ip}": settings.m6_login_ip_limit,
            f"login:account:{account}": settings.m6_login_account_limit,
        },
        production=production,
    )


async def owner_limit(
    request: Request, owner_id, bucket: str, *, production: bool
) -> None:
    settings = request.app.state.operations
    limit = getattr(settings, f"m6_{bucket}_limit")
    await check_limits(request, {f"{bucket}:{owner_id}": limit}, production=production)
