"""Streamlit rendering helpers for the MCP inspector, timeline, and workbench."""

from __future__ import annotations

import concurrent.futures
import json
import queue
import time
from typing import Any, TypeVar

import streamlit as st
from mcp.types import Tool

from src.client.agent_loop import AgentEvent, mcp_tool_to_openai
from src.ui.trace import RunTrace, ToolTrace, apply_event

T = TypeVar("T")

STATUS_ICON = {"pending": "⏳", "running": "🔄", "ok": "✅", "error": "⚠️", "blocked": "🛡️"}
STATUS_LABEL = {
    "pending": "Pending",
    "running": "Dispatching…",
    "ok": "Success",
    "error": "Tool error (reported to LLM)",
    "blocked": "Blocked by guardrail",
}


def fmt_ms(ms: float | None) -> str:
    if ms is None:
        return "—"
    return f"{ms:,.0f} ms" if ms >= 10 else f"{ms:.1f} ms"


# --------------------------------------------------------------------------- #
# Live streaming
# --------------------------------------------------------------------------- #
def stream_into(
    future: concurrent.futures.Future[T],
    events: queue.Queue[AgentEvent],
    trace: RunTrace,
    placeholder: Any,
    poll_s: float = 0.08,
) -> T | None:
    """Drain ``events`` into ``trace`` and re-render it until ``future`` completes.

    Agent events are produced on the runtime thread; rendering must happen on
    the Streamlit script thread, so this polls the queue and repaints the
    placeholder whenever something changes.
    """
    while True:
        changed = False
        while True:
            try:
                apply_event(trace, events.get_nowait())
                changed = True
            except queue.Empty:
                break
        if changed:
            with placeholder.container():
                render_timeline(trace)
        if future.done() and events.empty():
            break
        time.sleep(poll_s)

    try:
        result = future.result()
    except Exception as exc:  # noqa: BLE001 - shown in the timeline instead
        trace.status, trace.error = "error", trace.error or f"{type(exc).__name__}: {exc}"
        result = None
    with placeholder.container():
        render_timeline(trace)
    return result


# --------------------------------------------------------------------------- #
# Tool catalog
# --------------------------------------------------------------------------- #
def render_tool_catalog(tools: list[Tool]) -> None:
    """Show every tool discovered via ``session.list_tools()`` with its schemas."""
    if not tools:
        st.info("No tools discovered.")
        return
    for tool in tools:
        ann = tool.annotations
        badges = []
        if ann is not None:
            if ann.read_only_hint:
                badges.append(":green-badge[read-only]")
            if ann.destructive_hint:
                badges.append(":red-badge[destructive]")
            if ann.open_world_hint:
                badges.append(":blue-badge[open-world / network]")
            if ann.idempotent_hint:
                badges.append(":gray-badge[idempotent]")
        params = ", ".join(
            f"{name}: {spec.get('type', 'any')}" for name, spec in (tool.input_schema.get("properties") or {}).items()
        )
        with st.expander(f"🔧 **{tool.name}**({params})", expanded=False):
            if badges:
                st.markdown(" ".join(badges))
            schema_tab, openai_tab, desc_tab, raw_tab = st.tabs(
                ["MCP inputSchema", "→ OpenAI tool def", "Description", "Raw MCP Tool"]
            )
            with schema_tab:
                st.json(tool.input_schema)
                if tool.output_schema:
                    st.caption("outputSchema")
                    st.json(tool.output_schema, expanded=False)
            with openai_tab:
                st.json(mcp_tool_to_openai(tool), expanded=2)
            with desc_tab:
                st.text(tool.description or "(no description)")
            with raw_tab:
                st.json(tool.model_dump(mode="json", by_alias=True, exclude_none=True), expanded=False)


# --------------------------------------------------------------------------- #
# Timeline
# --------------------------------------------------------------------------- #
def _render_tool_call(tool: ToolTrace, max_turns: int, mode: str, expanded: bool) -> None:
    icon = STATUS_ICON[tool.status]
    label = f"{icon} Iteration {tool.turn} · **{tool.name}** · {fmt_ms(tool.latency_ms)} · {STATUS_LABEL[tool.status]}"
    with st.expander(label, expanded=expanded):
        # Step 1 ----------------------------------------------------------- #
        source = "supplied verbatim by operator (LLM bypassed)" if mode == "direct" else "extracted by LLM"
        st.markdown(f"**① Tool selected → arguments {source}**")
        st.caption(f"tool = `{tool.name}` · tool_call_id = `{tool.call_id}`")
        if isinstance(tool.arguments, dict):
            st.json(tool.arguments)
        else:
            st.code(tool.raw_arguments or str(tool.arguments), language="json")

        # Step 2 ----------------------------------------------------------- #
        st.markdown("**② Client MCP dispatch → raw tool return payload**")
        args_json = json.dumps(tool.arguments, ensure_ascii=False) if isinstance(tool.arguments, dict) else "…"
        st.code(f'await session.call_tool("{tool.name}", {args_json})', language="python", wrap_lines=True)
        if tool.status in ("pending", "running"):
            st.info("Awaiting response from MCP server over stdio…", icon="🔄")
        elif tool.raw_result is not None:
            st.caption("CallToolResult (JSON-RPC wire format)")
            st.json(tool.raw_result, expanded=2)
        else:
            st.warning("Not dispatched: rejected client-side before reaching the server.", icon="✋")
        if tool.result_text:
            st.caption('Content appended as `{"role": "tool"}` message')
            st.code(tool.result_text, language="markdown", wrap_lines=True)

        # Step 3 ----------------------------------------------------------- #
        st.markdown("**③ Iteration counter & execution latency**")
        c1, c2, c3 = st.columns(3)
        c1.metric("Iteration", f"{tool.turn} / {max_turns or '—'}")
        c2.metric("MCP round-trip", fmt_ms(tool.latency_ms))
        c3.metric("Status", STATUS_LABEL[tool.status].split(" (")[0])

        if tool.status == "blocked":
            first_line = tool.result_text.splitlines()[0] if tool.result_text else ""
            st.error(f"**Security layer rejected this call; the server is still running.**\n\n`{first_line}`", icon="🛡️")


def render_timeline(trace: RunTrace | None) -> None:
    """Render a run as an iteration-by-iteration accordion of tool calls."""
    if trace is None:
        st.info("No runs yet. Send a prompt to watch the agent coordinate tools in real time.", icon="📡")
        return

    calls = trace.tool_calls
    blocked = sum(1 for c in calls if c.status == "blocked")
    tool_ms = sum(c.latency_ms or 0 for c in calls)
    llm_ms = sum(t.llm_latency_ms or 0 for t in trace.turns)
    state = {"running": "🟡 running", "done": "🟢 complete", "error": "🔴 error"}[trace.status]

    st.markdown(f"**Prompt:** {trace.prompt}")
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Status", state)
    m2.metric("Iterations", len(trace.turns))
    m3.metric("Tool calls", f"{len(calls)}" + (f" ({blocked}🛡️)" if blocked else ""))
    m4.metric("Total", fmt_ms(trace.total_latency_ms), help=f"LLM {fmt_ms(llm_ms)} · tools {fmt_ms(tool_ms)}")

    last_call = calls[-1].call_id if calls else None
    for turn in trace.turns:
        llm = f" · LLM decision {fmt_ms(turn.llm_latency_ms)}" if turn.llm_latency_ms is not None else ""
        st.markdown(f"##### Iteration {turn.turn} / {turn.max_turns or '—'}{llm}")
        if trace.mode == "agent" and turn.llm_latency_ms is not None and not turn.tools:
            st.caption("LLM produced a final answer without calling a tool.")
        elif turn.llm_content:
            st.caption(f"Model note: {turn.llm_content}")
        for tool in turn.tools:
            expanded = tool.status in ("running", "blocked") or tool.call_id == last_call
            _render_tool_call(tool, turn.max_turns, trace.mode, expanded)
        if trace.status == "running" and turn is trace.turns[-1] and not turn.tools:
            st.caption("🧠 Waiting for the LLM to choose tools…")

    if trace.error:
        st.error(trace.error, icon="🔴")
    elif trace.status == "done" and trace.mode == "agent":
        suffix = " (max_turns reached; forced final answer)" if trace.hit_max_turns else ""
        st.success(f"Final natural-language answer produced{suffix}.", icon="🏁")
