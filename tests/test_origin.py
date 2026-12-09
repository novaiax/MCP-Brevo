import os
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.responses import JSONResponse

from origin import AccessGate


class Access(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.settings = patch.dict(os.environ, {"CF_ACCESS_ISSUER": "https://test.cloudflareaccess.com",
                                  "CF_ACCESS_AUDIENCE": "brevo-audience",
                                  "MCP_OWNER_EMAIL": "business.nayn@gmail.com"}, clear=True)
        self.settings.start()
        self.addCleanup(self.settings.stop)
        keys = SimpleNamespace(get_signing_key_from_jwt=lambda _: SimpleNamespace(key=self.private.public_key()))
        async def app(scope, receive, send):
            await JSONResponse({"private": True})(scope, receive, send)
        self.gate = AccessGate(app, keys=keys)

    def token(self, **overrides):
        claims = {"iss": self.gate.issuer, "aud": self.gate.audience, "iat": int(time.time()),
                  "exp": int(time.time()) + 60, "type": "app", "email": self.gate.owner, "sub": "owner"}
        claims.update(overrides)
        return jwt.encode(claims, self.private, algorithm="RS256")

    async def test_signed_owner_and_fail_closed_boundaries(self):
        self.assertTrue(self.gate.authorized(self.token()))
        for overrides in ({"email": "other@example.test"}, {"aud": "other"}, {"exp": 1},
                          {"iss": "https://other.cloudflareaccess.com"}, {"sub": ""},
                          {"type": "service"}, {"common_name": "unexpected.access"}):
            self.assertFalse(self.gate.authorized(self.token(**overrides)))
        self.assertFalse(self.gate.authorized("forged"))
        claims = {"iss": self.gate.issuer, "aud": self.gate.audience, "iat": int(time.time()),
                  "exp": int(time.time()) + 60, "type": "app", "common_name": "temporary.access", "sub": ""}
        service = jwt.encode(claims, self.private, algorithm="RS256")
        self.assertFalse(self.gate.authorized(service))
        self.gate.verification_client = "temporary.access"
        self.assertTrue(self.gate.authorized(service))

    async def test_http_origin_rejects_bearer_and_duplicate_assertions(self):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.gate), base_url="http://origin") as c:
            self.assertEqual((await c.get("/health")).status_code, 200)
            self.assertEqual((await c.post("/mcp")).status_code, 401)
            self.assertEqual((await c.post("/mcp", headers={"Authorization": "Bearer arbitrary"})).status_code, 401)
            assertion = ("cf-access-jwt-assertion", self.token())
            self.assertEqual((await c.post("/mcp", headers=[assertion, assertion])).status_code, 401)
            self.assertEqual((await c.post("/mcp", headers=[assertion])).status_code, 200)
