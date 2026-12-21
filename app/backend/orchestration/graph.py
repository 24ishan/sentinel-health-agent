"""One graph invocation per turn. Graph channels contain control flow only."""

import asyncio
from dataclasses import dataclass, field
from typing import TypedDict

from langgraph.errors import GraphRecursionError
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

from .contracts import (
    Executor,
    HistoryReader,
    Invocation,
    Limits,
    Model,
    Observation,
    Outcome,
    OutputMode,
    Prompt,
    Record,
    Scope,
    Status,
    Tool,
    Turn,
    valid_handle,
)
from .policy import (
    ROUTES,
    StopTurn,
    authorize,
    extract_answer,
    route,
    valid_result_text,
    valid_text,
)

MAX_MESSAGE = 1024
MAX_CONTEXT = 16384
MAX_RESULT = 4096
MAX_CALLS = 32


class Control(TypedDict):
    next_node: str


@dataclass
class _TurnState:
    scope: Scope
    limits: Limits
    deadline: float
    prompt: Prompt
    owner: asyncio.Task
    output_mode: OutputMode
    models: int = 0
    steps: int = 0
    requests: int = 0
    ledger: list[Record] = field(default_factory=list)
    seen: set[str] = field(default_factory=set)
    pending: list[tuple[str, Invocation]] = field(default_factory=list)
    answer: str | None = None

    def check(self, deadline: float | None = None):
        if self.owner.cancelling() or asyncio.current_task().cancelling():
            raise asyncio.CancelledError
        if asyncio.get_running_loop().time() >= (deadline or self.deadline):
            raise StopTurn(Status.BUDGET_EXHAUSTED)

    def step(self):
        self.check()
        if self.steps >= self.limits.steps:
            raise StopTurn(Status.BUDGET_EXHAUSTED)
        self.steps += 1

    def context_size(self):
        return (
            len(self.prompt.message)
            + sum(map(len, self.prompt.history))
            + sum(
                len(o.result) + len(o.call_id) + len(o.tool)
                for o in self.prompt.observations
            )
        )

    async def invoke(self, seconds, adapter, argument, index: int | None = None):
        deadline = min(self.deadline, asyncio.get_running_loop().time() + seconds)
        async with asyncio.timeout_at(deadline):
            self.check(deadline)
            if index is None:
                self.models += 1
            else:
                self.ledger[index] = Record(argument.tool, "attempted")
            try:
                result = await adapter(argument)
            except TimeoutError:
                raise StopTurn(Status.DEPENDENCY_FAILURE) from None
            finally:
                self.check(deadline)
        return result

    def parse(self, raw: object):
        if type(raw) is not dict or type(raw.get("calls")) is not list:
            raise StopTurn(Status.INVALID_MODEL_OUTPUT)
        calls = raw["calls"]
        self.requests += len(calls)
        if len(calls) > MAX_CALLS:
            raise StopTurn(Status.BUDGET_EXHAUSTED)
        start = len(self.ledger)
        self.ledger.extend(Record(None, "rejected") for _ in calls)
        text = raw.get("text")
        if (
            raw.keys() != {"text", "calls"}
            or type(text) is not str
            or len(text) > MAX_RESULT
            or (calls and text)
        ):
            raise StopTurn(Status.INVALID_MODEL_OUTPUT)
        if not calls:
            if not valid_result_text(text) or not self.prompt.observations:
                raise StopTurn(Status.INVALID_MODEL_OUTPUT)
            if self.output_mode is OutputMode.EXTRACTIVE:
                text = extract_answer(text, self.prompt.observations)
            self.answer = text
            return
        if (
            start + len(calls) > self.limits.tools
            or self.models >= self.limits.models
            or self.steps + 2 > self.limits.steps
        ):
            raise StopTurn(Status.BUDGET_EXHAUSTED)
        self.pending = [
            authorize(c, self.scope, self.prompt.allowed, self.seen) for c in calls
        ]
        for i, (_, call) in enumerate(self.pending, start):
            self.ledger[i] = Record(call.tool, "rejected")


class Orchestrator:
    def __init__(
        self,
        model: Model,
        execute: Executor,
        *,
        enabled: frozenset[Tool],
        history: HistoryReader | None = None,
        limits: Limits = Limits(),
        output_mode: OutputMode = OutputMode.FREE_TEXT,
    ):
        if type(output_mode) is not OutputMode:
            raise TypeError("output_mode must be an OutputMode")
        self._output_mode = output_mode
        self.model = model
        self.execute = execute
        self.history = history
        self.enabled = frozenset(Tool(t) for t in enabled)
        self.limits = limits
        graph = StateGraph(Control, context_schema=_TurnState)
        graph.add_node("model", self._model)
        graph.add_node("tools", self._tools)
        graph.add_edge(START, "model")

        async def next_node(state: Control):
            return state["next_node"]

        graph.add_conditional_edges("model", next_node, ["tools", END])
        graph.add_edge("tools", "model")
        self.graph = graph.compile()

    async def _model(self, state: Control, runtime: Runtime[_TurnState]):
        turn = runtime.context
        turn.step()
        if turn.models >= turn.limits.models or turn.context_size() > MAX_CONTEXT:
            raise StopTurn(Status.BUDGET_EXHAUSTED)
        if turn.models == 0 and not all(
            valid_text(item) for item in turn.prompt.history
        ):
            raise StopTurn(Status.DEPENDENCY_FAILURE)
        raw = await turn.invoke(turn.limits.model_seconds, self.model, turn.prompt)
        turn.parse(raw)
        return {"next_node": END if turn.answer else "tools"}

    async def _tools(self, state: Control, runtime: Runtime[_TurnState]):
        turn = runtime.context
        turn.step()
        start = len(turn.ledger) - len(turn.pending)
        for i, (call_id, call) in enumerate(turn.pending, start):
            turn.check()
            if i >= turn.limits.tools:
                raise StopTurn(Status.BUDGET_EXHAUSTED)
            try:
                result = await turn.invoke(
                    turn.limits.tool_seconds, self.execute, call, i
                )
                if type(result) is not str:
                    raise StopTurn(Status.DEPENDENCY_FAILURE)
                if len(result) > MAX_RESULT:
                    raise StopTurn(Status.BUDGET_EXHAUSTED)
                if not valid_result_text(result):
                    raise StopTurn(Status.DEPENDENCY_FAILURE)
                observation = Observation(call_id, call.tool, result)
                p = turn.prompt
                turn.prompt = Prompt(
                    p.message, p.history, p.allowed, (*p.observations, observation)
                )
                if turn.context_size() > MAX_CONTEXT:
                    raise StopTurn(Status.BUDGET_EXHAUSTED)
            except BaseException:
                if turn.ledger[i].status == "attempted":
                    turn.ledger[i] = Record(call.tool, "failed")
                raise
            turn.ledger[i] = Record(call.tool, "completed")
        return {"next_node": "model"}

    async def run(self, request: Turn, scope: Scope) -> Outcome:
        deadline = asyncio.get_running_loop().time() + self.limits.overall_seconds
        return await self._run(request, scope, self.history, deadline)

    async def _run(
        self, request: Turn, scope: Scope, reader: HistoryReader | None, deadline: float
    ) -> Outcome:
        """Allow a session coordinator to supply a turn-local reader and deadline."""
        turn = _TurnState(
            scope,
            self.limits,
            deadline,
            Prompt("", (), frozenset(), ()),
            asyncio.current_task(),
            self._output_mode,
        )
        try:
            async with asyncio.timeout_at(deadline):
                turn.check()
                if type(request.message) is not str:
                    raise StopTurn(Status.UNSUPPORTED)
                if len(request.message) > MAX_MESSAGE:
                    raise StopTurn(Status.BUDGET_EXHAUSTED)
                if not valid_text(request.message):
                    raise StopTurn(Status.UNSUPPORTED)
                intent = route(request.message)
                if isinstance(intent, Status):
                    raise StopTurn(intent)
                allowed = ROUTES[intent] & scope.permissions & self.enabled
                if not allowed:
                    raise StopTurn(Status.DENIED)
                history = ()
                if request.conversation is not None:
                    if reader is None or not valid_handle(request.conversation):
                        raise StopTurn(Status.DENIED)
                    turn.check()
                    try:
                        history = await reader(scope, request.conversation)
                    except TimeoutError:
                        raise StopTurn(Status.DEPENDENCY_FAILURE) from None
                    turn.check()
                    if history is None:
                        raise StopTurn(Status.DENIED)
                    if (
                        type(history) is not tuple
                        or len(history) > 32
                        or not all(type(item) is str for item in history)
                    ):
                        raise StopTurn(Status.DEPENDENCY_FAILURE)
                turn.prompt = Prompt(request.message, history, allowed, ())
                await self.graph.ainvoke(
                    {"next_node": "model"},
                    config={"recursion_limit": self.limits.steps + 2},
                    context=turn,
                )
                turn.check()
                status = Status.SUCCESS if turn.answer else Status.INVALID_MODEL_OUTPUT
        except StopTurn as stop:
            status = stop.status
        except (TimeoutError, GraphRecursionError):
            status = Status.BUDGET_EXHAUSTED
        except Exception:
            status = Status.DEPENDENCY_FAILURE
        if asyncio.current_task().cancelling():
            raise asyncio.CancelledError
        if asyncio.get_running_loop().time() >= deadline:
            status = Status.BUDGET_EXHAUSTED
        return Outcome(
            status,
            turn.models,
            turn.steps,
            turn.requests,
            tuple(turn.ledger),
            turn.answer if status == Status.SUCCESS else None,
        )
