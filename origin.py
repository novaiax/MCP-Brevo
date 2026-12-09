"""Private Coolify entry point, protected by Cloudflare Access Managed OAuth."""
import os
from urllib.parse import urlsplit

import anyio
import jwt
from starlette.responses import JSONResponse

from server import mcp


class AccessGate:
    def __init__(self, app, *, keys=None):
        self.app = app
        self.issuer = os.environ["CF_ACCESS_ISSUER"]
        self.audience = os.environ["CF_ACCESS_AUDIENCE"]
        self.owner = os.environ["MCP_OWNER_EMAIL"].casefold()
        self.verification_client = os.environ.get("MCP_VERIFICATION_CLIENT_ID", "")
        origin = urlsplit(self.issuer)
        if (origin.scheme != "https" or not (origin.hostname or "").endswith(".cloudflareaccess.com")
                or origin.netloc != origin.hostname or origin.path or origin.query or origin.fragment
                or not self.audience or not self.owner or "@" not in self.owner):
            raise ValueError("Invalid Cloudflare Access configuration")
        self.keys = keys or jwt.PyJWKClient(self.issuer + "/cdn-cgi/access/certs", timeout=4)

    def authorized(self, token):
        try:
            key = self.keys.get_signing_key_from_jwt(token).key
            claims = jwt.decode(token, key, algorithms=["RS256"], audience=self.audience,
                                issuer=self.issuer, options={"require": ["exp", "iat", "type"]})
            if claims["type"] != "app":
                return False
            if "email" in claims:
                return (isinstance(claims["email"], str) and claims["email"].casefold() == self.owner
                        and isinstance(claims.get("sub"), str) and bool(claims["sub"])
                        and not any(k in claims for k in ("common_name", "service_token_id", "service_token_status")))
            return bool(self.verification_client and claims.get("common_name") == self.verification_client
                        and claims.get("sub") in (None, ""))
        except (jwt.PyJWTError, ValueError, OSError):
            return False

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self.app(scope, receive, send)
        if scope["type"] != "http":
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            return
        if scope.get("path") == "/health" and scope.get("method") in {"GET", "HEAD"}:
            return await JSONResponse({"status": "ok"})(scope, receive, send)
        assertions = [v for k, v in scope.get("headers", []) if k.lower() == b"cf-access-jwt-assertion"]
        allowed = False
        if len(assertions) == 1 and 0 < len(assertions[0]) <= 16384:
            try:
                token = assertions[0].decode("ascii")
            except UnicodeDecodeError:
                pass
            else:
                allowed = await anyio.to_thread.run_sync(self.authorized, token)
        if not allowed:
            return await JSONResponse({"error": "unauthorized"}, status_code=401,
                                      headers={"WWW-Authenticate": 'Bearer realm="brevo"',
                                               "Cache-Control": "no-store"})(scope, receive, send)
        return await self.app(scope, receive, send)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(AccessGate(mcp.streamable_http_app()), host="0.0.0.0", port=int(os.environ.get("PORT", "8000")))
