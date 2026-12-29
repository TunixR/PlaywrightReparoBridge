"""The UI log and the Recovery payload Reparo receives."""

from __future__ import annotations

import platform
from collections.abc import Sequence
from dataclasses import asdict, dataclass

from reparo_playwright_bridge._context import Variables
from reparo_playwright_bridge._definition import ProcessDefinition, TaskNode
from reparo_playwright_bridge._logged_calls import Attempt, LoggedCall
from reparo_playwright_bridge._modality import RecoveryActionDefinition
from reparo_playwright_bridge._model_export import render
from reparo_playwright_bridge._settings import ReparoSettings

type JsonObject = dict[str, object]

CONTRACT_VERSION = 4
"""The Contract version of the robot contract this Bridge speaks; Reparo refuses any other."""
PLATFORM = "playwright"
MASK = "***"
"""What a Secret Task's Events typed and read, wherever Reparo could see them."""


def pass_suffix(passes: tuple[int, ...]) -> str:
    """` #<pass>` per enclosing loop, outermost first (` #1#2`), or nothing outside loops."""
    return " " + "".join(f"#{i}" for i in passes) if passes else ""


def event_name(task: TaskNode, passes: tuple[int, ...]) -> str:
    """An Event's name: its Task's grounded name plus its pass suffix, `Click Approve #1#2`."""
    return task.name + pass_suffix(passes)


@dataclass(frozen=True)
class Event:
    """One entry of the UI log: an Event that ended, and the one logged call it is recorded as.

    `task` is the Task it performed, in the loop passes `passes`.
    """

    event_id: int
    task: TaskNode
    passes: tuple[int, ...]
    application: str | None
    call: LoggedCall

    def describe(self) -> str:
        """This Event for the DEBUG log: typed text as its length only, secrets masked."""
        call = self.call
        parts = [call.action_type]
        if call.target is not None:
            parts.append(f"on {call.target!r}")
        if call.group is not None:
            parts.append(f"in {call.group!r}")
        if call.input is not None:
            if self.task.secret:
                parts.append(f"input {MASK}")
            elif call.action_type == "type":
                parts.append(f"typed {len(call.input)} characters")
            else:
                parts.append(f"input {call.input!r}")
        return f"{event_name(self.task, self.passes)} ({' '.join(parts)})"


@dataclass(frozen=True)
class ErroredActivity:
    """The failing Event, with the call it attempted; `task` is the Task it performed."""

    event_id: int
    task: TaskNode
    passes: tuple[int, ...]
    application: str | None
    attempted: Attempt
    error_code: str
    error_description: str


@dataclass(frozen=True)
class Payload:
    """The payload's JSON body, plus the counts its log line shows instead of its content."""

    body: JsonObject
    event_count: int
    variable_count: int
    model_size: int
    """The size of `model` in bytes."""


def _masked(task: TaskNode, value: str | None) -> str | None:
    """`value`, or the mask for a Secret Task's Event; a missing value stays missing."""
    return MASK if task.secret and value is not None else value


def _common(
    case_id: str | int,
    event_id: int,
    task: TaskNode,
    passes: tuple[int, ...],
) -> JsonObject:
    return {
        "case_id": str(case_id),
        "activity_id": task.activity.id,
        "activity_name": task.activity.name,
        "event_id": str(event_id),
        "event_name": event_name(task, passes),
        "task_id": task.id,
    }


def build_payload(
    definition: ProcessDefinition,
    settings: ReparoSettings,
    case_id: str | int,
    ui_log: list[Event],
    errored: ErroredActivity,
    variables: Variables,
    recovery_actions: Sequence[RecoveryActionDefinition],
) -> Payload:
    """The Recovery payload, in contract version 4 of Reparo's robot contract."""
    entries: list[JsonObject] = [
        {
            **_common(case_id, event.event_id, event.task, event.passes),
            "action_type": event.call.action_type,
            "application": event.application,
            "input": _masked(event.task, event.call.input),
            "ui_element_target": event.call.target,
            "ui_group": event.call.group,
            "timestamp": event.call.timestamp,
            "previous_state": _masked(event.task, event.call.previous_state),
            "current_state": _masked(event.task, event.call.current_state),
        }
        for event in ui_log
    ]
    errored_act: JsonObject = {
        **_common(case_id, errored.event_id, errored.task, errored.passes),
        "action_type": errored.attempted.action_type,
        "application": errored.application,
        "input": _masked(errored.task, errored.attempted.input),
        "error_code": errored.error_code,
        "error_description": errored.error_description,
    }
    model = render(definition, settings.model_format)
    body: JsonObject = {
        "contract_version": CONTRACT_VERSION,
        "process_name": definition.name,
        "platform": PLATFORM,
        "os": platform.system() or "unknown",
        "variables": variables,
        "ui_log": entries,
        "errored_act": errored_act,
        "model": model,
        "recovery_actions": [asdict(d) for d in recovery_actions],
        "recovery_task": errored.task.activity.recovery_task,
    }
    return Payload(body, len(entries), len(variables), len(model.encode()))
