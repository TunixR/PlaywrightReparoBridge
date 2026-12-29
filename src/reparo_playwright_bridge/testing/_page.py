"""What FakeReparo needs a page for: `Locate` Points and the viewport size."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import override

import fake_reparo
from playwright.async_api import BrowserContext, Page

from reparo_playwright_bridge._context import latest_open_page


@dataclass(frozen=True)
class Locate(fake_reparo.DeferredPoint):
    """A Point resolved just before sending: the centre of `selector`'s bounding box on the active
    page, in the pixels of the vision Modality's screenshot. A selector that matches nothing fails
    the script loudly.
    """

    selector: str


class FakeReparo(fake_reparo.FakeReparo):
    """`fake_reparo.FakeReparo` on the run's `BrowserContext`.

    `context` is needed only to resolve `Locate` Points and to check that an Observation's image has
    the viewport's size. Point `ReparoSettings(base_url=reparo.url, robot_key=reparo.robot_key)` at
    it.
    """

    def __init__(
        self,
        script: Sequence[fake_reparo.Step],
        context: BrowserContext | None = None,
        *,
        ping_interval: float = fake_reparo.PING_INTERVAL,
        pong_timeout: float = fake_reparo.PONG_TIMEOUT,
    ) -> None:
        super().__init__(script, ping_interval=ping_interval, pong_timeout=pong_timeout)
        self._context: BrowserContext | None = context

    def _active_page(self) -> Page | None:
        return None if self._context is None else latest_open_page(self._context)

    @override
    def image_size(self) -> fake_reparo.Size | None:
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
