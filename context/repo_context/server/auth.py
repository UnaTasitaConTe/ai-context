"""Autenticación del endpoint HTTP."""
import hmac


class BearerAuthMiddleware:
    """Middleware ASGI: exige `Authorization: Bearer <token>` en todo el
    tráfico HTTP salvo `/healthz` (solo responde 'ok', sin datos)."""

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
        supplied = b""
        for key, value in scope.get("headers", []):
            if key == b"authorization":
                supplied = value
                break
        prefix = b"Bearer "
        ok = supplied.startswith(prefix) and hmac.compare_digest(
            supplied[len(prefix):], self._token)
        if not ok:
            await self._respond(
                send, 401, b'{"error":"unauthorized"}',
                headers=[(b"www-authenticate", b'Bearer realm="repo-context"')])
            return
        await self.app(scope, receive, send)
