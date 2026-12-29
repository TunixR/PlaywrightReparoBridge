"""One Robot's WebSocket, as Reparo's end of it: the replies, the Pings, and playing dead."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from itertools import count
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
        self._unanswered_pings: dict[int, float] = {}
        """When each Ping still without its Pong was sent, oldest first."""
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
            match message.type:
                case WSMsgType.TEXT | WSMsgType.BINARY:
                    yield cast("str | bytes", message.data)
                case WSMsgType.PING:
                    await self._ws.pong(cast(bytes, message.data))
                case WSMsgType.PONG:
                    self._take_pong(cast(bytes, message.data))
                case _:
                    return

    async def keep_alive(self) -> None:
        """Ping every `ping_interval` seconds, until a Ping goes `pong_timeout` without its Pong.

        Pings are numbered: a Robot may send Pongs of its own, and those answer nothing.
        """
        now = asyncio.get_running_loop().time
        for number in count(1):
            await asyncio.sleep(self._ping_interval)
            _ = await self._thawed.wait()
            oldest = min(self._unanswered_pings.values(), default=now())
            if now() - oldest >= self._pong_timeout:
                raise ContractBrokenError(
                    f"a Ping went {self._pong_timeout:g} s without its Pong"
                )
            self._unanswered_pings[number] = now()
            await self._ws.ping(str(number).encode())

    def _take_pong(self, data: bytes) -> None:
        """A Pong answers its Ping and, as a Robot may answer only the last one, those before it."""
        answered = next(
            (n for n in self._unanswered_pings if str(n).encode() == data), 0
        )
        for number in [n for n in self._unanswered_pings if n <= answered]:
            del self._unanswered_pings[number]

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
            # The Pongs held back weren't late; the Robot sent them in time.
            self._unanswered_pings.clear()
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
