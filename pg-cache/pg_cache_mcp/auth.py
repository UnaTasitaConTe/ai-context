"""Autenticación Bearer del transporte HTTP."""
import hmac


class BearerAuthMiddleware:
    """ASGI: exige `Authorization: Bearer <token>` salvo en /healthz."""

    def __init__(self, app, token: str):
        self.app = app
        self._token = token.encode()

    async def _respond(self, send, status, body, headers=()):
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"application/json"), *headers]})
        await send({"type": "http.response.body", "body": body})

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if scope.get("path") == "/healthz":
            await self._respond(send, 200, b'{"status":"ok"}')
            return
        supplied = next((v for k, v in scope.get("headers", []) if k == b"authorization"), b"")
        prefix = b"Bearer "
        if not (supplied.startswith(prefix)
                and hmac.compare_digest(supplied[len(prefix):], self._token)):
            await self._respond(send, 401, b'{"error":"unauthorized"}',
                                headers=[(b"www-authenticate", b'Bearer realm="postgres-cache"')])
            return
        await self.app(scope, receive, send)
