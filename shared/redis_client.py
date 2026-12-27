import redis.asyncio as redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import ConnectionError

from shared.settings import settings


def connect_redis() -> redis.Redis:
    return redis.from_url(
        settings.redis_url,
        socket_connect_timeout=settings.redis_connect_timeout_seconds,
        socket_timeout=settings.redis_timeout_seconds,
        # One retry, for a connection that was closed while idle. Never after a timeout:
        # the first try may have worked, and a team could be charged twice.
        retry=Retry(NoBackoff(), 1, supported_errors=(ConnectionError,)),
    )
