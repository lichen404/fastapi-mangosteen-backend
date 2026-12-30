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
local value = redis.call('get', KEYS[1])
if value and string.sub(value, 1, 6) == ARGV[1] then
    return redis.call('del', KEYS[1])
end
return 0
"""


class EmailSchema(BaseModel):
    email: EmailStr = Field(max_length=128, examples=["user@example.com"])


def generate_verification_code() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def verification_message(recipient: str, code: str, trace: str) -> EmailMessage:
    message = EmailMessage()
    message["From"] = f"lichen <{settings.MAIL_FROM}>"
    message["To"] = recipient
    message["Subject"] = "山竹记账验证码"
    message["Date"] = formatdate(usegmt=True)
    message["Message-ID"] = f"<{trace}@{settings.MAIL_FROM.rsplit('@', 1)[1]}>"
    message.set_content(f"你正在登录山竹记账，验证码是{code}，验证码五分钟内有效。")

    return message


class Mailer:
    """Keep at most one authenticated idle connection per application worker."""

    def __init__(self):
        self.idle: SMTP | None = None
        self.timer: asyncio.TimerHandle | None = None

    def close(self):
        if self.timer:
            self.timer.cancel()
            self.timer = None
        if self.idle:
            self.idle.close()
            self.idle = None

    async def _take_idle(self) -> SMTP | None:
        # Detach before awaiting so concurrent sends never share a session.
        client, self.idle = self.idle, None
        self.close()
        if client is not None:
            try:
                if client.is_connected and (await client.noop(timeout=1)).code == 250:
                    return client
            except (SMTPException, OSError):
                pass
            except asyncio.CancelledError:
                client.close()
                raise
            client.close()
        return None

    async def _connect(self, trace: str) -> SMTP:
        # Fallback is only safe before authentication and message submission.
        for port in (465, 587):
            client = SMTP(
                hostname=SMTP_HOST,
                port=port,
                use_tls=port == 465,
                start_tls=port == 587,
                validate_certs=True,
                timeout=10,
            )
            try:
                async with asyncio.timeout(5):
                    await client.connect()
                    await client.ehlo()
                return client
            except (SMTPException, OSError) as exc:
                client.close()
                if port == 587:
                    raise
                logger.warning(
                    "smtp connect failed id=%s port=465 error=%s fallback=587",
                    trace,
                    type(exc).__name__,
                )
            except asyncio.CancelledError:
                client.close()
                raise
        raise RuntimeError("No SMTP port configured")

    async def send(self, message: EmailMessage, trace: str):
        start = monotonic()
        stage = "connect_tls"
        client = None
        try:
            async with asyncio.timeout(20):
                client = await self._take_idle()
                reused = client is not None
                if client is None:
                    client = await self._connect(trace)
                    stage = "auth"
                    await client.auth_login(settings.MAIL_FROM, settings.MAIL_PASSWORD)
                ready = monotonic()
                stage = "send"
                # Never automatically resend after DATA: a timeout can hide acceptance.
                refused, reply = await client.send_message(message)
                if refused:
                    raise SMTPRecipientsRefused(list(refused.values()))
            queue = re.search(
                r"(?:queued as |queue[ -]?id[=: ]+)([\w.-]+)", reply, re.IGNORECASE
            )
            end = monotonic()
            logger.info(
                "smtp accepted id=%s status=250 queue=%s port=%s reused=%s setup_ms=%d send_ms=%d elapsed_ms=%d",
                trace,
                queue[1] if queue else "-",
                client.port,
                reused,
                (ready - start) * 1000,
                (end - ready) * 1000,
                (end - start) * 1000,
            )
            if client.is_connected and self.idle is None:
                self.idle = client
                self.timer = asyncio.get_running_loop().call_later(120, self.close)
                client = None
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
                (monotonic() - start) * 1000,
            )
            raise
        finally:
            if client is not None:
                client.close()


@mail.post("/validation_codes", summary="发送验证码")
@limiter.limit("1/minute")
async def send_validation_code(
    request: Request, email: EmailSchema, redis: Annotated[Redis, Depends(get_redis)]
) -> JSONResponse:
    started = monotonic()
    trace = uuid4().hex
    code = generate_verification_code()
    try:
        await asyncio.wait_for(redis.set(email.email, code, ex=300), timeout=3)
    except (RedisError, OSError) as exc:
        logger.error("otp store failed id=%s error=%s", trace, type(exc).__name__)
        raise HTTPException(503, "验证码服务暂时不可用，请稍后重试") from None

    try:
        logger.info(
            "otp ready id=%s redis_ms=%d", trace, (monotonic() - started) * 1000
        )
        await request.app.state.mailer.send(
            verification_message(email.email, code, trace), trace
        )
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
