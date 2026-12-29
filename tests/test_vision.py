"""The vision Modality seam: `VisionModality.observe` / `act` on real headless Chromium.

Actions are fed as Reparo sends them (a name, plus the inputs its definition asks for) and
checked on the fixture page's DOM state.
"""

import asyncio
from collections.abc import AsyncIterator
from datetime import timedelta

import pytest
from playwright.async_api import Browser, BrowserContext, Page
from playwright.async_api import Error as PlaywrightError

from reparo_playwright_bridge import DomModality, Modality, VisionModality
from tests.fixture_server import FixtureServer


def test_vision_is_a_modality_with_moderate_defaults() -> None:
    vision: Modality = VisionModality()

    assert vision.name == "vision"
    assert vision.scroll_magnitude == 300
    assert vision.drag_steps == 20
    assert vision.screenshot_budget == timedelta(seconds=15)
    assert vision.key_table["pagedown"] == "PageDown"


def jpeg_size(data: bytes) -> tuple[int, int]:
    """The (width, height) in a JPEG's start-of-frame header."""
    assert data[:3] == b"\xff\xd8\xff", "not a JPEG"
    i = 2
    while i < len(data):
        marker, length = data[i + 1], int.from_bytes(data[i + 2 : i + 4])
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            height = int.from_bytes(data[i + 5 : i + 7])
            width = int.from_bytes(data[i + 7 : i + 9])
            return width, height
        i += 2 + length
    raise AssertionError("no start-of-frame marker")


@pytest.fixture
async def page(context: BrowserContext, site: FixtureServer) -> Page:
    page = await context.new_page()
    _ = await page.goto(site.page("/plain", "<h1>Plain</h1>"))
    return page


async def shot_of(page: Page) -> bytes:
    """The JPEG `VisionModality` observes; it says nothing in text."""
    seen = await VisionModality().observe(page)
    assert seen.text is None
    assert seen.image is not None
    assert seen.image.media_type == "image/jpeg"
    return seen.image.data


async def test_observe_returns_a_viewport_jpeg(page: Page) -> None:
    assert jpeg_size(await shot_of(page)) == (1280, 720)


@pytest.fixture
async def hidpi_page(browser: Browser, site: FixtureServer) -> AsyncIterator[Page]:
    context = await browser.new_context(
        viewport={"width": 800, "height": 600}, device_scale_factor=2
    )
    page = await context.new_page()
    _ = await page.goto(site.page("/tall", "<div style='height:5000px'>Tall</div>"))
    yield page
    await context.close()


async def test_observe_is_at_css_scale_and_viewport_only_on_a_hidpi_page(
    hidpi_page: Page,
) -> None:
    assert jpeg_size(await shot_of(hidpi_page)) == (800, 600)


async def test_observe_waits_until_the_page_stops_changing(page: Page) -> None:
    """The page turns through colours for 0.8 s, then stays black."""
    await page.evaluate(
        """() => {
            const started = performance.now();
            const turn = () => {
                const since = performance.now() - started;
                document.body.style.background = since < 800 ? `hsl(${since}, 90%, 50%)` : 'black';
                if (since < 800) requestAnimationFrame(turn);
            };
            turn();
        }"""
    )

    shot = await shot_of(page)

    assert await page.evaluate("document.body.style.background") == "black"
    assert shot == await shot_of(page)


async def test_a_page_that_never_settles_is_shown_as_it_is_within_5_seconds(
    page: Page,
) -> None:
    await page.evaluate(
        """() => setInterval(() => {
            document.body.style.background = `hsl(${performance.now() % 360}, 90%, 50%)`;
        }, 10)"""
    )
    loop = asyncio.get_running_loop()
    started = loop.time()

    shot = await shot_of(page)

    assert jpeg_size(shot) == (1280, 720)
    assert 3.5 < loop.time() - started < 5


# --------------------------------------------------------------------------- Actions

# Every target sits at a fixed CSS position in the 1280x720 viewport; its centre is in the
# comment. The page records what happened to it in `window.events`.
CONTROLS = """
<style>
  body { margin: 0; }
  .at { position: absolute; width: 100px; height: 40px; margin: 0; padding: 0; box-sizing: border-box; }
</style>
<button id="click" class="at" style="left:0; top:0">Click</button>          <!-- (50, 20) -->
<button id="double" class="at" style="left:200px; top:0">Double</button>    <!-- (250, 20) -->
<button id="right" class="at" style="left:400px; top:0">Right</button>      <!-- (450, 20) -->
<div id="hover" class="at" style="left:600px; top:0">Hover</div>             <!-- (650, 20) -->
<form id="form" onsubmit="record('submit'); return false">
  <input id="text" class="at" style="left:0; top:100px; width:300px">        <!-- (150, 120) -->
</form>
<div id="scroller" class="at" style="left:0; top:200px; width:300px; height:200px; overflow:auto">
  <div style="width:3000px; height:3000px"></div>
</div>                                                                       <!-- (150, 300) -->
<div id="source" class="at" style="left:400px; top:200px">Source</div>      <!-- (450, 220) -->
<div id="target" class="at" style="left:800px; top:200px">Target</div>      <!-- (850, 220) -->
<script>
  window.events = [];
  const record = (event) => window.events.push(event);
  const on = (id, type, handler) => document.getElementById(id).addEventListener(type, handler);
  on("click", "click", () => record("click"));
  on("double", "dblclick", () => record("dblclick"));
  on("right", "contextmenu", (e) => { e.preventDefault(); record("contextmenu"); });
  on("hover", "mouseenter", () => record("hover"));
  document.addEventListener("keydown", (e) => record("keydown:" + e.key));
  document.addEventListener("keyup", (e) => record("keyup:" + e.key));
  let moves = null;
  on("source", "mousedown", () => { moves = 0; });
  document.addEventListener("mousemove", () => { if (moves !== null) moves += 1; });
  document.addEventListener("mouseup", (e) => {
    if (moves === null) return;
    record("drop:" + document.elementFromPoint(e.clientX, e.clientY).id + ":" + moves);
    moves = null;
  });
</script>
"""


@pytest.fixture
async def controls(context: BrowserContext, site: FixtureServer) -> Page:
    page = await context.new_page()
    _ = await page.goto(site.page("/controls", CONTROLS))
    return page


async def act(page: Page, name: str, **inputs: object) -> None:
    await VisionModality().act(page, name, inputs)


def at(x: int, y: int) -> dict[str, int]:
    """A Point, as Reparo sends it."""
    return {"x": x, "y": y}


NOTE = at(150, 120)
"""In the middle of the text field."""


async def events(page: Page) -> list[str]:
    return await page.evaluate("window.events")  # pyright: ignore[reportAny]


@pytest.mark.parametrize(
    ("name", "point", "event"),
    [
        ("click", at(50, 20), "click"),
        ("double_click", at(250, 20), "dblclick"),
        ("right_click", at(450, 20), "contextmenu"),
        ("hover", at(650, 20), "hover"),
    ],
)
async def test_pointer_actions_reach_the_element_at_the_point(
    controls: Page, name: str, point: dict[str, int], event: str
) -> None:
    await act(controls, name, point=point)

    assert event in await events(controls)


@pytest.mark.parametrize("x", [0, 1, 99])
async def test_a_point_is_a_pixel_and_never_a_fraction_of_the_viewport(
    controls: Page, x: int
) -> None:
    await act(controls, "click", point=at(x, 1))

    assert await events(controls) == ["click"]


async def test_type_text_inserts_the_text_where_the_focus_is(controls: Page) -> None:
    await act(controls, "click", point=NOTE)

    await act(controls, "type_text", content="Ana López")

    assert await controls.locator("#text").input_value() == "Ana López"
    assert "submit" not in await events(controls)


async def test_type_text_with_a_trailing_newline_inserts_the_text_then_presses_enter(
    controls: Page,
) -> None:
    await act(controls, "click", point=NOTE)

    await act(controls, "type_text", content="Ana\n")

    assert await controls.locator("#text").input_value() == "Ana"
    assert await events(controls) == ["keydown:Enter", "submit", "keyup:Enter"]


@pytest.mark.parametrize("chord", ["ctrl a", "ctrl+a", "control + a"])
async def test_hotkey_presses_the_mapped_chord(controls: Page, chord: str) -> None:
    await act(controls, "click", point=NOTE)
    await act(controls, "type_text", content="old text")

    await act(controls, "hotkey", key=chord)
    await act(controls, "type_text", content="new")

    assert await controls.locator("#text").input_value() == "new"


@pytest.mark.parametrize(
    ("name", "key"),
    [
        ("ctrl", "Control"),
        ("control", "Control"),
        ("shift", "Shift"),
        ("alt", "Alt"),
        ("win", "Meta"),
        ("cmd", "Meta"),
        ("enter", "Enter"),
        ("esc", "Escape"),
        ("escape", "Escape"),
        ("tab", "Tab"),
        ("space", " "),
        ("backspace", "Backspace"),
        ("delete", "Delete"),
        ("up", "ArrowUp"),
        ("down", "ArrowDown"),
        ("left", "ArrowLeft"),
        ("right", "ArrowRight"),
        ("pageup", "PageUp"),
        ("pagedown", "PageDown"),
        ("pgdown", "PageDown"),
        ("home", "Home"),
        ("end", "End"),
        ("f5", "F5"),
        ("minus", "-"),
        ("a", "a"),
        ("A", "A"),
        ("-", "-"),
        ("ENTER", "Enter"),
    ],
)
async def test_the_key_table_maps_pyautogui_names_to_playwright_keys(
    controls: Page, name: str, key: str
) -> None:
    await act(controls, "key_down", key=name)
    await act(controls, "key_up", key=name)

    assert await events(controls) == [f"keydown:{key}", f"keyup:{key}"]


async def scroll_position(page: Page) -> list[int]:
    return await page.evaluate(  # pyright: ignore[reportAny]
        "(() => { const s = document.getElementById('scroller'); return [s.scrollLeft, s.scrollTop]; })()"
    )


@pytest.mark.parametrize(
    ("direction", "position"),
    [("down", [0, 300]), ("right", [300, 0])],
)
async def test_scroll_wheels_the_element_under_the_point_by_the_magnitude(
    controls: Page, direction: str, position: list[int]
) -> None:
    await act(controls, "scroll", point=at(150, 300), direction=direction)

    await expect_scroll(controls, position)


async def test_scroll_up_and_left_wheel_back_with_a_configured_magnitude(
    controls: Page,
) -> None:
    vision = VisionModality(scroll_magnitude=100)
    for direction in ("down", "down", "right", "right", "up", "left"):
        inputs = {"point": at(150, 300), "direction": direction}
        await vision.act(controls, "scroll", inputs)

    await expect_scroll(controls, [100, 100])


async def expect_scroll(page: Page, position: list[int]) -> None:
    # Wheel scrolling lands asynchronously; poll briefly.
    for _ in range(50):
        if await scroll_position(page) == position:
            return
        await page.wait_for_timeout(20)
    assert await scroll_position(page) == position


async def test_drag_presses_moves_in_steps_and_releases_at_the_end(
    controls: Page,
) -> None:
    await act(controls, "drag", start=at(450, 220), end=at(850, 220))

    assert await events(controls) == ["drop:target:20"]


async def test_drag_steps_are_a_setting(controls: Page) -> None:
    inputs = {"start": at(450, 220), "end": at(850, 220)}
    await VisionModality(drag_steps=5).act(controls, "drag", inputs)

    assert await events(controls) == ["drop:target:5"]


# --------------------------------------------------------------------------- Failures


async def test_a_key_playwright_does_not_know_fails_the_action(controls: Page) -> None:
    with pytest.raises(PlaywrightError, match="notakey"):
        await act(controls, "hotkey", key="ctrl notakey")


@pytest.mark.parametrize(
    ("name", "inputs", "why"),
    [
        ("click", {}, "point must be a Point"),
        ("click", {"point": [50, 20]}, "point must be a Point"),
        ("click", {"point": {"x": 50.5, "y": 20}}, "point must be a Point"),
        ("drag", {"start": at(1, 1)}, "end must be a Point"),
        ("scroll", {"point": at(150, 300), "direction": "sideways"}, "direction"),
        ("type_text", {}, "content must be text"),
        ("hotkey", {"key": " "}, "one or more keys"),
        ("key_down", {"key": ""}, "key must name a key"),
        ("left_single", {"point": at(50, 20)}, "no Recovery action left_single"),
        ("wait", {}, "no Recovery action wait"),
    ],
)
async def test_malformed_actions_fail_with_a_reason_and_touch_nothing(
    controls: Page, name: str, inputs: dict[str, object], why: str
) -> None:
    with pytest.raises((TypeError, ValueError), match=why):
        await act(controls, name, **inputs)

    assert await events(controls) == []


def test_dom_modality_is_not_available_yet() -> None:
    with pytest.raises(NotImplementedError, match="DomModality is not available yet"):
        _ = DomModality()
