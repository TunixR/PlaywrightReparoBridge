"""The Observation a Robot answers `observe` with."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import ClassVar, Literal, Self

from pydantic import BaseModel, ConfigDict, ValidationError, model_validator

from fake_reparo._images import Size

type MediaType = Literal["image/jpeg", "image/png"]


@dataclass(frozen=True)
class Observation:
    """What the Robot answered one `observe` with: text, an image, or both."""

    text: str | None
    media_type: MediaType | None
    image: bytes | None = field(repr=False)
    size: Size | None
    """The image's width and height; its Points are in these pixels."""
    seconds: float
    """How long the Robot took to answer."""


class _Strict(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid", strict=True)


class _Image(_Strict):
    media_type: MediaType


class ObservationFrame(_Strict):
    """The JSON frame of an Observation. With an `image`, one binary frame follows."""

    text: str | None
    image: _Image | None

    @model_validator(mode="after")
    def _shows_something(self) -> Self:
        if self.text is None and self.image is None:
            raise ValueError("it has neither text nor an image")
        return self

    @classmethod
    def read(cls, reply: object) -> Self | str:
        """The frame in `reply`, or what is wrong with it."""
        if isinstance(reply, bytes):
            return "a binary frame came before its JSON frame"
        try:
            return cls.model_validate(reply)
        except ValidationError as exc:
            return "; ".join(
                f"{'.'.join(map(str, error['loc'])) or 'the JSON frame'}: {error['msg']}"
                for error in exc.errors()
            )
