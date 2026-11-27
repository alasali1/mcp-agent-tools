"""Turn the agent's event stream into a renderable run trace.

This module is UI-framework agnostic: :func:`apply_event` is a pure reducer
that folds :class:`~src.client.agent_loop.AgentEvent` objects into a
:class:`RunTrace`, which the Streamlit app renders as a timeline.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Literal

from src.client.agent_loop import AgentEvent, ToolCallRecord

ToolStatus = Literal["pending", "running", "ok", "error", "blocked"]
RunStatus = Literal["running", "done", "error"]

# Error signatures produced by the server-side security layers.
GUARDRAIL_SIGNATURES: tuple[str, ...] = (
    "RejectedQuery",                     # SQL validator
    "blocked by the SQLite authorizer",  # SQLite authorizer callback
    "attempt to write a readonly database",
    "Unsupported syntax",                # calculator AST whitelist
    "is not allowed",                    # calculator function whitelist
    "Unknown name",                      # calculator name whitelist
    "Unsupported literal",
    "too large",                         # calculator resource caps
    "Exponent too large",
    "too deeply nested",
    "ndigits must be between",
    "Query too long",                    # SQL resource caps
    "byte limit",
    "time limit",
    "SkippedToolCall",                   # client-side loop guards
    "RepeatedFailedCall",
)


def classify_result(text: str, is_error: bool) -> ToolStatus:
    """Classify a tool result as ok / error / blocked-by-guardrail."""
    if not is_error and not text.startswith("ERROR"):
        return "ok"
    return "blocked" if any(sig in text for sig in GUARDRAIL_SIGNATURES) else "error"


@dataclass
class ToolTrace:
    """Everything known about one tool call, from LLM selection to MCP result."""

    call_id: str
    name: str
    turn: int
    raw_arguments: str = ""
    arguments: dict[str, Any] | str | None = None
    status: ToolStatus = "pending"
    raw_result: dict[str, Any] | None = None
    result_text: str = ""
    latency_ms: float | None = None
    started_at: float | None = None


@dataclass
class TurnTrace:
    """One LLM iteration and the tool calls it requested."""

    turn: int
    max_turns: int
    llm_latency_ms: float | None = None
    llm_content: str | None = None
    tools: list[ToolTrace] = field(default_factory=list)

    def find(self, call_id: str) -> ToolTrace | None:
        return next((t for t in self.tools if t.call_id == call_id), None)


@dataclass
class RunTrace:
    """Full trace of a single prompt (or direct probe) execution."""

    prompt: str
    mode: str = "agent"
    started_at: float = field(default_factory=time.time)
    turns: list[TurnTrace] = field(default_factory=list)
    status: RunStatus = "running"
    answer: str | None = None
    error: str | None = None
    total_latency_ms: float | None = None
    hit_max_turns: bool = False

    def turn(self, number: int, max_turns: int = 0) -> TurnTrace:
        for t in self.turns:
            if t.turn == number:
                return t
        new = TurnTrace(turn=number, max_turns=max_turns)
        self.turns.append(new)
        return new

    @property
    def tool_calls(self) -> list[ToolTrace]:
        return [tc for t in self.turns for tc in t.tools]


def _parse_args(raw: str) -> dict[str, Any] | str:
    try:
        parsed = json.loads(raw or "{}")
        return parsed if isinstance(parsed, dict) else raw
    except json.JSONDecodeError:
        return raw


def _apply_record(trace: RunTrace, turn: int, record: ToolCallRecord) -> None:
    turn_trace = trace.turn(turn)
    tool = turn_trace.find(record.call_id)
    if tool is None:
        tool = ToolTrace(call_id=record.call_id, name=record.name, turn=turn,
                         raw_arguments=record.arguments if isinstance(record.arguments, str)
                         else json.dumps(record.arguments))
        turn_trace.tools.append(tool)
    tool.arguments = record.arguments
    tool.raw_result = record.raw_result
    tool.result_text = record.result
    tool.latency_ms = record.latency_ms or None  # None = rejected client-side, never dispatched
    tool.status = classify_result(record.result, record.is_error)


def apply_event(trace: RunTrace, event: AgentEvent) -> RunTrace:
    """Fold one agent event into ``trace`` (mutates and returns it)."""
    data = event.data
    if event.kind == "turn_start":
        trace.turn(event.turn, data.get("max_turns", 0))
    elif event.kind == "llm_response":
        turn = trace.turn(event.turn)
        turn.llm_latency_ms = data.get("latency_ms")
        turn.llm_content = data.get("content")
        for call in data.get("tool_calls", []):
            if turn.find(call["id"]) is None:
                turn.tools.append(ToolTrace(call_id=call["id"], name=call["name"], turn=event.turn,
                                            raw_arguments=call["arguments"],
                                            arguments=_parse_args(call["arguments"])))
    elif event.kind == "tool_start":
        turn = trace.turn(event.turn)
        tool = turn.find(data["call_id"])
        if tool is None:  # direct dispatch: no preceding llm_response
            tool = ToolTrace(call_id=data["call_id"], name=data["name"], turn=event.turn,
                             raw_arguments=json.dumps(data["arguments"]), arguments=data["arguments"])
            turn.tools.append(tool)
        tool.status = "running"
        tool.started_at = event.timestamp
    elif event.kind == "tool_end":
        _apply_record(trace, event.turn, data["record"])
    elif event.kind == "final":
        trace.answer = data.get("answer")
        trace.hit_max_turns = bool(data.get("hit_max_turns"))
        trace.total_latency_ms = data.get("total_latency_ms")
        trace.status = "done"
    elif event.kind == "error":
        trace.error = data.get("message")
        trace.status = "error"
    return trace
