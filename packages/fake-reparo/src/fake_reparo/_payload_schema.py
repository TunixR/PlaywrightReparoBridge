"""A copy of Reparo's `RecoveryPayload` (backend `templates/recovery_payload.py`), kept in step by hand."""

from __future__ import annotations

from datetime import datetime
from typing import ClassVar, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


def _required_id(value: object) -> str:
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        if not value.strip():
            raise ValueError("id fields must be non-empty")
        return value
    raise ValueError("id fields must be str or int")


def _optional_id(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return value if value.strip() else None
    raise ValueError("optional id fields must be str, int, or null")


class _Strict(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(
        extra="forbid", protected_namespaces=()
    )


class _EventFields(_Strict):
    """The fields a UI log entry and the errored act share: which Event, of which Task, and what it did."""

    case_id: str
    activity_id: str | None
    activity_name: str | None
    event_id: str
    event_name: str | None
    task_id: str | None = None
    action_type: str
    application: str | None
    input: str | None

    @field_validator("case_id", "event_id", mode="before")
    @classmethod
    def _normalize_required_id(cls, value: object) -> str:
        return _required_id(value)

    @field_validator("activity_id", "task_id", mode="before")
    @classmethod
    def _normalize_optional_id(cls, value: object) -> str | None:
        return _optional_id(value)


class RecoveryUiLogEntry(_EventFields):
    ui_element_target: str | None
    ui_group: str | None = None
    timestamp: str
    previous_state: str | None
    current_state: str | None

    @field_validator("timestamp")
    @classmethod
    def _timestamp_iso8601(cls, value: str) -> str:
        try:
            _ = datetime.fromisoformat(value)
        except ValueError as exc:
            raise ValueError(
                "timestamp must be a valid ISO-8601 datetime string"
            ) from exc
        return value


class RecoveryErroredAct(_EventFields):
    error_code: str
    error_description: str


class RecoveryCapabilities(_Strict):
    """The robot's Modalities, most preferred first, and whether it offers Text targeting (`ocr`).

    `details` has settings per Modality (e.g. `{"dom": {"selector_syntax": "css"}}`).
    """

    modalities: list[Literal["vision", "dom", "a11y"]] = Field(
        default_factory=lambda: ["vision"], min_length=1
    )
    ocr: bool = False
    details: dict[str, dict[str, object]] = Field(default_factory=dict)

    @field_validator("modalities")
    @classmethod
    def _no_duplicates(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("modalities must not repeat")
        return value


type ContractVersion = Literal[3]

CONTRACT_VERSION: Final[ContractVersion] = 3
"""The one Contract version Reparo speaks, checked before the rest of the payload."""


class RecoveryPayload(_Strict):
    contract_version: ContractVersion
    process_name: str
    platform: str
    os: str
    variables: dict[str, object] = Field(default_factory=dict)
    ui_log: list[RecoveryUiLogEntry]
    errored_act: RecoveryErroredAct
    model: str
    recovery_task: str | None = None
    capabilities: RecoveryCapabilities = Field(default_factory=RecoveryCapabilities)

    @field_validator("model")
    @classmethod
    def _model_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("model must be a non-empty string")
        return value
