"""FakeReparo: a real localhost server speaking Reparo's recovery contract."""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import socket
import uuid
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from math import floor
from types import TracebackType
from typing import Any, NamedTuple, Never, Self, cast

from aiohttp import web
from pydantic import ValidationError

from fake_reparo._action_definitions import unusable_definition, wrong_inputs
from fake_reparo._connection import ContractBrokenError, RobotConnection
from fake_reparo._images import Size, size_of_image
from fake_reparo._observation import Observation, ObservationFrame
from fake_reparo._payload_schema import CONTRACT_VERSION, RecoveryPayload
from fake_reparo._steps import (
    TERMINAL_STEPS,
    Act,
    Close,
    Continue,
    DeferredPoint,
    Fail,
    Freeze,
    Observe,
    SendError,
    SendRaw,
    Silence,
    Step,
)

log = logging.getLogger("fake_reparo")
log.addHandler(logging.NullHandler())

ROBOT_KEY_HEADER = "X-ROBOT-KEY"
PING_INTERVAL = 10.0
PONG_TIMEOUT = 60.0
"""Seconds a Robot may send nothing, not even a Pong, before it counts as lost."""
INVALID_RECOVERY_PAYLOAD = "INVALID_RECOVERY_PAYLOAD"
UNSUPPORTED_CONTRACT_VERSION = "UNSUPPORTED_CONTRACT_VERSION"
INTERNAL_ERROR = "INTERNAL_ERROR"
_REJECTED_PAYLOAD_CODES = (INVALID_RECOVERY_PAYLOAD, UNSUPPORTED_CONTRACT_VERSION)
"""Codes Reparo follows with close 1003: it rejected the payload. The others close 1011."""
OBSERVE_BUDGET = 60.0
"""Seconds the Robot has to answer an `observe`, as Reparo gives it."""
ACTION_BUDGET = 60.0
"""Seconds the Robot has to answer an action, so a Robot that never replies can't hang a test."""
_ABORT_LIMITS = {"error_code": 255, "error_description": 4096}
"""The most characters each field of an `abort` may have."""

type JsonObject = dict[str, Any]  # pyright: ignore[reportExplicitAny]  # decoded JSON holds any value


class FakeReparoError(AssertionError):
    """The script broke, or the Robot broke the contract; raised when the `async with` ends."""


@dataclass(frozen=True)
class Report:
    """One `POST report_result` the robot sent."""

    recovery_id: str
    body: object


class _Ending(NamedTuple):
    """How a Recovery's socket closes."""

    code: int = 1000
    reason: str = ""


class _RefusedPayloadError(Exception):
    """A payload Reparo refuses. `logged` says why without the payload's values."""

    def __init__(self, code: str, content: str, logged: str) -> None:
        super().__init__(content)
        self.code: str = code
        self.logged: str = logged


class FakeReparo:
    """Plays one hand-written Recovery script per payload, and records what the robot sent.

    `async with FakeReparo(script) as reparo:` serves the recovery WebSocket and
    `POST report_result` on localhost. Point the Bridge at `reparo.url` with `reparo.robot_key`.

    It refuses the payloads Reparo refuses, unusable Recovery action definitions included, and
    checks every Observation it asks for (`Observe`, `Act`): the frames of contract version 4,
    within 60 s, the image at `expected_size` if given. It sends a WebSocket Ping every
    `ping_interval` seconds, while the Robot observes or acts too, and a Robot that sends
    nothing for `pong_timeout` seconds, Pongs included, is lost. A violation, or a broken script, is recorded in `problems`, ends the
    Recovery, and raises `FakeReparoError` when the `async with` ends.

    A Bridge that knows its screen subclasses it: `image_size` for a size that changes while the
    script plays, and `locate` for its own `DeferredPoint` targets.
    """

    def __init__(
        self,
        script: Sequence[Step],
        *,
        expected_size: Size | None = None,
        ping_interval: float = PING_INTERVAL,
        pong_timeout: float = PONG_TIMEOUT,
    ) -> None:
        self._script: tuple[Step, ...] = tuple(script)
        early_ends = [s for s in self._script[:-1] if isinstance(s, TERMINAL_STEPS)]
        if early_ends:
            raise ValueError(
                f"FakeReparo script has steps after the terminal step {early_ends[0]!r}"
            )
        self._expected_size: Size | None = expected_size
        self.ping_interval: float = ping_interval
        self.pong_timeout: float = pong_timeout
        self.robot_key: str = secrets.token_urlsafe(16)
        self.payloads: list[JsonObject] = []
        self.observations: list[Observation] = []
        """Every good answer to `Observe` and `Act`, in order."""
        self.replies: list[object] = []
        """Every frame the robot sent after its payload, but its aborts: JSON decoded, binary as is."""
        self.aborts: list[JsonObject] = []
        self.reports: list[Report] = []
        self.script_exhausted: bool = False
        self.problems: list[str] = []
        """Contract violations and script errors; any of them fails the `async with` loudly."""
        self._payload_received: asyncio.Event = asyncio.Event()
        self._recovery_ids: set[str] = set()
        self._runner: web.AppRunner | None = None
        self._port: int | None = None

    @property
    def url(self) -> str:
        """The base URL to give the Bridge."""
        if self._port is None:
            raise RuntimeError("FakeReparo is not running; use `async with`")
        return f"http://127.0.0.1:{self._port}"

    def image_size(self) -> Size | None:
        """The size an Observation's image must have now; None accepts any."""
        return self._expected_size

    async def locate(self, target: DeferredPoint) -> Sequence[float]:
        """The x and y of `target` now, in the image's pixels; raises to break the script."""
        raise NotImplementedError(f"this FakeReparo can't locate {target!r}")

    async def wait_for_payload(self) -> None:
        """Return once the robot has sent a payload (a JSON object), at once if it already has."""
        _ = await self._payload_received.wait()

    async def __aenter__(self) -> Self:
        app = web.Application()
        _ = app.router.add_get("/recovery/robot_exception/ws", self._recovery_ws)
        _ = app.router.add_post(
            "/recovery/report_result/{recovery_id}", self._report_result
        )
        runner = web.AppRunner(app, shutdown_timeout=1.0)
        await runner.setup()
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        self._port = sock.getsockname()[1]
        await web.SockSite(runner, sock).start()
        self._runner = runner
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
        if self.problems and exc is None:
            raise FakeReparoError("; ".join(self.problems))

    async def _report_result(self, request: web.Request) -> web.Response:
        recovery_id = request.match_info["recovery_id"]
        try:
            _ = uuid.UUID(recovery_id)
        except ValueError:
            return web.json_response(
                {"detail": "Invalid recovery ID format. Must be a UUID."}, status=422
            )
        key = request.headers.get(ROBOT_KEY_HEADER)
        if not key:
            return web.json_response({"detail": "No robot key provided"}, status=401)
        if key != self.robot_key:
            return web.json_response({"detail": "Invalid robot key"}, status=403)
        try:
            body = cast(object, await request.json())
        except json.JSONDecodeError:
            return web.json_response({"detail": "Body is not JSON"}, status=400)
        if recovery_id not in self._recovery_ids:
            return web.json_response({"detail": "Recovery ID not found"}, status=404)
        self.reports.append(Report(recovery_id=recovery_id, body=body))
        return web.Response(status=204)

    async def _recovery_ws(self, request: web.Request) -> web.StreamResponse:
        """Refuse a wrong Robot key with HTTP 403 before accepting, as Reparo does."""
        if request.headers.get(ROBOT_KEY_HEADER) != self.robot_key:
            log.warning("FakeReparo rejected a robot key (HTTP 403)")
            return web.Response(status=403)
        robot = RobotConnection(
            request, ping_interval=self.ping_interval, pong_timeout=self.pong_timeout
        )
        ws = await robot.accept()
        with suppress(ConnectionError):  # the Robot left first
            ending = await self._serve(robot)
            await robot.close(*ending)
        return ws

    async def _serve(self, robot: RobotConnection) -> _Ending:
        """Recover until the script ends, the Robot leaves or aborts, or something breaks."""
        recovering = asyncio.create_task(self._recover(robot))
        reading = asyncio.create_task(self._read(robot))
        pinging = asyncio.create_task(robot.keep_alive())
        tasks = (recovering, reading, pinging)
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                _ = task.cancel()
            _ = await asyncio.gather(*tasks, return_exceptions=True)
        for task in done:
            exc = task.exception()
            if exc is not None and not isinstance(exc, ConnectionError):
                return await self._broken(robot, exc)
        return recovering.result() if recovering in done else _Ending()

    async def _broken(self, robot: RobotConnection, exc: BaseException) -> _Ending:
        """Fail the `async with`, and end the Recovery as Reparo ends one it can't go on with."""
        if isinstance(exc, ContractBrokenError):
            problem = f"the robot broke the contract: {exc}"
        else:
            problem = f"the script broke: {exc}"
        self.problems.append(problem)
        log.error("FakeReparo: %s", problem)
        return await _send_error(robot, INTERNAL_ERROR, problem)

    async def _read(self, robot: RobotConnection) -> None:
        """Hand on the payload, then record and hand on each reply, until an abort or the close."""
        handed_over = False
        async for frame in robot.frames():
            message = _decode(frame)
            fields = _fields(message)
            if fields.get("type") == "abort":
                self.aborts.append(fields)
                _check_abort(fields)
                return
            if handed_over:
                self.replies.append(message)
            robot.add_reply(message)
            handed_over = True

    async def _recover(self, robot: RobotConnection) -> _Ending:
        """Take one payload, then play the script."""
        sent = await robot.reply()
        if isinstance(sent, dict):
            self.payloads.append(_fields(cast(object, sent)))
            self._payload_received.set()
        try:
            payload = _accept(cast(object, sent))
        except _RefusedPayloadError as refused:
            log.warning(
                "FakeReparo rejected the payload (close 1003): %s", refused.logged
            )
            return await _send_error(robot, refused.code, str(refused))
        return await self._play(robot, payload)

    async def _play(self, robot: RobotConnection, payload: RecoveryPayload) -> _Ending:
        for step in self._script:
            match step:
                case Observe():
                    _ = await self._observe(robot)
                case Act():
                    await self._act(robot, step, payload)
                case SendRaw():
                    await robot.send(step.frame)
                case Silence():
                    await asyncio.sleep(step.seconds)
                case Freeze():
                    await robot.freeze(step.seconds)
                case Continue() | Fail():
                    await robot.send(self._done(step, payload.variables))
                    return _Ending()
                case SendError():
                    return await _send_error(robot, step.code, step.content)
                case Close():
                    return _Ending()
        self.script_exhausted = True
        log.warning(
            "FakeReparo's script ran out without a terminal step; closing the socket"
        )
        return _Ending()

    async def _observe(self, robot: RobotConnection) -> Observation:
        """Ask for an Observation and check it: in time, well formed, its image at the right size."""
        started = asyncio.get_running_loop().time()
        await robot.ask({"type": "observe", "content": {}})
        try:
            async with asyncio.timeout(OBSERVE_BUDGET):
                frame = ObservationFrame.read(await robot.reply())
                if isinstance(frame, str):
                    raise ContractBrokenError(f"an Observation was wrong: {frame}")
                image = None if frame.image is None else await robot.reply()
        except TimeoutError:
            raise ContractBrokenError(
                f"no whole Observation within {OBSERVE_BUDGET:g} s"
            ) from None
        media_type = None if frame.image is None else frame.image.media_type
        size = None if media_type is None else self._checked_size(media_type, image)
        observation = Observation(
            text=frame.text,
            media_type=media_type,
            image=image if isinstance(image, bytes) else None,
            size=size,
            seconds=asyncio.get_running_loop().time() - started,
        )
        self.observations.append(observation)
        return observation

    def _checked_size(self, media_type: str, image: object) -> Size:
        """The size of an Observation's image, which must be of its media type and the right size."""
        if not isinstance(image, bytes):
            raise ContractBrokenError(
                f"an Observation's image was not a binary frame: {image!r:.200}"
            )
        size = size_of_image(media_type, image)
        if size is None:
            raise ContractBrokenError(
                f"an Observation's image was not the {media_type} it said"
            )
        expected = self.image_size()
        if expected is not None and size != expected:
            raise ContractBrokenError(
                f"an Observation's image was {size[0]}x{size[1]}, "
                + f"not the expected {expected[0]}x{expected[1]}"
            )
        return size

    async def _act(
        self, robot: RobotConnection, step: Act, payload: RecoveryPayload
    ) -> None:
        """An `observe`, then the action, its Points located just before sending."""
        name = step.action_type
        definition = next((d for d in payload.recovery_actions if d.name == name), None)
        if definition is None:
            raise ValueError(f"the robot defines no Recovery action {name!r}")
        observation = await self._observe(robot)
        inputs = await self._located(step.inputs)
        wrong = wrong_inputs(definition, inputs, observation.size)
        if wrong is not None:
            raise ValueError(f"Reparo would never send this {name!r} action: {wrong}")
        content = {"action_type": name, "action_inputs": inputs}
        await robot.ask({"type": "action", "content": content})
        try:
            async with asyncio.timeout(ACTION_BUDGET):
                reply = await robot.reply()
        except TimeoutError:
            raise ContractBrokenError(
                f"no reply to a {name!r} action within {ACTION_BUDGET:g} s"
            ) from None
        if not isinstance(reply, dict):
            raise ContractBrokenError(
                f"the reply to a {name!r} action was not a JSON object: {reply!r:.200}"
            )

    async def _located(self, value: object) -> object:
        """`value` with each `DeferredPoint` in it replaced by the pixel it is at."""
        match value:
            case DeferredPoint():
                x, y = await self.locate(value)
                return {"x": floor(x), "y": floor(y)}
            case Mapping():
                items = cast(Mapping[str, object], value).items()
                return {key: await self._located(item) for key, item in items}
            case list() | tuple():
                return [
                    await self._located(item) for item in cast(Sequence[object], value)
                ]
            case _:
                return value

    def _done(self, step: Continue | Fail, echoed: dict[str, object]) -> JsonObject:
        """The `done` that ends the Recovery, with a new Recovery id."""
        if isinstance(step, Fail):
            log.info("FakeReparo fails the Recovery: %s", step.reason)
            success, step = False, Continue(None, [])
        else:
            success = True
        recovery_id = str(uuid.uuid4())
        self._recovery_ids.add(recovery_id)
        content = {
            "success": success,
            "process_finished": step.process_finished,
            "continue_from_task_id": step.task_id,
            "loop_iteration": list(step.loop_iteration),
            "variables": echoed if step.variables is None else step.variables,
        }
        return {"type": "done", "content": content, "id": recovery_id}


async def _send_error(robot: RobotConnection, code: str, content: str) -> _Ending:
    """Send an `error` frame; return the close Reparo follows it with."""
    await robot.send({"type": "error", "code": code, "content": content})
    return _Ending(1003 if code in _REJECTED_PAYLOAD_CODES else 1011, code)


def _accept(sent: object) -> RecoveryPayload:
    """The payload in the robot's first frame, checked in Reparo's order: version, payload, definitions."""
    if isinstance(sent, str | bytes):  # what `_decode` leaves as it came
        raise _RefusedPayloadError(
            INVALID_RECOVERY_PAYLOAD, "The payload must be JSON text", "not JSON text"
        )
    fields = _fields(sent)
    version = cast(object, fields.get("contract_version"))
    if (
        type(version) is not int or version != CONTRACT_VERSION
    ):  # 4.0 and true aren't it
        named = json.dumps(version) if "contract_version" in fields else "none"
        raise _RefusedPayloadError(
            UNSUPPORTED_CONTRACT_VERSION,
            f"Reparo speaks robot contract version {CONTRACT_VERSION}, "
            + f"and the Robot sent version {named}",
            f"its contract_version isn't {CONTRACT_VERSION}",
        )
    try:
        payload = RecoveryPayload.model_validate(sent)
    except ValidationError as exc:
        raise _RefusedPayloadError(
            INVALID_RECOVERY_PAYLOAD, str(exc), _error_locations(exc)
        ) from exc
    unusable = unusable_definition(payload.recovery_actions)
    if unusable is not None:
        raise _RefusedPayloadError(INVALID_RECOVERY_PAYLOAD, unusable, unusable)
    return payload


def _check_abort(abort: JsonObject) -> None:
    """An `abort` says why, within the lengths Reparo stores."""
    for name, limit in _ABORT_LIMITS.items():
        value = cast(object, abort.get(name))
        if not isinstance(value, str) or len(value) > limit:
            raise ContractBrokenError(
                f"an abort's {name} must be text of {limit} characters at most"
            )


def _decode(frame: str | bytes) -> object:
    """A text frame's JSON value; the frame itself when it is binary or not JSON."""
    if isinstance(frame, bytes):
        return frame
    try:
        return cast(object, json.loads(frame, parse_constant=_refuse_constant))
    except ValueError:
        return frame


def _refuse_constant(name: str) -> Never:
    """NaN and the infinities, which Python reads but JSON doesn't have."""
    raise ValueError(f"{name} is not JSON")


def _fields(message: object) -> JsonObject:
    """A JSON object's fields; none for anything else."""
    return cast(JsonObject, message) if isinstance(message, dict) else {}


def _error_locations(exc: ValidationError) -> str:
    """Where and how a payload breaks the schema, without the offending values."""
    return "; ".join(
        f"{'.'.join(str(part) for part in error['loc']) or '<root>'}: {error['type']}"
        for error in exc.errors()
    )
