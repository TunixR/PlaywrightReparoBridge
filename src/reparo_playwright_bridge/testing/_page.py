"""What FakeReparo needs a page for: `Locate` targets and the viewport size."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import override

import fake_reparo
from playwright.async_api import BrowserContext, Page

from reparo_playwright_bridge._context import latest_open_page


@dataclass(frozen=True)
class Locate(fake_reparo.DeferredPoint):
    """A point target resolved just before sending: the centre of `selector`'s bounding box, in
    CSS pixels, on the active page. A selector that matches nothing fails the script loudly.

    It only makes sense for `coordinates` targeting (`start_box` / `end_box`), which the vision
    Modality owns.
    """

    selector: str


class FakeReparo(fake_reparo.FakeReparo):
    """`fake_reparo.FakeReparo` on the run's `BrowserContext`.

    `context` is needed only to resolve `Locate` targets and to check screenshot replies against
    the viewport size. Point `ReparoSettings(base_url=reparo.url, robot_key=reparo.robot_key)` at
    it; add `eval_agent_id=reparo.agent_id` to reach it on the eval endpoint.
    """

    def __init__(
        self,
        script: Sequence[fake_reparo.Step],
        context: BrowserContext | None = None,
        *,
        ping_interval: float = fake_reparo.PING_INTERVAL,
    ) -> None:
        super().__init__(script, ping_interval=ping_interval)
        self._context: BrowserContext | None = context

    def _active_page(self) -> Page | None:
        return None if self._context is None else latest_open_page(self._context)

    @override
    def screenshot_size(self) -> fake_reparo.Size | None:
        page = self._active_page()
        viewport = None if page is None else page.viewport_size
        return None if viewport is None else (viewport["width"], viewport["height"])

    @override
    async def locate(self, target: fake_reparo.DeferredPoint) -> Sequence[float]:
        if not isinstance(target, Locate):
            return await super().locate(target)
        page = self._active_page()
        if page is None:
            raise RuntimeError(
                f"{target!r} needs FakeReparo(..., context=...) with an open page"
            )
        locator = page.locator(target.selector)
        box = None if await locator.count() == 0 else await locator.first.bounding_box()
        if box is None:
            raise RuntimeError(f"{target!r} matched no visible element")
        return [box["x"] + box["width"] / 2, box["y"] + box["height"] / 2]
