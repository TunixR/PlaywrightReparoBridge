"""The Modality protocol: how Reparo sees the browser, and the Recovery actions it can ask for."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal, Protocol

from playwright.async_api import Page


@dataclass(frozen=True)
class RecoveryActionDefinition:
    """One Recovery action a Modality can perform, as Reparo's agent is told of it.

    `input_schema` is a JSON Schema object that closes `additionalProperties`. A Point is a property
    `{"type": "object", "format": "point"}`; it arrives as `{"x", "y"}`, whole pixels of the last
    Observation's image.
    """

    name: str
    """Unique across the run's Modalities: Reparo's requests are matched to it."""
    description: str
    input_schema: Mapping[str, object]


@dataclass(frozen=True)
class Image:
    """An Observation's image."""

    media_type: Literal["image/jpeg", "image/png"]
    data: bytes = field(repr=False)


@dataclass(frozen=True)
class Observation:
    """What Reparo is shown of the UI: text, an image, or both."""

    text: str | None = None
    image: Image | None = None

    def __post_init__(self) -> None:
        if self.text is None and self.image is None:
            raise ValueError("an Observation needs text or an image")


class Modality(Protocol):
    """A way the bridge lets Reparo see the browser and act on it during a Recovery.

    With several, Reparo is shown only the first one's image, and every Point is a pixel of it.
    """

    @property
    def name(self) -> str: ...

    @property
    def recovery_actions(self) -> Sequence[RecoveryActionDefinition]: ...

    async def observe(self, page: Page) -> Observation:
        """What `page` shows, once it has settled."""
        ...

    async def act(self, page: Page, name: str, inputs: Mapping[str, object]) -> None:
        """Perform the Recovery action `name`; an exception's message tells Reparo why it failed."""
        ...
