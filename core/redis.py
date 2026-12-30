import os

from fastapi import Request
from redis.asyncio import Redis


def create_redis() -> Redis:
    host = (
        "my-redis-container"
        if os.getenv("ENVIRONMENT") == "production"
        else "localhost"
    )
    return Redis(host=host, socket_connect_timeout=3, socket_timeout=3)


def get_redis(request: Request) -> Redis:
    return request.app.state.redis
