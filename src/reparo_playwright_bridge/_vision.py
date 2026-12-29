"""VisionModality: Reparo sees screenshots and aims Recovery actions at Points on them."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import timedelta

from playwright.async_api import Page

from reparo_playwright_bridge._keys import DEFAULT_KEY_TABLE, map_key, split_hotkey
from reparo_playwright_bridge._modality import (
    Image,
    Observation,
    RecoveryActionDefinition,
)

DEFAULT_SCROLL_MAGNITUDE = 300
DEFAULT_DRAG_STEPS = 20
DEFAULT_SCREENSHOT_BUDGET = timedelta(seconds=15)
CAPTURE_INTERVAL = 0.25
"""Seconds between two captures while the page settles."""
SETTLE_BUDGET = 4.0
"""Seconds the page has to settle; one that never does (an animation) is shown as it is then."""


def _string(description: str, **more: object) -> dict[str, object]:
    return {"type": "string", "description": description, **more}


def _point_at(description: str) -> dict[str, object]:
    return {"type": "object", "format": "point", "description": description}


def _action(
    name: str, description: str, **inputs: dict[str, object]
) -> RecoveryActionDefinition:
    """A definition whose `inputs` are all required."""
    schema: dict[str, object] = {
        "type": "object",
        "properties": inputs,
        "required": list(inputs),
        "additionalProperties": False,
    }
    return RecoveryActionDefinition(name, description, schema)


_ELEMENT = _point_at("A point on the UI element.")

# The descriptions are the ones Reparo's agents were tuned with before contract version 4, but for
# what they said of coordinates.
RECOVERY_ACTIONS = (
    _action("click", "Left-click on a UI element.", point=_ELEMENT),
    _action("double_click", "Double left-click on a UI element.", point=_ELEMENT),
    _action("right_click", "Right-click on a UI element.", point=_ELEMENT),
    _action(
        "hover",
        "Move the mouse cursor over a UI element without clicking.",
        point=_ELEMENT,
    ),
    _action(
        "type_text",
        "Type text into the currently focused input field.",
        content=_string("Text to type. Use \\n at the end to submit (press Enter)."),
    ),
    _action(
        "hotkey",
        "Press a keyboard shortcut (e.g. 'ctrl c', 'alt f4', 'ctrl -' to zoom out, "
        + "'ctrl +' to zoom in). Split keys with a space, use lowercase, max 3 keys. "
        + "Key names: ctrl, shift, alt, win, enter, esc, tab, space, backspace, delete, up, down, "
        + "left, right, pageup, pagedown, home, end, f1-f12, or the character itself "
        + "(a, 1, -, +, =).",
        key=_string(
            "Space-separated key names in lowercase, e.g. 'ctrl v' or 'ctrl shift s'."
        ),
    ),
    _action(
        "key_down",
        "Press and hold a keyboard key.",
        key=_string("Key name, e.g. 'shift', 'ctrl', 'alt'."),
    ),
    _action(
        "key_up",
        "Release a keyboard key that was held down.",
        key=_string("Key name, e.g. 'shift', 'ctrl', 'alt'."),
    ),
    _action(
        "scroll",
        "Scroll in the given direction ('up', 'down', 'left', 'right') at a screen location.",
        direction=_string(
            "The direction to scroll.", enum=["up", "down", "left", "right"]
        ),
        point=_point_at(
            "A point inside the area to scroll (the page, a list, or a specific element)."
        ),
    ),
    _action(
        "drag",
        "Click and drag from one screen location to another.",
        start=_point_at("Drag origin."),
        end=_point_at("Drag destination."),
    ),
)


class VisionModality:
    """Screenshot Observations, and mouse and keyboard Recovery actions aimed at Points on them.

    Settings: `scroll_magnitude` (CSS px per `scroll`), `drag_steps` (interpolated mouse moves
    per `drag`), `screenshot_budget` (how long a screenshot may take) and `key_table` (the key
    names Reparo's agents write to Playwright key names; defaults to `DEFAULT_KEY_TABLE`).
    """

    def __init__(
        self,
        *,
        scroll_magnitude: int = DEFAULT_SCROLL_MAGNITUDE,
        drag_steps: int = DEFAULT_DRAG_STEPS,
        screenshot_budget: timedelta = DEFAULT_SCREENSHOT_BUDGET,
        key_table: Mapping[str, str] = DEFAULT_KEY_TABLE,
    ) -> None:
        if scroll_magnitude < 1 or drag_steps < 1:
            raise ValueError("scroll_magnitude and drag_steps must be at least 1")
        if screenshot_budget <= timedelta(0):
            raise ValueError("screenshot_budget must be positive")
        self.scroll_magnitude: int = scroll_magnitude
        self.drag_steps: int = drag_steps
        self.screenshot_budget: timedelta = screenshot_budget
        self.key_table: Mapping[str, str] = key_table

    @property
    def name(self) -> str:
        return "vision"

    @property
    def recovery_actions(self) -> tuple[RecoveryActionDefinition, ...]:
        return RECOVERY_ACTIONS

    async def observe(self, page: Page) -> Observation:
        """The page once two captures in a row match, or as it is after `SETTLE_BUDGET`."""
        loop = asyncio.get_running_loop()
        settle_by = loop.time() + SETTLE_BUDGET
        shot, previous = await self._capture(page), None
        while shot != previous and loop.time() < settle_by:
            await asyncio.sleep(CAPTURE_INTERVAL)
            shot, previous = await self._capture(page), shot
        return Observation(image=Image("image/jpeg", shot))

    async def _capture(self, page: Page) -> bytes:
        """A viewport-only JPEG at CSS scale, so its pixels are the mouse's coordinates."""
        return await page.screenshot(
            type="jpeg",
            scale="css",
            full_page=False,
            timeout=self.screenshot_budget.total_seconds() * 1000,
        )

    async def act(self, page: Page, name: str, inputs: Mapping[str, object]) -> None:
        """Perform one of `RECOVERY_ACTIONS` on `page`."""
        mouse, keyboard = page.mouse, page.keyboard
        match name:
            case "click":
                await mouse.click(*_point(inputs, "point"))
            case "double_click":
                await mouse.dblclick(*_point(inputs, "point"))
            case "right_click":
                await mouse.click(*_point(inputs, "point"), button="right")
            case "hover":
                await mouse.move(*_point(inputs, "point"))
            case "type_text":
                content = _text(inputs, "content")
                await keyboard.insert_text(content.rstrip("\n"))
                if content.endswith("\n"):
                    await keyboard.press("Enter")
            case "hotkey":
                keys = split_hotkey(_text(inputs, "key"))
                if not keys:
                    raise ValueError("hotkey requires one or more keys")
                await keyboard.press("+".join(self._key(k) for k in keys))
            case "key_down":
                await keyboard.down(self._single_key(inputs))
            case "key_up":
                await keyboard.up(self._single_key(inputs))
            case "scroll":
                await self._scroll(page, inputs)
            case "drag":
                start, end = _point(inputs, "start"), _point(inputs, "end")
                await mouse.move(*start)
                await mouse.down()
                await mouse.move(*end, steps=self.drag_steps)
                await mouse.up()
            case _:
                raise ValueError(f"vision has no Recovery action {name}")

    async def _scroll(self, page: Page, inputs: Mapping[str, object]) -> None:
        step = self.scroll_magnitude
        match inputs.get("direction"):
            case "down":
                dx, dy = 0, step
            case "up":
                dx, dy = 0, -step
            case "right":
                dx, dy = step, 0
            case "left":
                dx, dy = -step, 0
            case _:
                raise ValueError("direction must be 'up', 'down', 'left' or 'right'")
        await page.mouse.move(*_point(inputs, "point"))
        await page.mouse.wheel(dx, dy)

    def _key(self, name: str) -> str:
        return map_key(name, self.key_table)

    def _single_key(self, inputs: Mapping[str, object]) -> str:
        raw = _text(inputs, "key")
        name = raw if raw == " " else raw.strip()  # a bare space is the space bar
        if not name:
            raise ValueError("key must name a key")
        return self._key(name)


def _point(inputs: Mapping[str, object], field: str) -> tuple[int, int]:
    """The Point in `inputs[field]`: pixels of the screenshot, which are the viewport's CSS pixels."""
    match inputs.get(field):
        case {"x": int() as x, "y": int() as y}:
            return x, y
        case _:
            raise ValueError(f"{field} must be a Point: whole numbers x and y")


def _text(inputs: Mapping[str, object], field: str) -> str:
    value = inputs.get(field)
    if not isinstance(value, str):
        raise TypeError(f"{field} must be text")
    return value
