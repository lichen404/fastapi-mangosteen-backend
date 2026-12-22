import asyncio
import logging
import re
import secrets
from email.message import EmailMessage
from email.utils import formatdate
from time import monotonic
from typing import Annotated
from uuid import uuid4

from aiosmtplib import SMTP
from aiosmtplib.errors import SMTPException, SMTPRecipientsRefused
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, EmailStr, Field
from redis.asyncio import Redis
from redis.exceptions import RedisError
from slowapi import Limiter
from slowapi.util import get_remote_address

from core import settings
from core.redis import get_redis

mail = APIRouter(tags=["发送邮件"])
limiter = Limiter(key_func=get_remote_address)
logger = logging.getLogger("uvicorn.error.mail")
SMTP_HOST = "smtp.qq.com"

# A newer request may have already replaced the code.
REMOVE_IF_CURRENT = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('del', KEYS[1])
end
return 0
"""


class EmailSchema(BaseModel):
    email: EmailStr = Field(examples=["user@example.com"])


def generate_verification_code() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


async def send_code(recipient: str, code: str, trace: str) -> None:
    message = EmailMessage()
    message["From"] = f"lichen <{settings.MAIL_FROM}>"
    message["To"] = recipient
    message["Subject"] = "山竹记账验证码"
    message["Date"] = formatdate(usegmt=True)
    message["Message-ID"] = f"<{trace}@{settings.MAIL_FROM.rsplit('@', 1)[1]}>"
    message.set_content(f"你正在登录山竹记账，验证码是{code}，验证码五分钟内有效。")

    client = SMTP(
        hostname=SMTP_HOST, port=587, start_tls=True, validate_certs=True, timeout=10
    )
    started = monotonic()
    stage = "connect_tls"
    logger.info(
        "smtp start id=%s host=%s domain=%s",
        trace,
        SMTP_HOST,
        recipient.rsplit("@", 1)[1],
    )
    try:
        async with asyncio.timeout(25):
            await client.connect()
            stage = "auth"
            # QQ disconnects after a failed AUTH. Avoid masking its 535 with
            # a second authentication attempt on the closed connection.
            await client.ehlo()
            await client.auth_login(settings.MAIL_FROM, settings.MAIL_PASSWORD)
            stage = "send"
            refused, reply = await client.send_message(message)
            if refused:
                raise SMTPRecipientsRefused(list(refused.values()))
        # Only log an identifiable queue token, never the raw server reply.
        queue = re.search(
            r"(?:queued as |queue[ -]?id[=: ]+)([\w.-]+)", reply, re.IGNORECASE
        )
        logger.info(
            "smtp accepted id=%s status=250 queue=%s elapsed_ms=%d",
            trace,
            queue[1] if queue else "-",
            (monotonic() - started) * 1000,
        )
    except Exception as exc:
        reason = (
            exc.recipients[0]
            if isinstance(exc, SMTPRecipientsRefused) and exc.recipients
            else exc
        )
        logger.error(
            "smtp failed id=%s stage=%s error=%s status=%s elapsed_ms=%d",
            trace,
            stage,
            type(exc).__name__,
            getattr(reason, "code", "-"),
            (monotonic() - started) * 1000,
        )
        raise
    finally:
        try:
            if client.is_connected:
                await client.quit(timeout=2)
        except (SMTPException, OSError) as exc:
            # QUIT cannot undo a successful DATA response.
            logger.warning("smtp quit failed id=%s error=%s", trace, type(exc).__name__)
        finally:
            client.close()


@mail.post("/validation_codes", summary="发送验证码")
@limiter.limit("1/minute")
async def send_validation_code(
    request: Request, email: EmailSchema, redis: Annotated[Redis, Depends(get_redis)]
) -> JSONResponse:
    trace = uuid4().hex
    code = generate_verification_code()
    try:
        await asyncio.wait_for(redis.set(email.email, code, ex=300), timeout=3)
    except (RedisError, OSError) as exc:
        logger.error("otp store failed id=%s error=%s", trace, type(exc).__name__)
        raise HTTPException(503, "验证码服务暂时不可用，请稍后重试") from None

    try:
        await send_code(email.email, code, trace)
    except (SMTPException, OSError, ValueError) as exc:
        try:
            await asyncio.wait_for(
                redis.eval(REMOVE_IF_CURRENT, 1, email.email, code), timeout=3
            )
        except (RedisError, OSError) as cleanup:
            logger.error(
                "otp cleanup failed id=%s error=%s", trace, type(cleanup).__name__
            )
        if isinstance(exc, TimeoutError):
            raise HTTPException(504, "邮件发送超时，请稍后重试") from None
        raise HTTPException(502, "验证码发送失败，请稍后重试") from None

    return JSONResponse({"message": "邮件服务器已接受发送请求", "request_id": trace})
