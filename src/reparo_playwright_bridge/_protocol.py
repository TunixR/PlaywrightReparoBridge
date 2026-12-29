"""The protocol loop: one Recovery over Reparo's recovery WebSocket."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import ClassVar, Self, cast

from playwright.async_api import BrowserContext, Page
from pydantic import BaseModel, ConfigDict, ValidationError
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus

from reparo_playwright_bridge._classify import FailureKind
from reparo_playwright_bridge._context import latest_open_page
from reparo_playwright_bridge._log import recovery_log
from reparo_playwright_bridge._modality import Observation
from reparo_playwright_bridge._payload import Payload
from reparo_playwright_bridge._recovery import RecoveryHandler, RecoverySession
from reparo_playwright_bridge._result import FailedOutcome, FailureType
from reparo_playwright_bridge._settings import ReparoSettings

ROBOT_KEY_HEADER = "X-ROBOT-KEY"
INVALID_RECOVERY_PAYLOAD = "INVALID_RECOVERY_PAYLOAD"
UNSUPPORTED_CONTRACT_VERSION = "UNSUPPORTED_CONTRACT_VERSION"
"""Reparo speaks another Contract version; its content names both versions."""
_PAYLOAD_REJECTED_CODES = (INVALID_RECOVERY_PAYLOAD, UNSUPPORTED_CONTRACT_VERSION)
REJECTED_KEY_STATUS = 403
"""Reparo refuses a Robot key with HTTP 403 on the handshake, before accepting."""
CONNECT_BACKOFF = (1.0, 2.0, 4.0)
"""Seconds before each retry; later retries keep the last value."""
CLOSE_TIMEOUT = 2.0
"""Seconds to wait for Reparo's side of a close, which a Reparo that went silent never sends."""
KEEPALIVE_LOST = "keepalive ping timeout"
"""The close reason websockets gives when Reparo leaves a Ping unanswered."""

# Error codes of the robot-side `abort`, sent whenever the bridge ends a Recovery itself.
DEADLINE_EXCEEDED = "RecoveryDeadlineExceeded"
ENVIRONMENT_FAILURE = "EnvironmentFailure"
"""Sent on an Infrastructure failure; the code keeps its older name (GLOSSARY.md)."""

# websockets logs handshake headers at DEBUG, which include the robot key: give it a logger
# that is never wired to any handler.
_SILENT = logging.Logger("reparo_playwright_bridge.websockets")  # noqa: LOG001  # deliberately outside the logger tree
_SILENT.disabled = True


class ContinuationContent(BaseModel):
    """`done.content`: the Continuation, by Task id and loop pass (Reparo#230 / #231)."""

    model_config: ClassVar[ConfigDict] = ConfigDict(extra="ignore", strict=True)

    success: bool
    process_finished: bool
    continue_from_task_id: str | None
    loop_iteration: list[int]
    variables: dict[str, object]


@dataclass(frozen=True)
class Done:
    """Reparo ended the Recovery with a well-formed `done`."""

    content: ContinuationContent
    recovery_id: str


@dataclass(frozen=True)
class Ended:
    """The Recovery ended without a usable `done`."""

    outcome: FailedOutcome
    failure_type: FailureType
    reason: str

    @classmethod
    def unavailable(
        cls, reason: str, failure_type: FailureType = "recovery_unavailable"
    ) -> Self:
        return cls("recovery_unavailable", failure_type, reason)

    @classmethod
    def key_rejected(cls, how: str) -> Self:
        return cls("local", "local", f"Reparo rejected the robot key ({how})")

    @classmethod
    def infrastructure(cls, reason: str) -> Self:
        return cls("local", "local", reason)


async def recover(
    settings: ReparoSettings,
    payload: Payload,
    extra: Mapping[str, object],
    *,
    context: BrowserContext,
    handler: RecoveryHandler,
    recovery: str,
) -> Done | Ended:
    """Connect, send `payload`, and serve Reparo until it ends the Recovery.

    Connecting is retried; once the payload is sent the bridge never reconnects, so a reconnect
    can never start a second Recovery. `handler` serves Reparo's Observations and Recovery
    actions; each reply is the next frame the bridge sends. The page or `context` going away
    ends the Recovery as an
    Infrastructure failure; `recovery` names the Recovery in that reason (`Event <Task id> #<pass>`).
    If it goes away before the payload is sent, no payload is sent.
    """
    with _BrowserWatch(context) as watch:
        ws = await _connect(settings, extra)
        if isinstance(ws, Ended):
            return ws
        async with ws:
            if watch.lost.is_set():
                return _infrastructure_failure(watch, recovery, extra)
            try:
                await ws.send(json.dumps(payload.body))
                recovery_log.info(
                    "payload sent: UI log of %d Events, model %.1f kB %s, %d variables",
                    payload.event_count,
                    payload.model_size / 1000,
                    settings.model_format.upper(),
                    payload.variable_count,
                    extra=dict(extra),
                )
                session = handler.recovering(context, extra)
                deadline = settings.recovery_deadline
                return await _serve(ws, deadline, watch, session, recovery, extra)
            except ConnectionClosed as exc:
                return _connection_lost(exc, settings.silence_timeout, extra)


def _connection_lost(
    exc: ConnectionClosed, silence: timedelta, extra: Mapping[str, object]
) -> Ended:
    """Why the connection closed with no `done`: Reparo closed it, or stopped answering Pings."""
    if exc.sent is None or exc.sent.reason != KEEPALIVE_LOST:
        return Ended.unavailable(
            "Reparo closed the connection before ending the Recovery"
        )
    reason = f"Reparo was silent for {_seconds(silence)}"
    recovery_log.warning("%s; ending the Recovery", reason, extra=dict(extra))
    return Ended.unavailable(reason, "timeout")


async def _connect(
    settings: ReparoSettings, extra: Mapping[str, object]
) -> ClientConnection | Ended:
    """Open the recovery WebSocket in up to `connect_attempts` attempts.

    A rejected robot key is never retried. The connection answers Reparo's Pings and sends its own:
    after `silence_timeout` with no Pong it closes, whatever the Recovery is doing.
    """
    half_silence = settings.silence_timeout.total_seconds() / 2
    headers = {ROBOT_KEY_HEADER: settings.robot_key.get_secret_value()}
    attempts = settings.connect_attempts
    for attempt in range(1, attempts + 1):
        recovery_log.debug(
            "connect attempt %d of %d", attempt, attempts, extra=dict(extra)
        )
        try:
            return await connect(
                settings.websocket_url,
                additional_headers=headers,
                logger=_SILENT,
                ping_interval=half_silence,
                ping_timeout=half_silence,
                close_timeout=CLOSE_TIMEOUT,
            )
        except InvalidStatus as exc:
            status = exc.response.status_code
            if status == REJECTED_KEY_STATUS:
                return Ended.key_rejected(f"HTTP {REJECTED_KEY_STATUS}")
            why = f"HTTP {status}"
        except (OSError, InvalidHandshake, TimeoutError) as exc:
            why = type(exc).__name__
        if attempt == attempts:
            return Ended.unavailable(f"could not connect to Reparo ({why})")
        backoff = CONNECT_BACKOFF[min(attempt, len(CONNECT_BACKOFF)) - 1]
        recovery_log.warning(
            "could not connect to Reparo (%s); retrying in %g s (attempt %d of %d)",
            why,
            backoff,
            attempt,
            attempts,
            extra=dict(extra),
        )
        await asyncio.sleep(backoff)
    raise AssertionError("connect_attempts is at least 1")  # pragma: no cover


def _seconds(span: timedelta) -> str:
    return f"{span.total_seconds():g} s"


class _BrowserWatch:
    """Notices the browser going away while a Recovery runs.

    It follows the active page as the engine defines it (the most recently opened page that is
    still open), so a tab opened during the Recovery is watched from then on. The active page
    crashing, the last open page closing, or the context closing loses the browser; closing
    one tab while another is open does not.
    """

    def __init__(self, context: BrowserContext) -> None:
        self._context: BrowserContext = context
        self._page: Page | None = None
        self.lost: asyncio.Event = asyncio.Event()
        self.cause: str = ""
        """What went away, as a clause for the reason (`the page closed`)."""

    def _lose(self, cause: str) -> None:
        if not self.lost.is_set():
            self.cause = cause
            self.lost.set()

    def _follow(self, gone: str) -> None:
        """Watch the current active page; with none left, the browser is `gone`."""
        page = latest_open_page(self._context)
        if page is self._page:
            return
        self._unwatch()
        self._page = page
        if page is None:
            self._lose(gone)
            return
        page.on("close", self._page_closed)
        page.on("crash", self._page_crashed)

    def _unwatch(self) -> None:
        if self._page is not None:
            self._page.remove_listener("close", self._page_closed)
            self._page.remove_listener("crash", self._page_crashed)

    def _page_opened(self, _page: Page) -> None:
        self._follow("the page closed")

    def _page_closed(self, _page: Page) -> None:
        self._follow("the page closed")

    def _page_crashed(self, _page: Page) -> None:
        self._lose("the page crashed")

    def _context_closed(self, _context: BrowserContext) -> None:
        self._lose("the browser context closed")

    def __enter__(self) -> Self:
        self._context.on("page", self._page_opened)
        self._context.on("close", self._context_closed)
        self._follow("no page was open")
        return self

    def __exit__(self, *_exc: object) -> None:
        self._unwatch()
        self._context.remove_listener("page", self._page_opened)
        self._context.remove_listener("close", self._context_closed)


def _infrastructure_failure(
    watch: _BrowserWatch, recovery: str, extra: Mapping[str, object]
) -> Ended:
    reason = f"{FailureKind.INFRASTRUCTURE.value}: {watch.cause} during the Recovery of {recovery}"
    recovery_log.error("%s; ending the Recovery", reason, extra=dict(extra))
    return Ended.infrastructure(reason)


async def _next_frame(
    ws: ClientConnection, seconds: float, watch: _BrowserWatch
) -> str | bytes | None:
    """Reparo's next frame, or None when `seconds` passed or the browser went away first."""
    receiving = asyncio.ensure_future(ws.recv())
    losing = asyncio.ensure_future(watch.lost.wait())
    try:
        _ = await asyncio.wait(
            {receiving, losing},
            timeout=seconds,
            return_when=asyncio.FIRST_COMPLETED,
        )
    finally:
        _ = losing.cancel()
        _ = receiving.cancel()  # cancelling recv() loses no data
    if watch.lost.is_set():
        if receiving.done() and not receiving.cancelled():
            _ = receiving.exception()  # dropped: the Infrastructure failure wins
        return None
    return receiving.result() if receiving.done() else None


async def _serve(
    ws: ClientConnection,
    deadline: timedelta,
    watch: _BrowserWatch,
    session: RecoverySession,
    recovery: str,
    extra: Mapping[str, object],
) -> Done | Ended:
    """Answer Reparo until it ends the Recovery, `deadline` passes or the browser goes away."""
    ends_at = time.monotonic() + deadline.total_seconds()
    while True:
        frame = await _next_frame(ws, ends_at - time.monotonic(), watch)
        if watch.lost.is_set():
            ended = _infrastructure_failure(watch, recovery, extra)
            await _abort(ws, ENVIRONMENT_FAILURE, ended.reason, extra)
            return ended
        if frame is None:
            description = f"the Recovery deadline of {_seconds(deadline)} passed"
            recovery_log.warning(
                "%s; ending the Recovery", description, extra=dict(extra)
            )
            await _abort(ws, DEADLINE_EXCEEDED, description, extra)
            return Ended.unavailable(description, "timeout")
        handled = await _handle(ws, session, _decode(frame), extra)
        if handled is not None:
            return handled


async def _handle(
    ws: ClientConnection,
    session: RecoverySession,
    message: dict[str, object] | None,
    extra: Mapping[str, object],
) -> Done | Ended | None:
    """Answer one message from Reparo; a `Done` or `Ended` when it ends the Recovery."""
    kind = message.get("type") if message is not None else None
    match kind:
        case "observe":
            await _send_observation(ws, await session.observe())
        case "action":
            reply = await session.act((message or {}).get("content"))
            await ws.send(json.dumps(reply))
        case "done":
            return _done(message or {})
        case "error":
            return _error(message or {}, extra)
        case _:
            shown = kind if isinstance(kind, str) else "<unparseable>"
            recovery_log.warning(
                "Reparo sent an unsupported message type %s",
                shown,
                extra=dict(extra),
            )
            await ws.send(
                json.dumps(
                    {"success": False, "error": f"unsupported message type {shown}"}
                )
            )
    return None


async def _send_observation(ws: ClientConnection, observation: Observation) -> None:
    """A JSON frame, then the image, if there is one, in a binary frame."""
    image = observation.image
    announced = None if image is None else {"media_type": image.media_type}
    await ws.send(json.dumps({"text": observation.text, "image": announced}))
    if image is not None:
        await ws.send(image.data)


async def _abort(
    ws: ClientConnection, code: str, description: str, extra: Mapping[str, object]
) -> None:
    """Tell Reparo why the bridge ended the Recovery itself."""
    abort = {"type": "abort", "error_code": code, "error_description": description}
    try:
        await ws.send(json.dumps(abort))
    except ConnectionClosed:
        return
    recovery_log.warning("abort sent: %s", code, extra=dict(extra))


def _decode(frame: str | bytes) -> dict[str, object] | None:
    if not isinstance(frame, str):
        return None
    try:
        message = cast(object, json.loads(frame))
    except json.JSONDecodeError:
        return None
    return cast("dict[str, object]", message) if isinstance(message, dict) else None


def _done(message: dict[str, object]) -> Done | Ended:
    recovery_id = message.get("id")
    try:
        content = ContinuationContent.model_validate(message.get("content"))
    except ValidationError:
        content = None
    if content is None or not isinstance(recovery_id, str) or not recovery_id:
        return Ended.unavailable(
            "Reparo sent a done without a Continuation and a Recovery id"
        )
    return Done(content, recovery_id)


def _error(message: dict[str, object], extra: Mapping[str, object]) -> Ended:
    code = message.get("code")
    if code in _PAYLOAD_REJECTED_CODES:
        recovery_log.error(
            "Reparo rejected the payload: %s", message.get("content"), extra=dict(extra)
        )
        return Ended.unavailable(
            f"Reparo rejected the Recovery payload ({code})",
            "payload_rejected",
        )
    return Ended.unavailable(f"Reparo answered with error {code}")
