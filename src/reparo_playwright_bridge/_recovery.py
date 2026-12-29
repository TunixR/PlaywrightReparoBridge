"""The Recovery handler: serves Reparo's Observations and Recovery actions through the Modalities."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from typing import cast

from playwright.async_api import BrowserContext, Page, ViewportSize

from reparo_playwright_bridge._context import latest_open_page
from reparo_playwright_bridge._log import recovery_log
from reparo_playwright_bridge._modality import (
    Modality,
    Observation,
    RecoveryActionDefinition,
)

VISION = "vision"
REGISTER_SECONDS = 1.0
"""The pause before the first look at the page, so the last action has time to take effect."""
OBSERVE_BUDGET = 50.0
"""Seconds an Observation may take. Reparo ends a Recovery whose `observe` goes 60 s unanswered."""


class RecoveryHandler:
    """Serves Reparo through the loaded Modalities, most preferred first.

    Their Recovery actions make one list, and an action is matched to it by name, so two with the
    same name raise `ValueError`. Built once per run.
    """

    def __init__(self, modalities: Sequence[Modality]) -> None:
        self.modalities: tuple[Modality, ...] = tuple(modalities)
        self.definitions: list[RecoveryActionDefinition] = []
        """Every Recovery action Reparo may ask for."""
        self._by_action: dict[str, Modality] = {}
        for modality in self.modalities:
            for definition in modality.recovery_actions:
                name = definition.name
                if name in self._by_action:
                    raise ValueError(f"two Recovery actions are named {name}")
                self._by_action[name] = modality
                self.definitions.append(definition)

    @property
    def needs_fixed_viewport(self) -> bool:
        """`vision` maps screenshot pixels onto the mouse, so it needs a fixed viewport."""
        return any(m.name == VISION for m in self.modalities)

    def modality_for(self, action: str) -> Modality | None:
        """The Modality that defines `action`."""
        return self._by_action.get(action)

    def recovering(
        self, context: BrowserContext, log_fields: Mapping[str, object]
    ) -> RecoverySession:
        """A session serving one Recovery on `context`, logging with `log_fields`."""
        return RecoverySession(self, context, log_fields)


class RecoverySession:
    """Serves the requests of one Recovery on the active page.

    The active page is the most recently opened page still open, so a tab Reparo opens is
    followed, and stays the page the Continuation's Tasks run on. The viewport is kept at its
    size when the Recovery started.
    """

    def __init__(
        self,
        handler: RecoveryHandler,
        context: BrowserContext,
        log_fields: Mapping[str, object],
    ) -> None:
        self._handler: RecoveryHandler = handler
        self._context: BrowserContext = context
        self._log_fields: dict[str, object] = dict(log_fields)
        """Where in the run this Recovery is (`case_id`, `task_id`, `activity_id`,
        `loop_iteration`), attached to every log record it writes."""
        page = latest_open_page(context)
        self._viewport: ViewportSize | None = (
            None if page is None else page.viewport_size
        )

    async def _active_page(self) -> Page | None:
        page = latest_open_page(self._context)
        viewport = self._viewport
        if page is not None and viewport is not None and page.viewport_size != viewport:
            await page.set_viewport_size(viewport)
        return page

    def _refused(self, action_type: str, error: str) -> dict[str, object]:
        recovery_log.warning(
            "cannot serve Reparo's request: %s", error, extra=self._log_fields
        )
        return _reply(action_type, error)

    async def observe(self) -> Observation:
        """What every Modality sees of the settled page: their texts, and the first image there is.

        A Modality that can't see the page says why in the text, so Reparo always gets an answer.
        """
        loop = asyncio.get_running_loop()
        answer_by = loop.time() + OBSERVE_BUDGET
        await asyncio.sleep(REGISTER_SECONDS)
        seen = [
            await self._observe_with(m, answer_by) for m in self._handler.modalities
        ]
        texts = [o.text for o in seen if o.text is not None]
        images = [o.image for o in seen if o.image is not None]
        return Observation(
            "\n\n".join(texts) if texts else None, images[0] if images else None
        )

    async def _observe_with(self, modality: Modality, answer_by: float) -> Observation:
        try:
            async with asyncio.timeout_at(answer_by):
                page = await self._active_page()
                if page is None:
                    raise RuntimeError("no page is open")
                observation = await modality.observe(page)
        except Exception as exc:  # noqa: BLE001  # the failure becomes the answer
            recovery_log.warning(
                "the %s Observation failed (%s)",
                modality.name,
                type(exc).__name__,
                extra=self._log_fields,
            )
            why = str(exc) or type(exc).__name__
            return Observation(f"The {modality.name} Observation failed: {why}")
        image = observation.image
        recovery_log.debug(
            "%s Observation made: %s, %d bytes of image",
            modality.name,
            _viewport_text(page.viewport_size),
            0 if image is None else len(image.data),
            extra=self._log_fields,
        )
        return observation

    async def act(self, content: object) -> dict[str, object]:
        """Perform one Recovery action and reply `{success, action_type, error}`."""
        if not isinstance(content, Mapping):
            return self._refused("unknown", "an action's content must be an object")
        action = cast("Mapping[str, object]", content)
        action_type = str(action.get("action_type", "unknown"))
        inputs = action.get("action_inputs")
        if not isinstance(inputs, Mapping):
            return self._refused(action_type, "action_inputs must be an object")
        modality = self._handler.modality_for(action_type)
        if modality is None:
            return self._refused(
                action_type, f"this robot defines no Recovery action {action_type}"
            )
        error = None
        try:
            page = await self._active_page()
            if page is None:
                raise RuntimeError("no page is open")
            await modality.act(page, action_type, cast("Mapping[str, object]", inputs))
        except Exception as exc:  # noqa: BLE001  # the failure becomes the reply
            error = str(exc) or type(exc).__name__
        recovery_log.debug(
            "Recovery action %s: %s",
            action_type,
            "success" if error is None else f"failed ({error})",
            extra=self._log_fields,
        )
        return _reply(action_type, error)


def _reply(action_type: str, error: str | None) -> dict[str, object]:
    return {"success": error is None, "action_type": action_type, "error": error}


def _viewport_text(viewport: ViewportSize | None) -> str:
    return (
        "no viewport"
        if viewport is None
        else f"{viewport['width']}x{viewport['height']}"
    )
