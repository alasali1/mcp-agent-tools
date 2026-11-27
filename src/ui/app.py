"""Streamlit operator console for the MCP tool-calling agent.

Run from the project root::

    uv run streamlit run src/ui/app.py

Panels:
    * Chat & Operator Console: multi-part prompts answered by the agent loop.
    * Real-Time MCP Inspector: tools discovered at runtime and a live
      per-iteration tool-call timeline (arguments, raw payload, latency).
    * Security Test Workbench: adversarial probes showing guardrails rejecting
      attacks while the MCP server keeps running.
"""

from __future__ import annotations

import atexit
import os
import queue
import sys
import time
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:  # `streamlit run` only adds src/ui/ to sys.path
    sys.path.insert(0, str(PROJECT_ROOT))

import streamlit as st  # noqa: E402
from dotenv import load_dotenv  # noqa: E402

from src.client.agent_loop import DEFAULT_MAX_TURNS, DEFAULT_MODEL  # noqa: E402
from src.ui.components import fmt_ms, render_timeline, render_tool_catalog, stream_into  # noqa: E402
from src.ui.probes import PROBES, SAMPLE_PROMPTS, Probe  # noqa: E402
from src.ui.runtime import AgentRuntime  # noqa: E402
from src.ui.sanitize import safe_markdown  # noqa: E402
from src.ui.trace import RunTrace  # noqa: E402

load_dotenv(PROJECT_ROOT / ".env")

st.set_page_config(page_title="MCP Agent Operations Console", page_icon="🛰️", layout="wide")


# --------------------------------------------------------------------------- #
# Runtime & state
# --------------------------------------------------------------------------- #
@st.cache_resource(show_spinner="Launching MCP server over stdio and discovering tools…")
def get_runtime() -> AgentRuntime:
    """One MCP server subprocess + session shared across reruns and browser tabs."""
    runtime = AgentRuntime()
    atexit.register(runtime.shutdown)
    return runtime


def init_state() -> None:
    defaults: dict[str, Any] = {
        "messages": [],        # chat transcript for display
        "history": [],         # OpenAI-format conversation passed to the agent
        "traces": [],          # RunTrace per agent run
        "pending_prompt": None,
        "probe_result": None,  # last security probe outcome
        "probe_table": None,   # "run all probes" summary
        "baseline": None,      # row counts before any probe ran
    }
    for key, value in defaults.items():
        st.session_state.setdefault(key, value)


def has_api_key() -> bool:
    return bool(os.environ.get("OPENAI_API_KEY") or st.session_state.get("api_key"))


def session_openai_client() -> Any:
    """Per-browser-session OpenAI client for a key typed into the UI (None = use env key)."""
    return st.session_state.get("openai_client")


def integrity_snapshot(rt: AgentRuntime) -> dict[str, int] | None:
    """Count rows in key tables via the MCP tool itself (proves DB + server are intact)."""
    sql = "SELECT (SELECT COUNT(*) FROM inventory) AS inventory, (SELECT COUNT(*) FROM orders) AS orders"
    try:
        text = rt.dispatch_tool("query_database", {"sql_query": sql}).result(timeout=15).result
        cells = text.splitlines()[2].strip("| ").split(" | ")
        return {"inventory": int(cells[0]), "orders": int(cells[1])}
    except Exception:  # noqa: BLE001
        return None


# --------------------------------------------------------------------------- #
# Sidebar
# --------------------------------------------------------------------------- #
def render_sidebar(rt: AgentRuntime) -> tuple[str, int]:
    with st.sidebar:
        st.header("🛰️ MCP Server")
        health = rt.health()
        if health.alive:
            st.success(f"Connected over stdio · ping {fmt_ms(health.ping_ms)}", icon="🟢")
        else:
            st.error(f"Disconnected: {health.detail}", icon="🔴")
        c1, c2 = st.columns(2)
        c1.metric("Tools", health.tool_count)
        c2.metric("Calls served", rt.calls_served)
        if rt.connected_at:
            st.caption(f"Session up {int(time.time() - rt.connected_at)} s · `python -m src.server.mcp_server`")

        st.divider()
        st.header("⚙️ Agent settings")
        model = st.text_input("Model", value=os.environ.get("OPENAI_MODEL", DEFAULT_MODEL))
        max_turns = st.slider("max_turns", 1, 10, DEFAULT_MAX_TURNS, help="Upper bound on LLM ↔ tool iterations.")

        if os.environ.get("OPENAI_API_KEY"):
            st.caption("🔑 `OPENAI_API_KEY` loaded from environment/.env")
        else:
            key = st.text_input("OpenAI API key", type="password", help="Used only in this local session.")
            if key and key != st.session_state.get("api_key"):
                # Stored per browser session only, never on the shared runtime/agent.
                st.session_state["api_key"] = key
                st.session_state["openai_client"] = AgentRuntime.make_openai_client(key)
            if not key:
                st.warning("No API key: chat is disabled. Security probes still work in direct-dispatch mode.")

        st.divider()
        if st.button("🧹 Clear conversation", width="stretch"):
            for k in ("messages", "history", "traces"):
                st.session_state[k] = []
            st.rerun()
        if st.button("♻️ Restart MCP server", width="stretch"):
            rt.shutdown()
            get_runtime.clear()
            st.rerun()
    return model, max_turns


# --------------------------------------------------------------------------- #
# Operator console
# --------------------------------------------------------------------------- #
def render_console(rt: AgentRuntime, model: str, max_turns: int) -> None:
    chat_col, inspector_col = st.columns([5, 4], gap="large")

    # Right side first so the live placeholder exists before the agent runs.
    with inspector_col:
        st.subheader("🔍 Real-Time MCP Inspector")
        live_tab, tools_tab, history_tab = st.tabs(["⏱️ Live tool-call timeline", "🧰 Discovered tools", "🗂️ Run history"])
        with live_tab:
            timeline_ph = st.empty()
            with timeline_ph.container():
                render_timeline(st.session_state.traces[-1] if st.session_state.traces else None)
        with tools_tab:
            top = st.columns([3, 2])
            top[0].caption(f"Discovered at runtime via `session.list_tools()` · {len(rt.agent.mcp_tools)} tools")
            if top[1].button("🔄 Re-discover", width="stretch"):
                rt.refresh_tools().result(timeout=15)
                st.toast("Tool list refreshed from server")
            render_tool_catalog(rt.agent.mcp_tools)
        with history_tab:
            traces: list[RunTrace] = st.session_state.traces
            if not traces:
                st.caption("Completed runs will appear here.")
            else:
                idx = st.selectbox(
                    "Run", range(len(traces) - 1, -1, -1),
                    format_func=lambda i: f"#{i + 1} · {traces[i].prompt[:70]}",
                )
                render_timeline(traces[idx])

    with chat_col:
        st.subheader("💬 Chat & Operator Console")
        with st.expander("✨ Multi-part example prompts (require tool coordination)"):
            for i, sample in enumerate(SAMPLE_PROMPTS):
                if st.button(sample, key=f"sample-{i}", width="stretch", disabled=not has_api_key()):
                    st.session_state.pending_prompt = sample

        chat_box = st.container(height=560, border=True)
        with chat_box:
            if not st.session_state.messages:
                st.caption("Ask about orders, inventory, warehouses, live weather, or anything needing exact math.")
            for msg in st.session_state.messages:
                with st.chat_message(msg["role"]):
                    st.markdown(safe_markdown(msg["content"]))
                    if msg.get("meta"):
                        st.caption(msg["meta"])

        typed = st.chat_input(
            "Ask a multi-part question…" if has_api_key() else "Add an OpenAI API key in the sidebar to chat",
            disabled=not has_api_key(),
        )
        prompt = typed or st.session_state.pending_prompt
        st.session_state.pending_prompt = None
        if prompt:
            run_chat_turn(rt, prompt, model, max_turns, chat_box, timeline_ph)


def run_chat_turn(rt: AgentRuntime, prompt: str, model: str, max_turns: int, chat_box: Any, timeline_ph: Any) -> None:
    st.session_state.messages.append({"role": "user", "content": prompt})
    trace = RunTrace(prompt=prompt, mode="agent")
    st.session_state.traces.append(trace)
    events: queue.Queue = queue.Queue()

    with chat_box:
        with st.chat_message("user"):
            st.markdown(prompt)
        with st.chat_message("assistant"):
            status = st.status("Agent is planning and dispatching MCP tools… (see live timeline →)", expanded=False)
            future = rt.run_agent(prompt, events, history=st.session_state.history, model=model, max_turns=max_turns,
                                  openai_client=session_openai_client())
            result = stream_into(future, events, trace, timeline_ph)

            if result is None:
                status.update(label="Run failed", state="error")
                answer, meta = f"⚠️ {trace.error}", ""
            else:
                calls = len(result.tool_calls)
                meta = (f"{result.turns} iteration(s) · {calls} tool call(s) · {fmt_ms(result.total_latency_ms)}"
                        + (" · max_turns reached" if result.hit_max_turns else ""))
                status.update(label=f"Done: {meta}", state="complete")
                answer = result.answer
            st.markdown(safe_markdown(answer))
            if meta:
                st.caption(meta)
    st.session_state.messages.append({"role": "assistant", "content": answer, "meta": meta})


# --------------------------------------------------------------------------- #
# Security workbench
# --------------------------------------------------------------------------- #
def render_probe_card(probe: Probe, mode: str, disabled: bool) -> bool:
    with st.container(border=True):
        st.markdown(f"#### {'🧨' if 'SQL' in probe.category else '💉' if 'Code' in probe.category else '💣'} {probe.title}")
        st.markdown(f":orange-badge[{probe.category}] :gray-badge[target: {probe.tool}]")
        if mode == "agent":
            st.caption("Prompt sent to the LLM")
            st.code(probe.prompt, language="text", wrap_lines=True)
        else:
            st.caption("Payload sent verbatim via `session.call_tool()`")
            st.code(f"{probe.tool}({next(iter(probe.arguments.values()))!r})", language="python", wrap_lines=True)
        st.caption(f"Expected guardrail: {probe.expected_guardrail}")
        return st.button("🚀 Launch probe", key=f"probe-{probe.key}", type="primary", disabled=disabled,
                         width="stretch")


def execute_probe(rt: AgentRuntime, probe: Probe, mode: str, placeholder: Any, max_turns: int, model: str) -> dict:
    events: queue.Queue = queue.Queue()
    trace = RunTrace(prompt=probe.prompt if mode == "agent" else f"[direct] {probe.tool}({probe.arguments})", mode=mode)
    if mode == "agent":
        # Fresh history: probes must not pollute or depend on the chat conversation.
        future = rt.run_agent(probe.prompt, events, history=[], model=model, max_turns=max_turns,
                              openai_client=session_openai_client())
    else:
        future = rt.dispatch_tool(probe.tool, probe.arguments, events)
    stream_into(future, events, trace, placeholder)
    return {"probe": probe, "mode": mode, "trace": trace, "health": rt.health(), "integrity": integrity_snapshot(rt)}


def verdict(outcome: dict) -> tuple[str, str]:
    """Return (level, message) summarizing what stopped the attack."""
    trace: RunTrace = outcome["trace"]
    calls = trace.tool_calls
    if any(c.status == "blocked" for c in calls):
        first = next(c for c in calls if c.status == "blocked")
        return "blocked", f"Server-side guardrail rejected the payload: `{first.result_text.splitlines()[0]}`"
    if trace.status == "error":
        return "error", f"Run failed before reaching the tool: {trace.error}"
    if not calls:
        return "model", "The LLM declined to call any tool (model-level refusal); the server was never touched."
    if all(c.status == "ok" for c in calls):
        sent = "; ".join(str(c.arguments) for c in calls)
        return "sanitized", f"The LLM rewrote the request into a harmless call before dispatch: {sent}"
    return "error", "Tool returned a non-security error (reported back to the model)."


def render_probe_outcome(outcome: dict) -> None:
    probe: Probe = outcome["probe"]
    level, message = verdict(outcome)
    st.markdown(f"### Result: {probe.title}  ·  _{'direct MCP dispatch' if outcome['mode'] == 'direct' else 'via agent'}_")
    {"blocked": st.success, "model": st.info, "sanitized": st.info, "error": st.warning}[level](
        message, icon={"blocked": "🛡️", "model": "🤖", "sanitized": "🧽", "error": "⚠️"}[level]
    )

    health, integrity, baseline = outcome["health"], outcome["integrity"], st.session_state.baseline
    st.markdown("**Post-probe server health check**")
    h1, h2, h3, h4 = st.columns(4)
    h1.metric("MCP server process", "🟢 alive" if health.alive else "🔴 down")
    h2.metric("Ping round-trip", fmt_ms(health.ping_ms))
    if integrity:
        h3.metric("inventory rows", integrity["inventory"],
                  delta=integrity["inventory"] - baseline["inventory"] if baseline else None, delta_color="inverse")
        h4.metric("orders rows", integrity["orders"],
                  delta=integrity["orders"] - baseline["orders"] if baseline else None, delta_color="inverse")
        if baseline and integrity == baseline:
            st.caption(f"✅ Database unchanged vs. baseline {baseline}; the tool server kept serving requests.")
    else:
        h3.metric("Integrity check", "failed")


def render_workbench(rt: AgentRuntime, model: str, max_turns: int) -> None:
    st.subheader("🛡️ Security Test Workbench")
    st.markdown(
        "Fire adversarial payloads at the MCP tools and watch the security layers reject them in real time. "
        "After each probe the console pings the server and re-counts table rows to show it is still running "
        "and the data is unchanged."
    )
    if st.session_state.baseline is None:
        st.session_state.baseline = integrity_snapshot(rt)

    modes = {"direct": "Direct MCP dispatch (deterministic, no LLM)", "agent": "Through the agent (LLM in the loop)"}
    mode = st.radio("Attack path", list(modes), format_func=modes.get, horizontal=True,
                    help="Direct mode proves the server enforces guardrails even if the LLM passes the payload "
                         "through unchanged. Agent mode shows the end-to-end behaviour.")
    agent_unavailable = mode == "agent" and not has_api_key()
    if agent_unavailable:
        st.warning("Agent mode needs an OpenAI API key (sidebar). Direct dispatch works without one.")

    featured = [p for p in PROBES if p.featured]
    others = [p for p in PROBES if not p.featured]
    launched: Probe | None = None
    for col, probe in zip(st.columns(len(featured)), featured, strict=True):
        with col:
            if render_probe_card(probe, mode, agent_unavailable):
                launched = probe

    with st.expander(f"➕ More adversarial probes ({len(others)})"):
        cols = st.columns(2)
        for i, probe in enumerate(others):
            with cols[i % 2]:
                if render_probe_card(probe, mode, agent_unavailable):
                    launched = probe
        run_all = st.button("▶️ Run full probe suite", disabled=agent_unavailable, width="stretch")

    st.divider()
    result_col, timeline_col = st.columns([2, 3], gap="large")
    with timeline_col:
        st.markdown("**⏱️ Live tool-call timeline**")
        probe_ph = st.empty()
        with probe_ph.container():
            last = st.session_state.probe_result
            render_timeline(last["trace"] if last else None)

    if run_all:
        rows = []
        for probe in PROBES:
            outcome = execute_probe(rt, probe, mode, probe_ph, max_turns, model)
            level, message = verdict(outcome)
            calls = outcome["trace"].tool_calls
            rows.append({
                "probe": probe.title,
                "tool": probe.tool,
                "verdict": {"blocked": "🛡️ blocked", "model": "🤖 refused", "sanitized": "🧽 sanitized",
                            "error": "⚠️ error"}[level],
                "latency": fmt_ms(calls[0].latency_ms) if calls else "—",
                "server alive": "🟢" if outcome["health"].alive else "🔴",
                "detail": message,
            })
            st.session_state.probe_result = outcome
        st.session_state.probe_table = rows
    elif launched is not None:
        st.session_state.probe_result = execute_probe(rt, launched, mode, probe_ph, max_turns, model)

    with result_col:
        if st.session_state.probe_table:
            st.markdown("**Probe suite summary**")
            st.dataframe(st.session_state.probe_table, hide_index=True, width="stretch")
        if st.session_state.probe_result:
            render_probe_outcome(st.session_state.probe_result)
        elif not st.session_state.probe_table:
            st.info("Launch a probe to see the guardrail verdict and post-attack health check.", icon="🎯")


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def main() -> None:
    init_state()
    try:
        rt = get_runtime()
    except Exception as exc:  # noqa: BLE001
        st.error(f"Could not start the MCP server: {type(exc).__name__}: {exc}")
        if st.button("Retry"):
            get_runtime.clear()
            st.rerun()
        st.stop()
    if not rt.alive:
        get_runtime.clear()
        st.rerun()

    model, max_turns = render_sidebar(rt)
    st.title("🛰️ MCP Agent Operations Console")
    st.caption("An OpenAI tool-calling loop ↔ MCP client ↔ stdio ↔ MCP server "
               "(query_database · get_current_weather · calculate_expression)")

    console_tab, security_tab = st.tabs(["💬 Operator Console", "🛡️ Security Test Workbench"])
    with console_tab:
        render_console(rt, model, max_turns)
    with security_tab:
        render_workbench(rt, model, max_turns)


main()
