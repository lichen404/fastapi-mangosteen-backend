from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from redis.asyncio import Redis
from redis.exceptions import RedisError

from core import create_access_token
from core.redis import get_redis
from models import User

from .mail import EmailSchema

login = APIRouter(tags=["认证相关"])

# Redis serializes the check, attempt counter and consumption across workers.
# A fresh six-digit value starts a new attempt budget with the original TTL.
VERIFY_CODE = """
local value = redis.call('get', KEYS[1])
if not value then return 0 end
if string.sub(value, 1, 6) == ARGV[1] then
    redis.call('del', KEYS[1])
    return 1
end
local failures = (tonumber(string.sub(value, 8)) or 0) + 1
local ttl = redis.call('pttl', KEYS[1])
if failures >= 5 or ttl <= 0 then
    redis.call('del', KEYS[1])
    return -2
end
redis.call('psetex', KEYS[1], ttl, string.sub(value, 1, 6) .. ':' .. failures)
return -1
"""


class Token(BaseModel):
    jwt: str


class Form(EmailSchema):
    code: str = Field(pattern=r"^[0-9]{6}$")


@login.post("/session", summary="登录")
async def user_login(form: Form, redis: Annotated[Redis, Depends(get_redis)]):
    try:
        result = await redis.eval(VERIFY_CODE, 1, form.email, form.code)
    except RedisError:
        raise HTTPException(503, "验证码服务暂时不可用，请稍后重试") from None
    if result == -2:
        raise HTTPException(400, "验证码错误次数过多，请重新获取")
    if result == -1:
        raise HTTPException(400, "验证码错误")
    if result != 1:
        raise HTTPException(404, "请先获取验证码")
    user, _ = await User.get_or_create(email=form.email)
    return Token(jwt=create_access_token({"user_id": user.pk}))
