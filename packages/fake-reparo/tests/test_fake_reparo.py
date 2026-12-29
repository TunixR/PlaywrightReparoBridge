"""FakeReparo as a standalone server, driven by a raw `websockets` client (no Bridge, no page)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import AsyncGenerator, Sequence
from typing import Any, cast, override

import aiohttp
import pytest
from fake_reparo import (
    Act,
    Close,
    Continue,
    DeferredPoint,
    Fail,
    FakeReparo,
    FakeReparoError,
    Freeze,
    Observe,
    Report,
    SendError,
    SendRaw,
    Silence,
    Step,
)
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

type JsonObject = dict[str, Any]  # pyright: ignore[reportExplicitAny]  # decoded frames hold any JSON

WS_PATH = "/recovery/robot_exception/ws"
CONTINUE = Continue("click_approve", [0])


def closed(**properties: object) -> JsonObject:
    """An input schema with these properties, all of them required."""
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def definition(name: str, input_schema: object) -> JsonObject:
    return {
        "name": name,
        "description": "Does something on the UI.",
        "input_schema": input_schema,
    }


POINT = {"type": "object", "format": "point", "description": "Where to click"}
CLICK: JsonObject = definition("click", closed(point=POINT))


def valid_payload(**overrides: object) -> JsonObject:
    payload: JsonObject = {
        "contract_version": 4,
        "process_name": "spending_approval",
        "platform": "playwright",
        "os": "Windows",
        "variables": {"approval_limit": 500, "pending": ["1", "2"]},
        "ui_log": [
            {
                "case_id": "case-1",
                "activity_id": "open-the-spending-requests",
                "activity_name": "Open the spending requests",
                "event_id": "1",
                "event_name": "Open the requests page",
                "action_type": "navigate",
                "application": "Spending",
                "input": None,
                "ui_element_target": "http://app/requests",
                "ui_group": "root",
                "timestamp": "2026-11-12T10:00:00+00:00",
                "previous_state": "about:blank",
                "current_state": "http://app/requests",
            }
        ],
        "errored_act": {
            "case_id": "case-1",
            "activity_id": "approve-the-request",
            "activity_name": "Approve the request",
            "event_id": "2",
            "event_name": "Click Approve #0",
            "action_type": "click",
            "application": "Spending",
            "input": None,
            "error_code": "ElementNotFound",
            "error_description": "The Approve button was not found.",
        },
        "model": 'process spending_approval\n  click_approve "Click Approve"\n',
        "recovery_actions": [CLICK],
    }
    payload.update(overrides)
    return payload


def loads(frame: str | bytes) -> JsonObject:
    return cast(JsonObject, json.loads(frame))


def open_socket(reparo: FakeReparo, key: str | None = None) -> connect:
    ws_url = "ws" + reparo.url.removeprefix("http") + WS_PATH
    return connect(
        ws_url,
        additional_headers={"X-ROBOT-KEY": reparo.robot_key if key is None else key},
    )


async def recv(ws: ClientConnection) -> str | bytes:
    """The next frame, failing fast instead of hanging."""
    async with asyncio.timeout(5):
        return await ws.recv()


async def next_json(ws: ClientConnection) -> JsonObject:
    return loads(await recv(ws))


async def frames_until_closed(ws: ClientConnection) -> list[str | bytes]:
    """Every frame until the fake closes the socket."""
    frames: list[str | bytes] = []
    with pytest.raises(ConnectionClosed):
        while True:
            frames.append(await recv(ws))
    return frames


async def play(script: list[Step]) -> tuple[FakeReparo, list[str | bytes], int | None]:
    """Send a valid payload; return the fake, the frames it sent and its close code."""
    async with FakeReparo(script) as reparo, open_socket(reparo) as ws:
        await ws.send(json.dumps(valid_payload()))
        frames = await frames_until_closed(ws)
    return reparo, frames, ws.close_code


# --- Serving and the robot key ---


async def test_continue_sends_done_with_an_id_and_echoes_variables() -> None:
    reparo, frames, close_code = await play([CONTINUE])

    [done] = [loads(frame) for frame in frames]
    assert done["type"] == "done"
    assert isinstance(done["id"], str)
    assert done["id"]
    assert done["content"] == {
        "success": True,
        "process_finished": False,
        "continue_from_task_id": "click_approve",
        "loop_iteration": [0],
        "variables": {"approval_limit": 500, "pending": ["1", "2"]},
    }
    assert "continue_from_step" not in done["content"]
    assert close_code == 1000
    assert reparo.payloads == [valid_payload()]
    assert not reparo.script_exhausted


async def test_continue_sends_the_variables_it_is_given_and_process_finished() -> None:
    _, frames, _ = await play(
        [Continue(None, [], variables={"remaining_budget": 50}, process_finished=True)]
    )

    assert loads(frames[0])["content"] == {
        "success": True,
        "process_finished": True,
        "continue_from_task_id": None,
        "loop_iteration": [],
        "variables": {"remaining_budget": 50},
    }


async def test_a_wrong_robot_key_gets_403_before_the_socket_is_accepted() -> None:
    async with FakeReparo([CONTINUE]) as reparo:
        with pytest.raises(InvalidStatus) as refused:
            async with open_socket(reparo, "not-the-key"):
                pass

    assert refused.value.response.status_code == 403
    assert reparo.payloads == []


async def test_there_is_no_eval_endpoint() -> None:
    async with FakeReparo([CONTINUE]) as reparo:
        url = "ws" + reparo.url.removeprefix("http") + "/evals/recovery/ws"
        headers = {"X-ROBOT-KEY": reparo.robot_key}
        with pytest.raises(InvalidStatus) as refused:
            async with connect(url, additional_headers=headers):
                pass

    assert refused.value.response.status_code == 404


def test_the_fake_pings_every_10_seconds_by_default() -> None:
    assert FakeReparo([]).ping_interval == 10.0


# --- Payload validation ---


async def payload_answer(payload: object) -> tuple[JsonObject, int | None]:
    """Send one payload to a fake whose script would continue; return its answer and close code."""
    async with FakeReparo([CONTINUE]) as reparo, open_socket(reparo) as ws:
        await ws.send(
            payload if isinstance(payload, str | bytes) else json.dumps(payload)
        )
        [answer] = [loads(frame) for frame in await frames_until_closed(ws)]
    return answer, ws.close_code


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param(valid_payload(surprise=1), id="unknown top-level field"),
        pytest.param(valid_payload(model="  "), id="blank model"),
        pytest.param(
            {k: v for k, v in valid_payload().items() if k != "errored_act"},  # pyright: ignore[reportAny]  # payload values are any JSON
            id="missing errored_act",
        ),
        pytest.param(
            valid_payload(
                ui_log=[{**valid_payload()["ui_log"][0], "timestamp": "yesterday"}]
            ),
            id="timestamp not ISO-8601",
        ),
        pytest.param(
            valid_payload(capabilities={"modalities": ["vision"]}),
            id="version 3's capabilities",
        ),
        pytest.param(
            {k: v for k, v in valid_payload().items() if k != "recovery_actions"},  # pyright: ignore[reportAny]  # payload values are any JSON
            id="missing recovery_actions",
        ),
        pytest.param(
            valid_payload(recovery_actions=[{**CLICK, "strict": True}]),
            id="unknown field in a definition",
        ),
        pytest.param(
            valid_payload(recovery_actions=[{"name": "click", "input_schema": None}]),
            id="definition without a description",
        ),
        pytest.param(
            valid_payload(
                errored_act={**valid_payload()["errored_act"], "event_id": None}
            ),
            id="null event_id",
        ),
        pytest.param(
            valid_payload(
                errored_act={**valid_payload()["errored_act"], "event_id": True}
            ),
            id="event_id a boolean",
        ),
        pytest.param(
            valid_payload(
                errored_act={**valid_payload()["errored_act"], "task_id": 1.5}
            ),
            id="task_id neither text nor integer",
        ),
        pytest.param(
            valid_payload(task_name="spending_approval"), id="version 2's task_name"
        ),
        pytest.param(
            valid_payload(
                errored_act={**valid_payload()["errored_act"], "model_event_id": "x"}
            ),
            id="version 2's model_event_id",
        ),
        pytest.param("not json", id="text that is not JSON"),
        pytest.param(b"\x00", id="binary frame"),
    ],
)
async def test_an_invalid_payload_gets_reparos_invalid_payload_error_and_close_1003(
    payload: object,
) -> None:
    answer, close_code = await payload_answer(payload)

    assert answer["type"] == "error"
    assert answer["code"] == "INVALID_RECOVERY_PAYLOAD"
    assert isinstance(answer["content"], str)
    assert answer["content"]
    assert close_code == 1003


@pytest.mark.parametrize(
    ("payload", "named"),
    [
        pytest.param(
            {k: v for k, v in valid_payload().items() if k != "contract_version"},  # pyright: ignore[reportAny]  # payload values are any JSON
            "version none",
            id="missing",
        ),
        pytest.param(valid_payload(contract_version=3), "version 3", id="version 3"),
        pytest.param(valid_payload(contract_version=5), "version 5", id="newer"),
        pytest.param(valid_payload(contract_version=4.0), "version 4.0", id="float"),
        pytest.param(valid_payload(contract_version="4"), 'version "4"', id="text"),
        pytest.param(valid_payload(contract_version=True), "version true", id="bool"),
        pytest.param(["not", "an", "object"], "version none", id="not an object"),
        pytest.param(
            valid_payload(contract_version=3, recovery_actions=[]),
            "version 3",
            id="checked first",
        ),
    ],
)
async def test_any_contract_version_but_4_is_refused_naming_both(
    payload: object, named: str
) -> None:
    answer, close_code = await payload_answer(payload)

    assert answer["type"] == "error"
    assert answer["code"] == "UNSUPPORTED_CONTRACT_VERSION"
    assert "version 4, and" in answer["content"]
    assert named in answer["content"]
    assert close_code == 1003


async def refusal(*definitions: JsonObject) -> str:
    """Why the fake refuses a payload with these Recovery action definitions."""
    answer, close_code = await payload_answer(
        valid_payload(recovery_actions=list(definitions))
    )
    assert answer["type"] == "error", answer
    assert answer["code"] == "INVALID_RECOVERY_PAYLOAD"
    assert close_code == 1003
    return cast(str, answer["content"])


@pytest.mark.parametrize(
    ("name", "rule"),
    [
        *[
            (name, "the backend's own tools")
            for name in ("finished", "alter_variable", "set_continuation", "wait")
        ],
        ("press key", "contain only letters, numbers"),
        ("click\n", "contain only letters, numbers"),
        ("ratón", "contain only letters, numbers"),
        ("", "1 to 64 characters"),
        ("a" * 65, "1 to 64 characters"),
    ],
)
async def test_a_definition_whose_name_reparo_cant_offer_is_refused(
    name: str, rule: str
) -> None:
    reason = await refusal(CLICK, definition(name, closed()))

    assert reason.startswith(f"Recovery action definition `{name}`: ")
    assert rule in reason


async def test_two_definitions_with_one_name_are_refused() -> None:
    assert "`click`: another definition has the same name" in await refusal(
        CLICK, CLICK
    )


async def test_a_robot_that_defines_no_recovery_action_is_refused() -> None:
    assert "defines no Recovery action" in await refusal()


@pytest.mark.parametrize(
    ("input_schema", "rule"),
    [
        pytest.param(None, "input_schema: ", id="null"),
        pytest.param(
            {"type": "object", "properties": {}},
            "input_schema: 'additionalProperties' is a required property",
            id="open",
        ),
        pytest.param(
            {**closed(), "additionalProperties": True},
            "input_schema/additionalProperties: False was expected",
            id="explicitly open",
        ),
        pytest.param(
            closed(text={"$ref": "#/defs/text"}),
            "properties/text: Additional properties are not allowed ('$ref'",
            id="reference",
        ),
        pytest.param(
            closed(text={"type": "string", "anyOf": [{"type": "string"}]}),
            "properties/text: Additional properties are not allowed ('anyOf'",
            id="combination",
        ),
        pytest.param(
            closed(text={"type": ["string", "null"]}),
            "properties/text/type: ['string', 'null'] is not one of",
            id="two types",
        ),
        pytest.param(
            closed(options={"type": "array"}),
            "properties/options: 'items' is a required property",
            id="array without items",
        ),
        pytest.param(
            closed(to={"type": "object", "properties": {"x": {"type": "integer"}}}),
            "properties/to: 'additionalProperties' is a required property",
            id="open object within",
        ),
        pytest.param(
            closed(at={"type": "object", "format": "point", "properties": {}}),
            "properties/at: Additional properties are not allowed ('properties'",
            id="point with properties",
        ),
        pytest.param(
            closed(at={"type": "string", "format": "point"}),
            "properties/at: Additional properties are not allowed ('format'",
            id="point that is a string",
        ),
        pytest.param(
            closed(way={"type": "string", "enum": []}),
            "properties/way/enum: [] ",
            id="empty enum",
        ),
    ],
)
async def test_a_definition_whose_inputs_providers_dont_take_is_refused(
    input_schema: object, rule: str
) -> None:
    reason = await refusal(definition("act", input_schema))

    assert reason.startswith("Recovery action definition `act`: input_schema")
    assert rule in reason


async def test_definitions_using_every_shape_the_contract_allows_are_accepted() -> None:
    form = {
        **closed(
            rows={
                "type": "array",
                "items": closed(label={"type": "string"}, at=POINT),
            },
            times={"type": "integer", "description": "How often"},
            zoom={"type": "number", "enum": [1, 1.5]},
            submit={"type": "boolean"},
        ),
        "description": "The form's fields",
        "required": ["rows", "submit"],
    }
    payload = valid_payload(
        recovery_actions=[
            definition("a" * 64, {"type": "object", "additionalProperties": False}),
            definition("fill-form_2", form),
        ]
    )

    answer, _ = await payload_answer(payload)

    assert answer["type"] == "done"


async def test_a_rejected_payload_is_logged_without_its_values(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG, logger="fake_reparo")
    payload = valid_payload(variables="secret-variable-value")

    answer, _ = await payload_answer(payload)

    assert (
        "secret-variable-value" in answer["content"]
    )  # Reparo's own answer carries it
    [record] = [r for r in caplog.records if "rejected the payload" in r.getMessage()]
    assert "variables" in record.getMessage()
    assert "secret-variable-value" not in caplog.text


@pytest.mark.parametrize("recovery_task", ["Approve through the Actions menu", None])
async def test_the_optional_payload_fields_are_accepted(
    recovery_task: str | None,
) -> None:
    entry = {**valid_payload()["ui_log"][0], "task_id": "open_requests"}
    errored = {**valid_payload()["errored_act"], "task_id": 7}
    payload = valid_payload(
        ui_log=[entry], errored_act=errored, recovery_task=recovery_task
    )

    answer, _ = await payload_answer(payload)

    assert answer["type"] == "done"


# --- Script steps ---


async def test_fail_sends_done_with_success_false() -> None:
    reparo, frames, close_code = await play([Fail("the Approve button is gone")])

    [done] = [loads(frame) for frame in frames]
    assert done["type"] == "done"
    assert isinstance(done["id"], str)
    assert done["content"]["success"] is False
    assert done["content"]["continue_from_task_id"] is None
    assert close_code == 1000
    assert not reparo.script_exhausted


@pytest.mark.parametrize(
    ("code", "expected_close"),
    [
        ("INVALID_RECOVERY_PAYLOAD", 1003),
        ("UNSUPPORTED_CONTRACT_VERSION", 1003),
        ("NO_AGENT_GRAPH", 1011),
        ("INTERNAL_ERROR", 1011),
    ],
)
async def test_send_error_closes_as_reparo_does_with_the_code_as_the_reason(
    code: str, expected_close: int
) -> None:
    async with FakeReparo([SendError(code)]) as reparo, open_socket(reparo) as ws:
        await ws.send(json.dumps(valid_payload()))
        [error] = [loads(frame) for frame in await frames_until_closed(ws)]

    assert (error["type"], error["code"]) == ("error", code)
    assert (ws.close_code, ws.close_reason) == (expected_close, code)


async def test_close_closes_the_socket_without_a_done() -> None:
    reparo, frames, close_code = await play([Close()])

    assert frames == []
    assert close_code == 1000
    assert not reparo.script_exhausted


def test_steps_after_a_terminal_step_are_rejected() -> None:
    with pytest.raises(ValueError, match="after the terminal step"):
        _ = FakeReparo([Close(), Silence(1)])


ACTION = {
    "type": "action",
    "content": {"action_type": "click", "action_inputs": {"point": {"x": 1, "y": 2}}},
}


async def test_send_raw_sends_frames_as_is_and_the_script_plays_blindly() -> None:
    script: list[Step] = [
        SendRaw(ACTION),
        SendRaw("not even json"),
        SendRaw(b"\x00\x01"),
        Silence(0.3),
    ]
    async with FakeReparo(script) as reparo, open_socket(reparo) as ws:
        await ws.send(json.dumps(valid_payload()))
        assert await next_json(ws) == ACTION
        assert await recv(ws) == "not even json"
        assert await recv(ws) == b"\x00\x01"
        failed = {"success": False, "action_type": "click", "error": "x"}
        await ws.send(json.dumps(failed))
        await ws.send(b"\xff\xd8jpeg")
        assert await frames_until_closed(ws) == []  # runs out after its Silence

    assert reparo.replies == [failed, b"\xff\xd8jpeg"]
    assert reparo.script_exhausted


ABORT = {"type": "abort", "error_code": "Timeout", "error_description": "Took too long"}


@pytest.mark.parametrize("script", [[Observe(), CONTINUE], [Silence(5), CONTINUE]])
async def test_an_abort_ends_the_recovery_with_close_1000_and_no_done(
    script: list[Step],
) -> None:
    async with FakeReparo(script) as reparo, open_socket(reparo) as ws:
        await ws.send(json.dumps(valid_payload()))
        await reparo.wait_for_payload()
        await ws.send(json.dumps(ABORT))
        frames = [loads(frame) for frame in await frames_until_closed(ws)]

    assert "done" not in [frame["type"] for frame in frames]
    assert ws.close_code == 1000
    assert reparo.aborts == [ABORT]
    assert reparo.replies == []


@pytest.mark.parametrize(
    "fields",
    [{"error_code": "x" * 256}, {"error_description": "x" * 4097}, {"error_code": 7}],
)
async def test_an_abort_reparo_couldnt_store_fails_the_test(fields: JsonObject) -> None:
    [name] = fields
    with pytest.raises(FakeReparoError, match=f"abort's {name}"):
        async with FakeReparo([Silence(5)]) as reparo, open_socket(reparo) as ws:
            await ws.send(json.dumps(valid_payload()))
            await ws.send(json.dumps({**ABORT, **fields}))
            _ = await frames_until_closed(ws)


async def test_silence_sends_nothing_for_its_seconds() -> None:
    async with (
        FakeReparo([Silence(0.5), Close()]) as reparo,
        open_socket(reparo) as ws,
    ):
        await ws.send(json.dumps(valid_payload()))
        loop = asyncio.get_running_loop()
        started = loop.time()
        assert await frames_until_closed(ws) == []
        assert loop.time() - started >= 0.45


async def test_a_script_that_runs_out_without_a_terminal_step_closes_and_is_marked() -> (
    None
):
    reparo, frames, _ = await play([])

    assert frames == []
    assert reparo.script_exhausted


# --- A whole Recovery ---


def jpeg(width: int, height: int) -> bytes:
    """A JPEG's first bytes, up to the header that holds its size."""
    frame_header = b"\xff\xc0\x00\x0b\x08" + height.to_bytes(2) + width.to_bytes(2)
    return b"\xff\xd8" + frame_header + b"\x01\x01\x11\x00"


def png(width: int, height: int) -> bytes:
    """A PNG's first bytes, up to the size in its header."""
    header = b"\x00\x00\x00\rIHDR" + width.to_bytes(4) + height.to_bytes(4)
    return b"\x89PNG\r\n\x1a\n" + header


def shown(media_type: str | None, text: str | None = None) -> str:
    """The JSON frame of an Observation."""
    image = None if media_type is None else {"media_type": media_type}
    return json.dumps({"text": text, "image": image})


JPEG_FRAMES = [shown("image/jpeg"), jpeg(1280, 720)]


async def answer_observe(ws: ClientConnection, *frames: str | bytes) -> None:
    assert await next_json(ws) == {"type": "observe", "content": {}}
    for frame in frames:
        await ws.send(frame)


async def test_a_whole_recovery_plays_with_no_page() -> None:
    script = [Act("click", point={"x": 640, "y": 360}), CONTINUE]
    async with FakeReparo(script, expected_size=(1280, 720)) as reparo:
        async with open_socket(reparo) as ws:
            await ws.send(json.dumps(valid_payload()))
            await answer_observe(ws, *JPEG_FRAMES)
            assert await next_json(ws) == {
                "type": "action",
                "content": {
                    "action_type": "click",
                    "action_inputs": {"point": {"x": 640, "y": 360}},
                },
            }
            await ws.send(json.dumps({"success": True, "action_type": "click"}))
            done = await next_json(ws)
        recovery_id = cast(str, done["id"])
        status = await report(reparo, recovery_id, reparo.robot_key, {"success": True})

    assert done["type"] == "done"
    assert done["content"]["continue_from_task_id"] == "click_approve"
    assert status == 204
    assert reparo.reports == [Report(recovery_id=recovery_id, body={"success": True})]


@pytest.mark.parametrize(
    ("frames", "text", "media_type", "size"),
    [
        pytest.param(JPEG_FRAMES, None, "image/jpeg", (1280, 720), id="JPEG"),
        pytest.param(
            [shown("image/png", "a form"), png(1280, 720)],
            "a form",
            "image/png",
            (1280, 720),
            id="PNG with text",
        ),
        pytest.param([shown(None, "no image")], "no image", None, None, id="text"),
    ],
)
async def test_every_shape_of_observation_is_accepted_and_recorded(
    frames: list[str | bytes],
    text: str | None,
    media_type: str | None,
    size: tuple[int, int] | None,
) -> None:
    async with (
        FakeReparo([Observe(), CONTINUE], expected_size=(1280, 720)) as reparo,
        open_socket(reparo) as ws,
    ):
        await ws.send(json.dumps(valid_payload()))
        await answer_observe(ws, *frames)
        assert (await next_json(ws))["type"] == "done"

    [seen] = reparo.observations
    assert (seen.text, seen.media_type, seen.size) == (text, media_type, size)
    assert seen.image == (frames[1] if media_type else None)


async def test_an_observe_answered_seconds_later_is_fine() -> None:
    async with (
        FakeReparo(
            [Observe(), CONTINUE], ping_interval=0.1, pong_timeout=0.5
        ) as reparo,
        open_socket(reparo) as ws,
    ):
        await ws.send(json.dumps(valid_payload()))
        _ = await next_json(ws)
        await asyncio.sleep(1.2)
        await ws.send(shown(None, "settled at last"))
        assert (await next_json(ws))["type"] == "done"

    [seen] = reparo.observations
    assert seen.seconds >= 1.1


@pytest.mark.parametrize(
    ("frames", "problem"),
    [
        pytest.param([jpeg(1280, 720)], "before its JSON frame", id="version 3's"),
        pytest.param(["a page"], "ObservationFrame", id="not JSON"),
        pytest.param(
            ['{"text": "a page"}'], "image: Field required", id="no image key"
        ),
        pytest.param([shown(None)], "neither text nor an image", id="empty"),
        pytest.param([shown("image/webp")], "image.media_type", id="media type"),
        pytest.param(
            ['{"text": "x", "image": null, "ocr": 1}'], "ocr: Extra", id="unknown key"
        ),
        pytest.param(
            [shown("image/jpeg"), "{}"], "not a binary frame", id="image as text"
        ),
        pytest.param(
            [shown("image/jpeg"), png(1280, 720)],
            "not the image/jpeg",
            id="mislabelled",
        ),
        pytest.param(
            [shown("image/jpeg"), jpeg(800, 600)],
            "800x600, not the expected 1280x720",
            id="wrong size",
        ),
        pytest.param([], "no whole Observation within", id="no answer"),
        pytest.param(
            [shown("image/jpeg")], "no whole Observation within", id="image missing"
        ),
    ],
)
async def test_a_wrong_observation_ends_the_recovery_and_fails_the_test(
    monkeypatch: pytest.MonkeyPatch, frames: list[str | bytes], problem: str
) -> None:
    monkeypatch.setattr("fake_reparo._server.OBSERVE_BUDGET", 0.5)

    with pytest.raises(FakeReparoError, match=problem):
        async with (
            FakeReparo([Observe(), CONTINUE], expected_size=(1280, 720)) as reparo,
            open_socket(reparo) as ws,
        ):
            await ws.send(json.dumps(valid_payload()))
            await answer_observe(ws, *frames)
            [error] = [loads(frame) for frame in await frames_until_closed(ws)]
            assert error["code"] == "INTERNAL_ERROR"
            assert ws.close_code == 1011


# --- Actions ---


class Named(DeferredPoint):
    """A target the fake below finds at 10.9, 20.2."""


class Locating(FakeReparo):
    @override
    async def locate(self, target: DeferredPoint) -> Sequence[float]:
        return (10.9, 20.2)


async def test_deferred_points_are_located_to_a_pixel_wherever_they_stand() -> None:
    fill = definition(
        "fill", closed(rows={"type": "array", "items": closed(at=POINT)}, to=POINT)
    )
    script = [Act("fill", rows=[{"at": Named()}], to=Named()), CONTINUE]
    async with Locating(script) as reparo, open_socket(reparo) as ws:
        await ws.send(json.dumps(valid_payload(recovery_actions=[fill])))
        await answer_observe(ws, *JPEG_FRAMES)
        action = await next_json(ws)
        await ws.send(json.dumps({"success": True}))
        _ = await next_json(ws)

    at = {"x": 10, "y": 20}
    assert action["content"]["action_inputs"] == {"rows": [{"at": at}], "to": at}


@pytest.mark.parametrize(
    ("step", "problem"),
    [
        pytest.param(
            Act("left_single", point={"x": 1, "y": 1}),
            "defines no Recovery action 'left_single'",
            id="undefined action",
        ),
        pytest.param(Act("click"), "'point' is a required", id="missing input"),
        pytest.param(
            Act("click", point={"x": 1, "y": 1}, start_box=[1, 1]),
            "start_box",
            id="unknown input",
        ),
        pytest.param(
            Act("click", point=[640, 360]), "is not of type 'object'", id="not a Point"
        ),
        pytest.param(
            Act("click", point={"x": 1280, "y": 0}),
            "/point/x: 1280",
            id="off the image",
        ),
        pytest.param(Act("click", point=Named()), "can't locate", id="can't locate"),
    ],
)
async def test_an_action_reparo_would_never_send_breaks_the_script(
    step: Act, problem: str
) -> None:
    with pytest.raises(FakeReparoError, match=f"the script broke: .*{problem}"):
        async with FakeReparo([step, CONTINUE]) as reparo, open_socket(reparo) as ws:
            await ws.send(json.dumps(valid_payload()))
            if step.action_type == "click":
                await answer_observe(ws, *JPEG_FRAMES)
            [error] = [loads(frame) for frame in await frames_until_closed(ws)]
            assert error["type"] == "error"


async def test_a_point_needs_an_observation_with_an_image() -> None:
    with pytest.raises(FakeReparoError, match=r"the script broke: .*point"):
        async with (
            FakeReparo([Act("click", point={"x": 0, "y": 0})]) as reparo,
            open_socket(reparo) as ws,
        ):
            await ws.send(json.dumps(valid_payload()))
            await answer_observe(ws, shown(None, "text only"))
            _ = await frames_until_closed(ws)


@pytest.mark.parametrize(
    ("reply", "problem"),
    [
        pytest.param("[]", "not a JSON object", id="wrong kind"),
        pytest.param(None, "no reply to a 'click' action within", id="no reply"),
    ],
)
async def test_a_wrong_reply_to_an_action_fails_the_test(
    monkeypatch: pytest.MonkeyPatch, reply: str | None, problem: str
) -> None:
    monkeypatch.setattr("fake_reparo._server.ACTION_BUDGET", 0.5)

    with pytest.raises(FakeReparoError, match=problem):
        async with (
            FakeReparo([Act("click", point={"x": 0, "y": 0})]) as reparo,
            open_socket(reparo) as ws,
        ):
            await ws.send(json.dumps(valid_payload()))
            await answer_observe(ws, *JPEG_FRAMES)
            _ = await next_json(ws)
            if reply is not None:
                await ws.send(reply)
            _ = await frames_until_closed(ws)


# --- Keep-alive ---


@contextlib.asynccontextmanager
async def raw_socket(
    reparo: FakeReparo,
) -> AsyncGenerator[aiohttp.ClientWebSocketResponse]:
    """A Robot that sees the Pings and answers none by itself, its payload sent."""
    async with (
        aiohttp.ClientSession() as http,
        http.ws_connect(
            reparo.url + WS_PATH,
            headers={"X-ROBOT-KEY": reparo.robot_key},
            autoping=False,
        ) as ws,
    ):
        await ws.send_str(json.dumps(valid_payload()))
        yield ws


async def received(
    ws: aiohttp.ClientWebSocketResponse, seconds: float
) -> list[aiohttp.WSMsgType]:
    """The types of the frames that arrive within `seconds`, answering none."""
    types: list[aiohttp.WSMsgType] = []
    with contextlib.suppress(TimeoutError):
        async with asyncio.timeout(seconds):
            while not ws.closed:
                types.append((await ws.receive()).type)
    return types


async def test_the_fake_pings_the_socket_while_the_robot_performs_an_action() -> None:
    script = [Act("click", point={"x": 0, "y": 0}), CONTINUE]
    async with (
        FakeReparo(script, ping_interval=0.1) as reparo,
        raw_socket(reparo) as ws,
    ):
        assert (await ws.receive_json())["type"] == "observe"
        await ws.send_str(shown("image/jpeg"))
        await ws.send_bytes(jpeg(1280, 720))
        assert (await ws.receive_json())["type"] == "action"
        types = await received(ws, 0.55)

    assert set(types) == {aiohttp.WSMsgType.PING}
    assert len(types) >= 3


async def test_a_robot_that_leaves_pings_unanswered_fails_the_test() -> None:
    with pytest.raises(FakeReparoError, match=r"a Ping went 0\.3 s without its Pong"):
        async with (
            FakeReparo([Silence(5)], ping_interval=0.1, pong_timeout=0.3) as reparo,
            raw_socket(reparo) as ws,
        ):
            await ws.pong()  # one of its own, which answers no Ping
            _ = await received(ws, 2)


async def test_a_frozen_fake_sends_nothing_and_answers_no_ping_until_it_thaws() -> None:
    script = [Freeze(0.6), CONTINUE]
    async with (
        FakeReparo(script, ping_interval=0.1, pong_timeout=0.3) as reparo,
        raw_socket(reparo) as ws,
    ):
        await reparo.wait_for_payload()
        await ws.ping(b"alive?")
        assert await received(ws, 0.4) == []
        thawed = await received(ws, 2)

    assert aiohttp.WSMsgType.TEXT in thawed
    assert reparo.problems == []


async def test_a_robot_that_drops_a_frozen_fake_ends_the_recovery() -> None:
    async with (
        FakeReparo([Freeze(30), CONTINUE]) as reparo,
        connect(
            "ws" + reparo.url.removeprefix("http") + WS_PATH,
            additional_headers={"X-ROBOT-KEY": reparo.robot_key},
            ping_interval=0.1,
            ping_timeout=0.2,
            close_timeout=0.2,
        ) as ws,
    ):
        await ws.send(json.dumps(valid_payload()))
        async with asyncio.timeout(3):
            with pytest.raises(ConnectionClosed, match="keepalive ping timeout"):
                _ = await ws.recv()

    assert not reparo.script_exhausted


# --- report_result ---


async def recovery_id_from(reparo: FakeReparo) -> str:
    async with open_socket(reparo) as ws:
        await ws.send(json.dumps(valid_payload()))
        return cast(str, (await next_json(ws))["id"])


async def report(
    reparo: FakeReparo, recovery_id: str, key: str | None, body: object
) -> int:
    headers = {} if key is None else {"X-ROBOT-KEY": key}
    async with (
        aiohttp.ClientSession() as http,
        http.post(
            f"{reparo.url}/recovery/report_result/{recovery_id}",
            json=body,
            headers=headers,
        ) as response,
    ):
        return response.status


@pytest.mark.parametrize(
    ("key", "known_id", "status"),
    [
        pytest.param(None, True, 401, id="no robot key"),
        pytest.param("not-the-key", True, 403, id="wrong robot key"),
        pytest.param("right", False, 404, id="unknown Recovery id"),
        pytest.param("right", "not-a-uuid", 400, id="Recovery id not a UUID"),
    ],
)
async def test_report_result_is_refused_like_reparo(
    key: str | None, known_id: bool | str, status: int
) -> None:
    async with FakeReparo([CONTINUE]) as reparo:
        recovery_id = await recovery_id_from(reparo)
        sent_key = reparo.robot_key if key == "right" else key
        sent_id = (
            known_id
            if isinstance(known_id, str)
            else recovery_id
            if known_id
            else "00000000-0000-0000-0000-000000000000"
        )
        got = await report(reparo, sent_id, sent_key, {"success": False})

    assert got == status
    assert reparo.reports == []
