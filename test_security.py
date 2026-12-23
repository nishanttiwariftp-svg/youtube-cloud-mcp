"""Offline controls. Use test secrets only, even on a configured host."""
import os
import secrets
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from cryptography.fernet import Fernet
from fastmcp.server.auth.oauth_proxy.models import UpstreamTokenSet
from redis.asyncio import Redis

CONFIG = dict(OWNER_EMAIL="owner@example.com", BASE_URL="https://mcp.example.com",
              REDIS_URL="rediss://localhost:6380", GOOGLE_CLIENT_ID="example",
              GOOGLE_CLIENT_SECRET="test-only", JWT_SIGNING_KEY=secrets.token_urlsafe(48),
              STORAGE_ENCRYPTION_KEY=Fernet.generate_key().decode(), ENABLE_REVENUE="false",
              CHATGPT_REDIRECT_URI="https://chatgpt.com/connector/oauth/test-id")
with patch.dict(os.environ, CONFIG):
    import server


class Controls(unittest.IsolatedAsyncioTestCase):
    async def test_discovery_and_auth(self):
        app = server.mcp.http_app(stateless_http=True)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url=server.BASE) as c:
            discovery = await c.get('/.well-known/oauth-authorization-server')
            self.assertEqual(discovery.status_code, 200)
            self.assertIn("S256", discovery.json()["code_challenge_methods_supported"])
            for headers in ({}, {"Authorization": "Bearer invalid"}):
                result = await c.post('/mcp', json={}, headers=headers)
                self.assertEqual(result.status_code, 401)
                self.assertIn("resource_metadata", result.headers["www-authenticate"])

    async def test_redirect(self):
        self.assertEqual(server.auth._allowed_client_redirect_uris,
                         [CONFIG["CHATGPT_REDIRECT_URI"]])

    async def test_unlisted_callback_rejected(self):
        from fastmcp.server.auth.oauth_proxy.proxy import (
            OAuthClientInformationFull, RegistrationError
        )
        client = OAuthClientInformationFull(client_id="test", application_type="web",
            redirect_uris=["https://example.org/callback"])
        with self.assertRaises(RegistrationError) as error:
            await server.auth.register_client(client)
        self.assertEqual(error.exception.error, "invalid_redirect_uri")

    async def test_missing_token(self):
        with patch.object(server, "get_access_token", return_value=None):
            with self.assertRaises(PermissionError):
                await server.my_channel()

    async def test_identity(self):
        real_client = httpx.AsyncClient
        for profile in [dict(email="other@example.com", email_verified=True),
                        dict(email=server.OWNER, email_verified=False),
                        dict(email=server.OWNER, email_verified="true"), None, [],
                        dict(email=server.OWNER.upper(), email_verified=True)]:
            calls = []

            def handle(req):
                calls.append(req.url.host)
                self.assertEqual(req.headers["authorization"], "Bearer synthetic")
                self.assertEqual(req.method, "GET")
                if len(calls) == 1:
                    self.assertEqual(req.url.host, "openidconnect.googleapis.com")
                    return httpx.Response(200, json=profile)
                self.assertEqual(req.url.host, "youtube.googleapis.com")
                self.assertEqual(req.url.params["mine"], "true")
                return httpx.Response(200, json={"items": [{"id": "mine"}]})

            with self.subTest(profile=profile), patch.object(
                server, "get_access_token", return_value=SimpleNamespace(token="synthetic")
            ), patch.object(httpx, "AsyncClient", side_effect=lambda **kw: real_client(
                transport=httpx.MockTransport(handle), **kw
            )):
                if profile and profile["email"] == server.OWNER.upper():
                    self.assertEqual((await server.my_channel())["channels"][0]["id"], "mine")
                else:
                    with self.assertRaises(PermissionError):
                        await server.my_channel()
                    self.assertEqual(len(calls), 1)

    async def test_revenue_disabled(self):
        self.assertFalse(any("monetary" in scope for scope in server.SCOPES))
        self.assertFalse((await server.estimated_revenue("", ""))["available"])

    @unittest.skipUnless(shutil.which("redis-server"), "requires local redis-server")
    async def test_refresh_storage(self):
        import asyncio
        with tempfile.TemporaryDirectory() as folder:
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            password = secrets.token_hex(32)
            proc = subprocess.Popen(["redis-server", "--bind", "127.0.0.1", "--port",
                                     str(port), "--requirepass", password, "--save", "",
                                     "--dir", folder], stdout=subprocess.DEVNULL)
            redis = Redis(host="127.0.0.1", port=port, password=password, decode_responses=True)
            try:
                for _ in range(100):
                    if proc.poll() is not None:
                        self.fail("Redis exited during startup")
                    try:
                        with socket.create_connection(("127.0.0.1", port), timeout=.1):
                            break
                    except OSError:
                        await asyncio.sleep(.02)
                with patch.object(server.auth._client_storage.key_value, "_client", redis):
                    now = time.time()
                    token = UpstreamTokenSet(upstream_token_id="test", access_token="old",
                        refresh_token="synthetic-refresh", refresh_token_expires_at=now+600,
                        expires_at=now-1, token_type="Bearer", scope="openid",
                        client_id="test", created_at=now-100)
                    upstream = AsyncMock()
                    upstream.refresh_token.return_value = dict(access_token="synthetic-new",
                                                               expires_in=300)
                    with patch.object(server.auth, "_upstream_oauth_client") as factory:
                        factory.return_value.__aenter__.return_value = upstream
                        await server.auth._try_transparent_refresh(token)
                    saved = await server.auth._upstream_token_store.get(key="test")
                    self.assertEqual(saved.access_token, "synthetic-new")
                    self.assertEqual(saved.refresh_token, "synthetic-refresh")
                    keys = await redis.keys("*")
                    self.assertTrue(keys)
                    for key in keys:
                        self.assertNotIn("synthetic-", await redis.get(key))
            finally:
                await redis.aclose()
                proc.terminate()
                proc.wait(timeout=5)
