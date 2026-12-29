"""DomModality: the planned DOM Modality, not available yet."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Never

from playwright.async_api import Page

from reparo_playwright_bridge._modality import RecoveryActionDefinition

_NOT_AVAILABLE = (
    "DomModality is not available yet: this bridge doesn't have DOM Observations, "
    "or Recovery actions aimed by selector"
)


class DomModality:
    """The DOM Modality: DOM Observations, and Recovery actions aimed by selector.

    Not available yet: constructing it raises `NotImplementedError`.
    """

    def __init__(self) -> None:
        raise NotImplementedError(_NOT_AVAILABLE)

    @property
    def name(self) -> str:
        return "dom"

    @property
    def recovery_actions(self) -> tuple[RecoveryActionDefinition, ...]:
        return ()

    async def observe(self, page: Page) -> Never:
        del page
        raise NotImplementedError(_NOT_AVAILABLE)

    async def act(self, page: Page, name: str, inputs: Mapping[str, object]) -> Never:
        del page, name, inputs
        raise NotImplementedError(_NOT_AVAILABLE)
