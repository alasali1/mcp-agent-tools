"""End-to-end tests: real MCP server over stdio, scripted fake LLM (no API key needed)."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

from src.client.agent_loop import MCPAgent


def _tool_call(call_id: str, name: str, args: dict[str, Any] | str) -> SimpleNamespace:
    raw = args if isinstance(args, str) else json.dumps(args)
    return SimpleNamespace(id=call_id, type="function", function=SimpleNamespace(name=name, arguments=raw))


def _response(content: str | None = None, tool_calls: list[SimpleNamespace] | None = None) -> SimpleNamespace:
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content, tool_calls=tool_calls))])


class FakeOpenAI:
    """Minimal stand-in for AsyncOpenAI that replays scripted responses."""

    def __init__(self, responses: list[SimpleNamespace]) -> None:
        self._responses = list(responses)
        self.requests: list[dict[str, Any]] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    async def _create(self, **kwargs: Any) -> SimpleNamespace:
        self.requests.append(json.loads(json.dumps(kwargs, default=str)))
        return self._responses.pop(0)


async def test_discovers_tools_as_openai_schemas() -> None:
    async with MCPAgent(openai_client=FakeOpenAI([])) as agent:
        names = {t["function"]["name"] for t in agent.openai_tools}
        assert names == {"query_database", "get_current_weather", "calculate_expression"}
        sql = next(t for t in agent.openai_tools if t["function"]["name"] == "query_database")
        assert sql["type"] == "function"
        assert sql["function"]["parameters"]["required"] == ["sql_query"]
        assert "orders(" in sql["function"]["description"]  # schema embedded in description


async def test_multi_turn_loop_with_tool_results() -> None:
    fake = FakeOpenAI([
        _response(tool_calls=[
            _tool_call("c1", "query_database", {"sql_query": "SELECT total_amount FROM orders WHERE order_id=4492"}),
            _tool_call("c2", "query_database", {"sql_query": "DROP TABLE orders"}),
        ]),
        _response(tool_calls=[_tool_call("c3", "calculate_expression", {"expression": "3580 * 1.1"})]),
        _response(content="Order 4492 totals $3,580.00; with 10% it is $3,938.00."),
    ])
    async with MCPAgent(openai_client=fake) as agent:
        result = await agent.run("What is order 4492's total plus 10%?")

    assert result.turns == 3 and not result.hit_max_turns
    assert [c.name for c in result.tool_calls] == ["query_database", "query_database", "calculate_expression"]
    assert "3580" in result.tool_calls[0].result
    assert result.tool_calls[1].result.startswith("ERROR [query_database] RejectedQuery")
    assert result.tool_calls[2].result == "3580 * 1.1 = 3938"

    final_msgs = fake.requests[-1]["messages"]
    tool_msgs = [m for m in final_msgs if m["role"] == "tool"]
    assert [m["tool_call_id"] for m in tool_msgs] == ["c1", "c2", "c3"]


async def test_bad_arguments_and_unknown_tool_are_reported_to_model() -> None:
    fake = FakeOpenAI([
        _response(tool_calls=[_tool_call("a", "calculate_expression", "{not json"), _tool_call("b", "rm_rf", {})]),
        _response(content="Sorry."),
    ])
    async with MCPAgent(openai_client=fake) as agent:
        result = await agent.run("hi")
    assert "InvalidArguments" in result.tool_calls[0].result
    assert "UnknownTool" in result.tool_calls[1].result


async def test_stops_at_max_turns() -> None:
    looping = [_response(tool_calls=[_tool_call(f"c{i}", "calculate_expression", {"expression": "1+1"})])
               for i in range(5)]
    fake = FakeOpenAI([*looping, _response(content="Best effort answer.")])
    async with MCPAgent(openai_client=fake, max_turns=5) as agent:
        result = await agent.run("loop forever")
    assert result.hit_max_turns and result.turns == 5
    assert result.answer == "Best effort answer."
    assert "tools" not in fake.requests[-1]  # final call has tools disabled
