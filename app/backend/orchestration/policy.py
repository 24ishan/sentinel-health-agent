"""Exact command grammar and fail-closed conversion of model output."""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .contracts import Invocation, Scope, Status, Tool


class Intent(StrEnum):
    PROFILE = "profile"
    HISTORY = "history"
    ALERTS = "recent alerts"
    SUMMARY = "summary"


ROUTES = {
    Intent.PROFILE: frozenset({Tool.PROFILE}),
    Intent.HISTORY: frozenset({Tool.HISTORY}),
    Intent.ALERTS: frozenset({Tool.ALERTS}),
    Intent.SUMMARY: frozenset(Tool),
}


def route(message: str) -> Intent | Status:
    command = " ".join(message.casefold().split())
    if command in {"", "help", "patient", "more"}:
        return Status.CLARIFICATION_REQUIRED
    try:
        return Intent(command)
    except ValueError:
        return Status.UNSUPPORTED


class StopTurn(Exception):
    def __init__(self, status: Status):
        self.status = status


class Arguments(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class Alerts(Arguments):
    limit: int = Field(5, ge=1, le=20)


class Call(Arguments):
    id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    name: str = Field(min_length=1, max_length=64)
    args: dict[str, object]


def authorize(
    raw: object, scope: Scope, allowed: frozenset[Tool], seen: set[str]
) -> tuple[str, Invocation]:
    try:
        call = Call.model_validate(raw)
    except ValidationError:
        raise StopTurn(Status.INVALID_MODEL_OUTPUT) from None
    if call.id in seen:
        raise StopTurn(Status.INVALID_MODEL_OUTPUT)
    seen.add(call.id)
    if call.name not in allowed or call.name not in scope.permissions:
        raise StopTurn(Status.DENIED)
    tool = Tool(call.name)
    schema = Alerts if tool == Tool.ALERTS else Arguments
    if call.args.keys() - schema.model_fields.keys():
        raise StopTurn(Status.DENIED)
    try:
        args = schema.model_validate(call.args)
    except ValidationError:
        raise StopTurn(Status.INVALID_MODEL_OUTPUT) from None
    return call.id, Invocation(tool, scope, getattr(args, "limit", None))
