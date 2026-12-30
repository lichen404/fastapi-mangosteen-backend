import asyncio
import os
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from fastapi import HTTPException
from redis.asyncio import Redis
from redis.exceptions import RedisError

from api.v1.endpoints.login import VERIFY_CODE, Form, user_login
from api.v1.endpoints.mail import REMOVE_IF_CURRENT
from models import User


class LoginTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_successful_verification_creates_session(self):
        form = Form(email="qa@example.com", code="001234")
        redis = AsyncMock()
        redis.eval.side_effect = [-1, -2, 0, RedisError(), 1, 0]
        with patch.object(User, "get_or_create", new_callable=AsyncMock) as create:
            create.return_value = (User(id=1, email=form.email), True)
            for status in (400, 400, 404, 503):
                with self.assertRaises(HTTPException) as error:
                    await user_login(form, redis)
                self.assertEqual(error.exception.status_code, status)
            create.assert_not_called()
            token = await user_login(form, redis)
            self.assertTrue(token.jwt)
            with self.assertRaises(HTTPException):
                await user_login(form, redis)
            create.assert_awaited_once_with(email=form.email)
            redis.eval.assert_awaited_with(VERIFY_CODE, 1, form.email, "001234")


@unittest.skipUnless(
    os.getenv("TEST_REDIS_URL"), "Set TEST_REDIS_URL to run Redis integration tests"
)
class VerificationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.redis = Redis.from_url(
            os.environ["TEST_REDIS_URL"], socket_connect_timeout=2
        )
        self.addAsyncCleanup(self.redis.aclose)
        self.key = f"test:otp:{uuid4().hex}"
        self.assertTrue(await self.redis.set(self.key, "123456", ex=300, nx=True))
        self.addAsyncCleanup(self.remove_test_key)

    async def remove_test_key(self):
        await self.redis.delete(self.key)

    async def check(self, code):
        return await self.redis.eval(VERIFY_CODE, 1, self.key, code)

    async def test_consumed_once_across_concurrent_requests(self):
        results = await asyncio.gather(self.check("123456"), self.check("123456"))
        self.assertCountEqual(results, [0, 1])
        self.assertFalse(await self.redis.exists(self.key))

    async def test_attempt_limit_and_expiry(self):
        before = await self.redis.pttl(self.key)
        for _ in range(4):
            self.assertEqual(await self.check("000000"), -1)
        self.assertTrue(0 < await self.redis.pttl(self.key) <= before)
        self.assertEqual(await self.check("000000"), -2)
        self.assertEqual(await self.check("123456"), 0)

    async def test_cleanup_does_not_remove_newer_code(self):
        await self.check("000000")
        await self.redis.eval(REMOVE_IF_CURRENT, 1, self.key, "888888")
        self.assertEqual(await self.check("123456"), 1)
