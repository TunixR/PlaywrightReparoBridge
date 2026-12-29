"""One Robot's WebSocket, as Reparo's end of it: the replies, the Pings, and playing dead."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import cast

from aiohttp import WSMsgType, web

_DROP_POLL = 0.02
"""Seconds between two looks at whether the Robot has dropped a frozen connection."""


class ContractBrokenError(Exception):
    """The Robot broke the contract; the message says how."""


class RobotConnection:
    """A Robot's open socket.

    aiohttp's own ping and close handling is off, so that `freeze` can hold back every answer.
    """

    def __init__(
        self, request: web.Request, *, ping_interval: float, pong_timeout: float
    ) -> None:
        self._request: web.Request = request
        self._ws: web.WebSocketResponse = web.WebSocketResponse(
            autoping=False, autoclose=False, max_msg_size=0
        )
        self._ping_interval: float = ping_interval
        self._pong_timeout: float = pong_timeout
        self._last_heard: float = asyncio.get_running_loop().time()
        """When the Robot last sent anything, Pongs included."""
        self._thawed: asyncio.Event = asyncio.Event()
        self._thawed.set()
        self._replies: asyncio.Queue[object] = asyncio.Queue()

    async def accept(self) -> web.WebSocketResponse:
        _ = await self._ws.prepare(self._request)
        return self._ws

    async def frames(self) -> AsyncIterator[str | bytes]:
        """Every text and binary frame, until the Robot closes; answers its Pings on the way."""
        while True:
            message = await self._ws.receive()
            _ = await self._thawed.wait()
            self._last_heard = asyncio.get_running_loop().time()
            match message.type:
                case WSMsgType.TEXT | WSMsgType.BINARY:
                    yield cast("str | bytes", message.data)
                case WSMsgType.PING:
                    await self._ws.pong(cast(bytes, message.data))
                case WSMsgType.PONG:
                    pass
                case _:
                    return

    async def keep_alive(self) -> None:
        """Ping every `ping_interval` seconds, until the Robot is silent for `pong_timeout`."""
        now = asyncio.get_running_loop().time
        while True:
            await asyncio.sleep(self._ping_interval)
            _ = await self._thawed.wait()
            if now() - self._last_heard >= self._pong_timeout:
                raise ContractBrokenError(
                    f"the Robot sent nothing, not even a Pong, for {self._pong_timeout:g} s"
                )
            await self._ws.ping()

    async def freeze(self, seconds: float) -> None:
        """Send and answer nothing for `seconds`, Pings, Pongs and the close included.

        Raises `ConnectionResetError` once the Robot has dropped the connection.
        """
        loop = asyncio.get_running_loop()
        thaw_at = loop.time() + seconds
        self._thawed.clear()
        try:
            while loop.time() < thaw_at:
                if self._dropped():
                    raise ConnectionResetError("the Robot dropped the connection")
                await asyncio.sleep(_DROP_POLL)
        finally:
            # What the Robot sent meanwhile was held back, so its silence starts now.
            self._last_heard = loop.time()
            self._thawed.set()

    def _dropped(self) -> bool:
        transport = self._request.transport
        return transport is None or transport.is_closing()

    def add_reply(self, reply: object) -> None:
        self._replies.put_nowait(reply)

    async def reply(self) -> object:
        """The next frame the Robot answers with."""
        return await self._replies.get()

    async def ask(self, message: object) -> None:
        """Send a request. Replies no step waited on (to `SendRaw` requests) are forgotten."""
        while not self._replies.empty():
            _ = self._replies.get_nowait()
        await self._ws.send_json(message)

    async def send(self, frame: object) -> None:
        """Send `str` as text, `bytes` as binary, anything else as JSON text."""
        match frame:
            case bytes():
                await self._ws.send_bytes(frame)
            case str():
                await self._ws.send_str(frame)
            case _:
                await self._ws.send_json(frame)

    async def close(self, code: int, reason: str) -> None:
        """Close the socket; nothing if it is closed already."""
        _ = await self._ws.close(code=code, message=reason.encode())
