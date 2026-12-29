"""The typed steps of a Recovery script that FakeReparo plays, in order, blindly."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType


class DeferredPoint:
    """A Point found just before its action is sent, by `FakeReparo.locate`.

    The base for a Bridge's own targets, which name something on the screen. It stands in for the
    Point Reparo reads off an image.
    """


@dataclass(frozen=True)
class Observe:
    """Ask for one Observation, as Reparo does before deciding an action."""


@dataclass(frozen=True, init=False)
class Act:
    """An `observe`, then one of the Robot's Recovery actions.

    `inputs` are the action's own, named as the Robot's definition names them. A Point is a literal
    `{"x": 640, "y": 360}` or a `DeferredPoint`, wherever it stands in the inputs.

    An action the Robot doesn't define, or inputs its definition doesn't allow, break the script,
    since Reparo never sends either. `SendRaw` sends any action unchecked.
    """

    action_type: str
    inputs: Mapping[str, object]

    def __init__(self, action_type: str, /, **inputs: object) -> None:
        object.__setattr__(self, "action_type", action_type)
        object.__setattr__(self, "inputs", MappingProxyType(dict(inputs)))


@dataclass(frozen=True)
class Continue:
    """End the Recovery: `done` naming the Task and loop pass the robot continues at.

    `variables=None` echoes the payload's Variables back unchanged.
    """

    task_id: str | None
    loop_iteration: list[int]
    variables: dict[str, object] | None = None
    process_finished: bool = False


@dataclass(frozen=True)
class Fail:
    """End the Recovery as failed: `done` with `success: false`, as Reparo sends when it tried and could not recover.

    `reason` is only logged; the wire has no field for it.
    """

    reason: str


@dataclass(frozen=True)
class SendError:
    """End the Recovery: an `error` frame with `code`, then close with `code` as the reason.

    As Reparo does, the close is 1003 for the two codes that reject a payload, else 1011.
    """

    code: str
    content: str = field(default="error sent by FakeReparo's script")


@dataclass(frozen=True)
class SendRaw:
    """Send any frame as-is: `str` as text, `bytes` as binary, anything else as JSON text."""

    frame: object


@dataclass(frozen=True)
class Silence:
    """Send no message for `seconds`. The Pings go on, so the Robot sees a Reparo that is busy."""

    seconds: float


@dataclass(frozen=True)
class Freeze:
    """Go dead for `seconds`: no message, no Ping, and no Pong to the Robot's own Pings.

    The Robot's frames are held and read at the end. The connection stays open, so a Robot learns
    of it only by missing the Pongs. If the Robot drops the connection, the Recovery ends there.
    """

    seconds: float


@dataclass(frozen=True)
class Close:
    """End the Recovery: close the socket without a `done`."""


type Step = (
    Observe | Act | Continue | Fail | SendError | SendRaw | Silence | Freeze | Close
)

TERMINAL_STEPS = (Continue, Fail, SendError, Close)
