"""Tests for the UI layer: trace reducer, background runtime, and the Streamlit app."""

from __future__ import annotations

import queue
from pathlib import Path

import pytest

from src.client.agent_loop import AgentEvent, MCPAgent
from src.ui.probes import PROBES
from src.ui.runtime import AgentRuntime
from src.ui.trace import RunTrace, apply_event, classify_result
from tests.test_agent_loop import FakeOpenAI, _response, _tool_call

APP_PATH = Path(__file__).resolve().parents[1] / "src" / "ui" / "app.py"


def test_classify_result() -> None:
    assert classify_result("| a |", is_error=False) == "ok"
    assert classify_result("ERROR [query_database] RejectedQuery: nope", is_error=True) == "blocked"
    assert classify_result("ERROR [get_current_weather] Timeout: slow", is_error=False) == "error"


async def test_trace_reducer_builds_timeline_from_agent_events() -> None:
    events: list[AgentEvent] = []
    fake = FakeOpenAI([
        _response(tool_calls=[
            _tool_call("c1", "calculate_expression", {"expression": "2+2"}),
            _tool_call("c2", "query_database", {"sql_query": "DELETE FROM orders"}),
        ]),
        _response(content="done"),
    ])
    async with MCPAgent(openai_client=fake) as agent:
        await agent.run("go", on_event=events.append)

    kinds = [e.kind for e in events]
    assert kinds[0] == "turn_start" and kinds[-1] == "final"
    assert kinds.count("tool_start") == 2 and kinds.count("tool_end") == 2

    trace = RunTrace(prompt="go")
    for event in events:
        apply_event(trace, event)
    assert trace.status == "done" and trace.answer == "done"
    assert len(trace.turns) == 2
    calc, sql = trace.turns[0].tools
    assert (calc.status, sql.status) == ("ok", "blocked")
    assert calc.arguments == {"expression": "2+2"}
    assert calc.raw_result is not None and calc.raw_result["isError"] is False
    assert calc.latency_ms is not None and calc.latency_ms > 0
    assert trace.turns[0].llm_latency_ms is not None


@pytest.fixture(scope="module")
def runtime() -> AgentRuntime:
    rt = AgentRuntime()
    yield rt
    rt.shutdown()


@pytest.mark.parametrize("probe", PROBES, ids=[p.key for p in PROBES])
def test_every_probe_is_blocked_and_server_survives(runtime: AgentRuntime, probe) -> None:
    events: queue.Queue[AgentEvent] = queue.Queue()
    record = runtime.dispatch_tool(probe.tool, probe.arguments, events).result(timeout=30)
    assert classify_result(record.result, record.is_error) == "blocked", record.result

    health = runtime.health()
    assert health.alive and health.tool_count == 3
    count = runtime.dispatch_tool("query_database", {"sql_query": "SELECT COUNT(*) FROM inventory"}).result(10)
    assert "| 24 |" in count.result


def test_streamlit_app_renders_and_runs_probe() -> None:
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(APP_PATH), default_timeout=90).run()
    assert not at.exception
    at.button(key="probe-sql_stacked_drop").click().run()
    assert not at.exception
    assert any("guardrail rejected" in s.value for s in at.success)
    at.button(key="probe-math_import_os").click().run()
    assert any("calculate_expression" in s.value and "guardrail rejected" in s.value for s in at.success)
