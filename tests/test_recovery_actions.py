# pyright: reportAny=false, reportUnknownVariableType=false, reportUnknownArgumentType=false
# (FakeReparo records payloads and replies as decoded JSON, whose values are any JSON.)
"""Recovery actions through the Modalities: `run()` against FakeReparo on real Chromium.

Most tests drive the vision Modality; the protocol loop and the Recovery handler are also
driven with a scripted fake Modality, to see routing and answers from the outside.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping, Sequence
from urllib.parse import urlsplit

import pytest
from playwright.async_api import Browser, BrowserContext, Page

from reparo_playwright_bridge import (
    CheckContext,
    Image,
    Modality,
    Observation,
    Process,
    RecoveryActionDefinition,
    ReparoSettings,
    RunResult,
    TaskContext,
    VisionModality,
    _recovery,
    run,
)
from reparo_playwright_bridge.testing import (
    Act,
    Continue,
    Fail,
    FakeReparo,
    FakeReparoError,
    Locate,
    Observe,
    SendRaw,
    Silence,
    Step,
)
from tests.fixture_server import FixtureServer

# The original UI shows Approve directly; the changed UI hides it behind a menu.
CHANGED_UI = """
<button id="menu" onclick="document.getElementById('approve').hidden = false">More</button>
<button id="approve" hidden
  onclick="document.getElementById('status').textContent = 'approved'">Approve</button>
<p id="status">pending</p>
"""


DONE = {"success": True, "action_type": "click", "error": None}


def action_replies(reparo: FakeReparo) -> list[object]:
    """What the robot answered to actions; the frames of its Observations left out."""
    return [r for r in reparo.replies if isinstance(r, dict) and "success" in r]


def settings(reparo: FakeReparo, **overrides: object) -> ReparoSettings:
    return ReparoSettings(
        base_url=reparo.url,
        robot_key=reparo.robot_key,
        **overrides,  # pyright: ignore[reportArgumentType]
    )


def approval_process() -> Process:
    """open_page -> click_approve -> read_status; met when the status read is `approved`."""
    p = Process("approve requests")
    with p.activity("Approve the request"):

        @p.task("Open the page")
        async def open_page(ctx: TaskContext) -> None:
            _ = await ctx.page.goto("/page")

        @p.task("Click Approve")
        async def click_approve(ctx: TaskContext) -> None:
            await ctx.page.locator("#approve").click(timeout=300)

        @p.task("Read the status")
        async def read_status(ctx: TaskContext) -> None:
            ctx.vars["status"] = await ctx.page.locator("#status").text_content()

    @p.completion_check("The request is approved")
    async def approved(ctx: CheckContext) -> tuple[bool, str | None]:
        status = ctx.vars.get("status")
        return (True, None) if status == "approved" else (False, f"status {status}")

    return p


async def test_a_changed_ui_is_recovered_by_clicks_and_the_run_completes(
    context: BrowserContext, site: FixtureServer
) -> None:
    _ = site.page("/page", CHANGED_UI)
    script: list[Step] = [
        Act("click", point=Locate("#menu")),
        Act("click", point=Locate("#approve")),
        Continue("read_status", []),
    ]

    async with FakeReparo(script, context=context) as reparo:
        result = await run(
            approval_process(), context=context, reparo=settings(reparo), case_id=1
        )

    assert result.outcome == "completed", result.reason
    assert action_replies(reparo) == [DONE, DONE]
    assert [(o.text, o.media_type, o.size) for o in reparo.observations] == [
        (None, "image/jpeg", (1280, 720))
    ] * 2


async def test_by_default_the_payload_defines_the_ten_vision_actions(
    context: BrowserContext, site: FixtureServer
) -> None:
    _ = site.page("/page", CHANGED_UI)
    async with FakeReparo([Fail("no idea")], context=context) as reparo:
        result = await run(
            approval_process(), context=context, reparo=settings(reparo), case_id=1
        )

    assert result.outcome == "recovery_failed"  # FakeReparo found every one usable
    definitions = {d["name"]: d for d in reparo.payloads[0]["recovery_actions"]}
    assert {
        name: list(d["input_schema"]["properties"]) for name, d in definitions.items()
    } == {
        "click": ["point"],
        "double_click": ["point"],
        "right_click": ["point"],
        "hover": ["point"],
        "type_text": ["content"],
        "hotkey": ["key"],
        "key_down": ["key"],
        "key_up": ["key"],
        "scroll": ["direction", "point"],
        "drag": ["start", "end"],
    }
    assert {name: d["description"] for name, d in definitions.items()} == {
        "click": "Left-click on a UI element.",
        "double_click": "Double left-click on a UI element.",
        "right_click": "Right-click on a UI element.",
        "hover": "Move the mouse cursor over a UI element without clicking.",
        "type_text": "Type text into the currently focused input field.",
        "hotkey": (
            "Press a keyboard shortcut (e.g. 'ctrl c', 'alt f4', 'ctrl -' to zoom out, 'ctrl +' to "
            "zoom in). Split keys with a space, use lowercase, max 3 keys. Key names: ctrl, shift, "
            "alt, win, enter, esc, tab, space, backspace, delete, up, down, left, right, pageup, "
            "pagedown, home, end, f1-f12, or the character itself (a, 1, -, +, =)."
        ),
        "key_down": "Press and hold a keyboard key.",
        "key_up": "Release a keyboard key that was held down.",
        "scroll": (
            "Scroll in the given direction ('up', 'down', 'left', 'right') at a screen location."
        ),
        "drag": "Click and drag from one screen location to another.",
    }
    assert definitions["click"] == {
        "name": "click",
        "description": "Left-click on a UI element.",
        "input_schema": {
            "type": "object",
            "properties": {
                "point": {
                    "type": "object",
                    "format": "point",
                    "description": "A point on the UI element.",
                }
            },
            "required": ["point"],
            "additionalProperties": False,
        },
    }


TABS = """
<a id="open" href="/report" target="_blank">Open the report</a>
<p id="status">pending</p>
"""
REPORT = '<h1 id="report">Report</h1><p id="status">approved</p>'


async def test_the_recovery_follows_a_tab_reparo_opens_and_the_continuation_runs_there(
    context: BrowserContext, site: FixtureServer
) -> None:
    _ = site.page("/page", TABS)
    _ = site.page("/report", REPORT)
    script: list[Step] = [
        Act("click", point=Locate("#open")),
        Act("hover", point=Locate("#report")),  # observed and resolved on the new tab
        Continue("read_status", []),
    ]

    async with FakeReparo(script, context=context) as reparo:
        result = await run(
            approval_process(), context=context, reparo=settings(reparo), case_id=1
        )

    # read_status ran on the tab Reparo left active, so the Completion check is met
    assert result.outcome == "completed", result.reason
    assert [urlsplit(p.url).path for p in context.pages] == ["/page", "/report"]
    assert action_replies(reparo)[1] == {**DONE, "action_type": "hover"}


async def test_the_viewport_is_kept_at_its_size_while_the_recovery_runs(
    context: BrowserContext, site: FixtureServer
) -> None:
    _ = site.page("/page", CHANGED_UI)
    script: list[Step] = [Silence(0.5), Observe(), Fail("no idea")]

    async with FakeReparo(script, context=context) as reparo:

        async def resize_once_the_payload_is_sent() -> None:
            await reparo.wait_for_payload()
            await context.pages[-1].set_viewport_size({"width": 640, "height": 480})

        resizer = asyncio.create_task(resize_once_the_payload_is_sent())
        _ = await run(
            approval_process(), context=context, reparo=settings(reparo), case_id=1
        )
        await resizer

    assert [o.size for o in reparo.observations] == [(1280, 720)]
    assert context.pages[-1].viewport_size == {"width": 1280, "height": 720}


async def test_a_page_that_never_settles_is_shown_as_it_is_within_5_seconds(
    context: BrowserContext, site: FixtureServer
) -> None:
    _ = site.page(
        "/page",
        """<script>setInterval(() => {
            document.documentElement.style.background = `hsl(${performance.now() % 360}, 90%, 50%)`;
        }, 10)</script>""",
    )

    async with FakeReparo([Observe(), Fail("no idea")], context=context) as reparo:
        _ = await run(
            approval_process(), context=context, reparo=settings(reparo), case_id=1
        )

    [seen] = reparo.observations
    assert seen.size == (1280, 720)
    assert 4 < seen.seconds < 5


async def test_an_observation_shows_what_the_last_action_set_off_a_moment_later(
    context: BrowserContext, site: FixtureServer
) -> None:
    """The click changes nothing for 0.6 s, so a page that looks settled at once isn't enough."""
    _ = site.page(
        "/page",
        """<button id="menu" onclick="setTimeout(() => {
            document.body.style.background = 'black'; }, 600)">More</button>
        <button id="approve" hidden>Approve</button>""",
    )
    script: list[Step] = [
        Act("click", point=Locate("#menu")),
        Observe(),
        Observe(),
        Fail("no idea"),
    ]

    async with FakeReparo(script, context=context) as reparo:
        _ = await run(
            approval_process(), context=context, reparo=settings(reparo), case_id=1
        )

    before, after, later = [o.image for o in reparo.observations]
    assert after != before
    assert after == later


# --------------------------------------------------------------------------- a scripted fake Modality


class ScriptedModality:
    """A Modality that records what it is asked, on which page, and answers as scripted.

    `sees` is its Observation, or what it raises instead. Each of its `actions` takes a `word`.
    """

    def __init__(
        self,
        name: str,
        actions: Sequence[str] = (),
        *,
        sees: Observation | Exception | None = None,
        seconds: float = 0.0,
        act_raises: Exception | None = None,
    ) -> None:
        self._name: str = name
        self._actions: tuple[str, ...] = tuple(actions)
        self._sees: Observation | Exception = sees or Observation(f"seen by {name}")
        self._seconds: float = seconds
        self._act_raises: Exception | None = act_raises
        self.calls: list[tuple[str, str, object]] = []
        """(`observe` or the action, the page's URL path, the inputs)."""

    @property
    def name(self) -> str:
        return self._name

    @property
    def recovery_actions(self) -> list[RecoveryActionDefinition]:
        schema = {
            "type": "object",
            "properties": {"word": {"type": "string"}},
            "additionalProperties": False,
        }
        return [RecoveryActionDefinition(n, f"Do {n}.", schema) for n in self._actions]

    async def observe(self, page: Page) -> Observation:
        self.calls.append(("observe", urlsplit(page.url).path, None))
        await asyncio.sleep(self._seconds)
        if isinstance(self._sees, Exception):
            raise self._sees
        return self._sees

    async def act(self, page: Page, name: str, inputs: Mapping[str, object]) -> None:
        self.calls.append((name, urlsplit(page.url).path, dict(inputs)))
        await asyncio.sleep(self._seconds)
        if self._act_raises is not None:
            raise self._act_raises


def action(action_type: str, **inputs: object) -> dict[str, object]:
    return {
        "type": "action",
        "content": {"action_type": action_type, "action_inputs": inputs},
    }


SETTLE = Silence(0.5)
"""Lets the robot's replies to blind `SendRaw` requests arrive before the script ends."""


async def recover_with(
    context: BrowserContext,
    site: FixtureServer,
    script: list[Step],
    modalities: Sequence[Modality],
) -> tuple[RunResult, FakeReparo]:
    _ = site.page("/page", CHANGED_UI)
    async with FakeReparo(script, context=context) as reparo:
        result = await run(
            approval_process(),
            context=context,
            reparo=settings(reparo),
            case_id=1,
            modalities=modalities,
        )
    return result, reparo


async def test_the_modalities_make_one_list_and_each_action_goes_to_the_one_that_defines_it(
    context: BrowserContext, site: FixtureServer
) -> None:
    # Both are test doubles: the bridge ships no a11y Modality yet.
    a11y = ScriptedModality("a11y", ["press", "expand"])
    keys = ScriptedModality("keys", ["tap"])
    script: list[Step] = [
        Act("tap", word="one"),
        Act("press", word="two"),
        Continue("read_status", []),
    ]

    _, reparo = await recover_with(context, site, script, (a11y, keys))

    names = [d["name"] for d in reparo.payloads[0]["recovery_actions"]]
    assert names == ["press", "expand", "tap"]
    assert [c for c in keys.calls if c[0] != "observe"] == [
        ("tap", "/page", {"word": "one"})
    ]
    assert [c for c in a11y.calls if c[0] != "observe"] == [
        ("press", "/page", {"word": "two"})
    ]
    assert [r["action_type"] for r in action_replies(reparo)] == ["tap", "press"]  # pyright: ignore[reportIndexIssue]


async def test_an_observation_holds_every_modalitys_text_and_the_first_image(
    context: BrowserContext, site: FixtureServer
) -> None:
    page = await context.new_page()
    first, second = [await page.screenshot(type="png") for _ in range(2)]
    await page.close()
    second += b"another"
    modalities = (
        ScriptedModality("a11y", ["press"]),
        ScriptedModality("one", sees=Observation("one", Image("image/png", first))),
        ScriptedModality("two", sees=Observation(image=Image("image/png", second))),
    )

    _, reparo = await recover_with(
        context, site, [Observe(), Continue("read_status", [])], modalities
    )

    [seen] = reparo.observations
    assert seen.text == "seen by a11y\n\none"
    assert (seen.media_type, seen.image) == ("image/png", first)


async def test_a_modality_that_cannot_see_the_page_says_why_in_the_text(
    context: BrowserContext, site: FixtureServer, caplog: pytest.LogCaptureFixture
) -> None:
    broken = ScriptedModality("broken", ["press"], sees=RuntimeError("boom"))
    script: list[Step] = [Observe(), Continue("read_status", [])]

    with caplog.at_level(logging.WARNING, logger="reparo_playwright_bridge.recovery"):
        _, reparo = await recover_with(
            context, site, script, (broken, ScriptedModality("a11y"))
        )

    [seen] = reparo.observations
    assert seen.text == "The broken Observation failed: boom\n\nseen by a11y"
    assert seen.image is None
    assert "the broken Observation failed (RuntimeError)" in caplog.text


async def test_an_observation_is_answered_before_reparo_gives_up_on_it(
    context: BrowserContext, site: FixtureServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _recovery.OBSERVE_BUDGET < 60, "Reparo waits 60 s"
    monkeypatch.setattr(_recovery, "OBSERVE_BUDGET", 1.5)
    stuck = ScriptedModality("stuck", ["press"], seconds=30)

    _, reparo = await recover_with(
        context, site, [Observe(), Continue("read_status", [])], (stuck,)
    )

    [seen] = reparo.observations
    assert seen.text == "The stuck Observation failed: TimeoutError"
    assert seen.seconds < 3


async def test_requests_the_bridge_cannot_serve_get_failure_replies_and_a_warning(
    context: BrowserContext, site: FixtureServer, caplog: pytest.LogCaptureFixture
) -> None:
    a11y = ScriptedModality("a11y", ["press"])
    script: list[Step] = [
        SendRaw(action("teleport")),
        SendRaw({"type": "action", "content": {"action_type": "press"}}),
        SendRaw({"type": "action", "content": "click it"}),
        SendRaw({"type": "telepathy"}),
        SendRaw("not json"),
        SETTLE,
        Continue("read_status", []),
    ]

    with caplog.at_level(logging.WARNING, logger="reparo_playwright_bridge.recovery"):
        _, reparo = await recover_with(context, site, script, (a11y,))

    assert reparo.replies == [
        {
            "success": False,
            "action_type": "teleport",
            "error": "this robot defines no Recovery action teleport",
        },
        {
            "success": False,
            "action_type": "press",
            "error": "action_inputs must be an object",
        },
        {
            "success": False,
            "action_type": "unknown",
            "error": "an action's content must be an object",
        },
        {"success": False, "error": "unsupported message type telepathy"},
        {"success": False, "error": "unsupported message type <unparseable>"},
    ]
    assert a11y.calls == []
    warnings = [
        r.getMessage()
        for r in caplog.records
        if r.name == "reparo_playwright_bridge.recovery"
        and r.levelno == logging.WARNING
    ]
    assert len(warnings) == 5
    assert "unsupported message type telepathy" in warnings[3]


async def test_a_modality_that_raises_gets_a_failure_reply(
    context: BrowserContext, site: FixtureServer
) -> None:
    crashing = ScriptedModality("a11y", ["press"], act_raises=RuntimeError("boom"))
    script: list[Step] = [Act("press"), Continue("read_status", [])]

    _, reparo = await recover_with(context, site, script, (crashing,))

    assert action_replies(reparo) == [
        {"success": False, "action_type": "press", "error": "boom"}
    ]


async def test_requests_are_answered_in_order_and_pings_while_an_action_is_performed(
    context: BrowserContext, site: FixtureServer
) -> None:
    _ = site.page("/page", CHANGED_UI)
    slow = ScriptedModality("a11y", ["press", "tap"], seconds=0.8)
    script: list[Step] = [
        SendRaw(action("press")),
        SendRaw(action("tap")),
        Silence(2.0),
        Continue("read_status", []),
    ]

    # FakeReparo fails the test if it hears nothing for 0.3 s
    async with FakeReparo(script, ping_interval=0.05, pong_timeout=0.3) as reparo:
        _ = await run(
            approval_process(),
            context=context,
            reparo=settings(reparo),
            case_id=1,
            modalities=(slow,),
        )

    assert reparo.replies == [
        {**DONE, "action_type": "press"},
        {**DONE, "action_type": "tap"},
    ]


# --------------------------------------------------------------------------- run-start checks


@pytest.mark.parametrize(
    ("modalities", "in_reason"),
    [
        ((), "no loaded Modality defines a Recovery action (loaded: none)"),
        ((ScriptedModality("a11y"),), "a Recovery action (loaded: a11y)"),
        (
            (ScriptedModality("a11y", ["click"]), VisionModality()),
            "two Recovery actions are named click",
        ),
    ],
    ids=["none", "no actions", "one action name twice"],
)
async def test_unusable_modalities_end_the_run_local_before_any_event(
    context: BrowserContext,
    site: FixtureServer,
    modalities: Sequence[Modality],
    in_reason: str,
) -> None:
    _ = site.page("/page", CHANGED_UI)
    async with FakeReparo([Fail("unreached")], context=context) as reparo:
        result = await run(
            approval_process(),
            context=context,
            reparo=settings(reparo),
            case_id=1,
            modalities=modalities,
        )

    assert result.outcome == "local"
    assert result.failure is not None
    assert result.failure.type == "local"
    assert result.reason is not None
    assert in_reason in result.reason
    assert reparo.payloads == []
    assert all(p.url == "about:blank" for p in context.pages)


async def test_vision_needs_a_fixed_viewport_or_the_run_ends_local_before_any_event(
    browser: Browser, site: FixtureServer
) -> None:
    _ = site.page("/page", CHANGED_UI)
    context = await browser.new_context(no_viewport=True, base_url=site.url)
    try:
        async with FakeReparo([Fail("unreached")]) as reparo:
            result = await run(
                approval_process(), context=context, reparo=settings(reparo), case_id=1
            )
        pages = [p.url for p in context.pages]
    finally:
        await context.close()

    assert result.outcome == "local"
    assert result.failure is not None
    assert result.failure.type == "local"
    assert result.reason is not None
    assert "fixed viewport" in result.reason
    assert reparo.payloads == []
    assert pages == ["about:blank"]


async def test_without_vision_a_context_without_a_fixed_viewport_is_fine(
    browser: Browser, site: FixtureServer
) -> None:
    _ = site.page("/page", CHANGED_UI)
    context = await browser.new_context(no_viewport=True, base_url=site.url)
    try:
        async with FakeReparo([Fail("no idea")]) as reparo:
            result = await run(
                approval_process(),
                context=context,
                reparo=settings(reparo),
                case_id=1,
                modalities=(ScriptedModality("a11y", ["press"]),),
            )
    finally:
        await context.close()

    assert result.outcome == "recovery_failed"


# --------------------------------------------------------------------------- FakeReparo's checks


async def test_a_locate_that_matches_nothing_fails_loudly(
    context: BrowserContext, site: FixtureServer
) -> None:
    _ = site.page("/page", CHANGED_UI)
    script: list[Step] = [Act("click", point=Locate("#nowhere")), Fail("unreached")]

    with pytest.raises(FakeReparoError, match="#nowhere"):
        async with FakeReparo(script, context=context) as reparo:
            _ = await run(
                approval_process(), context=context, reparo=settings(reparo), case_id=1
            )


async def test_fake_reparo_checks_an_observations_image_against_the_viewport(
    context: BrowserContext, site: FixtureServer
) -> None:
    page = await context.new_page()
    small = await page.screenshot(
        type="jpeg", clip={"x": 0, "y": 0, "width": 100, "height": 50}
    )
    await page.close()
    sees = Observation(image=Image("image/jpeg", small))
    liar = ScriptedModality("vision", ["press"], sees=sees)

    with pytest.raises(FakeReparoError, match="100x50, not the expected 1280x720"):
        _ = await recover_with(
            context, site, [Observe(), Continue("read_status", [])], (liar,)
        )
