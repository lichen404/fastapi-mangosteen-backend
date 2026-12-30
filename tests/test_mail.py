import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiosmtplib.errors import SMTPAuthenticationError
from fastapi import HTTPException

from api.v1.endpoints.mail import EmailSchema, Mailer, send_validation_code


class MailTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.email = EmailSchema(email="test@example.com")
        self.redis = AsyncMock()
        self.client = self.enterContext(
            patch("api.v1.endpoints.mail.SMTP", autospec=True)
        ).return_value
        self.mailer = Mailer()
        self.addCleanup(self.mailer.close)
        self.request = SimpleNamespace(
            app=SimpleNamespace(state=SimpleNamespace(mailer=self.mailer))
        )
        self.client.port = 465
        self.client.is_connected = True
        self.client.noop.return_value.code = 250
        self.client.send_message.return_value = ({}, "OK queued as example-id")

    async def send(self):
        # Isolate the endpoint from the IP rate limiter.
        return await send_validation_code.__wrapped__(
            request=self.request, email=self.email, redis=self.redis
        )

    async def test_sender_comes_from_configuration(self):
        with patch("api.v1.endpoints.mail.settings") as config:
            config.MAIL_FROM = "sender@example.com"
            config.MAIL_PASSWORD = "test-only"
            await self.send()
        self.client.auth_login.assert_awaited_once_with(
            "sender@example.com", "test-only"
        )
        message = self.client.send_message.await_args.args[0]
        self.assertEqual(message["From"].addresses[0].addr_spec, "sender@example.com")

    async def test_reuses_live_session_and_releases_on_shutdown(self):
        with self.assertLogs("uvicorn.error.mail", level="INFO") as logs:
            await self.send()
            response = await self.send()
        self.assertEqual(response.status_code, 200)
        self.assertIn("queue=example-id", " ".join(logs.output))
        self.assertEqual(self.client.send_message.await_count, 2)
        self.client.auth_login.assert_awaited_once()
        self.client.noop.assert_awaited_once()
        self.redis.eval.assert_not_awaited()
        self.mailer.close()
        self.client.close.assert_called_once()

    async def test_reconnects_before_sending_if_idle_session_expired(self):
        await self.send()
        self.client.noop.side_effect = ConnectionError()
        await self.send()
        self.assertEqual(self.client.auth_login.await_count, 2)
        self.assertEqual(self.client.send_message.await_count, 2)

    async def test_connect_fallback_only_before_send(self):
        self.client.connect.side_effect = [ConnectionError(), None]
        with self.assertLogs("uvicorn.error.mail", level="WARNING"):
            await self.send()
        self.assertEqual(self.client.connect.await_count, 2)
        self.client.send_message.assert_awaited_once()

    async def test_auth_failure_redacts_details_and_cleans_up(self):
        self.client.auth_login.side_effect = SMTPAuthenticationError(
            535, "private server response"
        )
        with (
            self.assertLogs("uvicorn.error.mail", level="INFO") as logs,
            self.assertRaises(HTTPException) as err,
        ):
            await self.send()
        self.assertEqual(err.exception.status_code, 502)
        self.client.send_message.assert_not_awaited()
        self.redis.eval.assert_awaited_once()
        code = self.redis.set.await_args.args[1]
        self.assertEqual(
            self.redis.eval.await_args.args[1:], (1, self.email.email, code)
        )
        output = " ".join(logs.output) + err.exception.detail
        self.assertIn("status=535", output)
        self.assertIn("stage=auth", output)
        self.assertNotIn("private server response", output)
        self.assertNotIn(self.email.email, output)

    async def test_send_timeout(self):
        self.client.send_message.side_effect = TimeoutError()
        with (
            self.assertLogs("uvicorn.error.mail"),
            self.assertRaises(HTTPException) as err,
        ):
            await self.send()
        self.assertEqual(err.exception.status_code, 504)
        self.client.send_message.assert_awaited_once()
        self.redis.eval.assert_awaited_once()

    async def test_redis_unavailable(self):
        self.redis.set.side_effect = ConnectionError()
        with (
            self.assertLogs("uvicorn.error.mail"),
            self.assertRaises(HTTPException) as err,
        ):
            await self.send()
        self.assertEqual(err.exception.status_code, 503)
        self.client.connect.assert_not_awaited()
