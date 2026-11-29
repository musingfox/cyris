"""An HTTP client for an aiohttp app that binds no socket.

aiohttp's `TestServer` binds a port, which a sandbox that refuses every bind (TCP and Unix)
cannot give it. `socket.socketpair()` needs no bind: the app's own `AppRunner` serves one end,
and the request is written to the other as plain HTTP/1.1. Everything between the bytes and the
handler is aiohttp's real server, its parser, the app's middlewares and its router, as under
`TestServer`.
"""

from __future__ import annotations

import asyncio
import json as jsonlib
import socket
from dataclasses import dataclass

from aiohttp import web


@dataclass
class Answer:
    status: int
    headers: dict[str, str]
    body: bytes

    def json(self):
        return jsonlib.loads(self.body)

    def text(self) -> str:
        return self.body.decode()


def _dechunk(raw: bytes) -> bytes:
    out = b""
    while raw:
        size, _, raw = raw.partition(b"\r\n")
        n = int(size.split(b";")[0], 16)
        if n == 0:
            break
        out, raw = out + raw[:n], raw[n + 2 :]
    return out


class PairClient:
    """`async with PairClient(server._app) as c: answer = await c.post(path, json=...)`."""

    def __init__(self, app: web.Application, host: str = "127.0.0.1:8766") -> None:
        self._app = app
        self._host = host
        self._runner: web.AppRunner | None = None

    async def __aenter__(self) -> PairClient:
        self._runner = web.AppRunner(self._app)
        await self._runner.setup()
        return self

    async def __aexit__(self, *exc) -> None:
        await self._runner.cleanup()

    async def request(
        self,
        method: str,
        path: str,
        *,
        json=None,
        data: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> Answer:
        loop = asyncio.get_running_loop()
        theirs, ours = socket.socketpair()
        await loop.connect_accepted_socket(self._runner.server, theirs)
        reader, writer = await asyncio.open_connection(sock=ours)
        body = jsonlib.dumps(json).encode() if json is not None else (data or b"")
        head = {"Host": self._host, "Connection": "close", "Content-Length": str(len(body))}
        if json is not None:
            head["Content-Type"] = "application/json"
        head.update(headers or {})
        lines = [f"{method} {path} HTTP/1.1", *(f"{k}: {v}" for k, v in head.items()), "", ""]
        writer.write("\r\n".join(lines).encode() + body)
        await writer.drain()
        raw = await asyncio.wait_for(reader.read(), 30)
        writer.close()
        top, _, rest = raw.partition(b"\r\n\r\n")
        status_line, *header_lines = top.decode().split("\r\n")
        got = {}
        for line in header_lines:
            k, _, v = line.partition(":")
            got[k.strip().lower()] = v.strip()
        if got.get("transfer-encoding") == "chunked":
            rest = _dechunk(rest)
        return Answer(int(status_line.split()[1]), got, rest)

    async def get(self, path: str, **kw) -> Answer:
        return await self.request("GET", path, **kw)

    async def post(self, path: str, **kw) -> Answer:
        return await self.request("POST", path, **kw)

    async def delete(self, path: str, **kw) -> Answer:
        return await self.request("DELETE", path, **kw)


async def ask(app: web.Application, method: str, path: str, **kw) -> Answer:
    """One request to `app` through a `PairClient` of its own."""
    async with PairClient(app) as client:
        return await client.request(method, path, **kw)
