"""Answers in one piece: the proxy of the host makes the pieces that follow wait."""

import asyncio

from uvicorn.protocols.http.h11_impl import H11Protocol


class OnePiece:
    """A page is short: wait for its end, also to save the changes before saying it is done."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        start, body = None, bytearray()

        async def keep(message):
            nonlocal start
            if message["type"] == "http.response.start":
                start = message
            elif message["type"] == "http.response.body":
                body.extend(message.get("body", b""))
            else:
                await send(message)

        await self.app(scope, receive, keep)
        if start:
            await send(start)
            await send({"type": "http.response.body", "body": bytes(body)})


class OneWrite:
    """A transport that sends together what is written at the same moment: headers and page."""

    def __init__(self, transport: asyncio.Transport):
        self.transport, self.waiting = transport, []

    def __getattr__(self, name):
        return getattr(self.transport, name)

    def write(self, data: bytes) -> None:
        if not self.waiting:
            asyncio.get_running_loop().call_soon(self.flush)
        self.waiting.append(data)

    def flush(self) -> None:
        data = b"".join(self.waiting)
        self.waiting.clear()
        if data and not self.transport.is_closing():
            self.transport.write(data)

    def close(self) -> None:
        self.flush()
        self.transport.close()


class Protocol(H11Protocol):
    """For uvicorn: --http repaire.server:Protocol"""

    def connection_made(self, transport):
        super().connection_made(OneWrite(transport))
