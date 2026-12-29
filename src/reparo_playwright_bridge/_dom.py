"""DomModality: the planned DOM Modality, not available yet."""

from __future__ import annotations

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
