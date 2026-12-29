"""FakeReparo for Playwright: the `fake-reparo` package, plus what needs a page.

Needs the `[fake]` extra: `uv add "reparo-playwright-bridge[fake]"`.
"""

try:
    from fake_reparo import (
        Act,
        Close,
        Continue,
        Fail,
        FakeReparoError,
        Freeze,
        Observation,
        Observe,
        Report,
        SendError,
        SendRaw,
        Silence,
        Step,
    )
except ImportError as exc:  # pragma: no cover - exercised in a subprocess
    raise ImportError(
        "reparo_playwright_bridge.testing needs the [fake] extra: "
        + 'uv add "reparo-playwright-bridge[fake]"'
    ) from exc

from reparo_playwright_bridge.testing._page import FakeReparo, Locate

__all__ = [
    "Act",
    "Close",
    "Continue",
    "Fail",
    "FakeReparo",
    "FakeReparoError",
    "Freeze",
    "Locate",
    "Observation",
    "Observe",
    "Report",
    "SendError",
    "SendRaw",
    "Silence",
    "Step",
]
