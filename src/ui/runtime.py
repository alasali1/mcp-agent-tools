"""Long-lived MCP connection for synchronous UIs such as Streamlit.

Streamlit re-executes its script on every interaction, which does not fit
an async, stateful MCP stdio session. :class:`AgentRuntime` fixes that:

* a dedicated thread runs a private asyncio event loop forever;
* one task on that loop *owns* the ``MCPAgent`` context (anyio requires the
  same task to enter and exit the stdio/session task groups) and keeps the
  server subprocess alive until :meth:`shutdown`;
* UI code submits coroutines with :meth:`submit` and receives agent events
  through a thread-safe :class:`queue.Queue` for live rendering.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import json
import logging
import queue
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any, Coroutine, TypeVar

from openai import AsyncOpenAI

from src.client.agent_loop import AgentEvent, AgentResult, MCPAgent, ToolCallRecord

logger = logging.getLogger("ui.runtime")
T = TypeVar("T")

CONNECT_TIMEOUT_S = 60.0


@dataclass(frozen=True)
class HealthReport:
    """Result of a liveness probe against the MCP server."""

    alive: bool
    ping_ms: float | None
    tool_count: int
    detail: str = ""


class AgentRuntime:
    """Background event loop + persistent MCP session usable from sync code."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self.loop.run_forever, name="mcp-runtime", daemon=True)
        self._thread.start()
        self.agent = MCPAgent()
        self.connected_at: float | None = None
        self.calls_served = 0
        self._ready: concurrent.futures.Future[bool] = concurrent.futures.Future()
        self._stop: asyncio.Event | None = None
        self._owner = asyncio.run_coroutine_threadsafe(self._own_session(), self.loop)
        try:
            self._ready.result(timeout=CONNECT_TIMEOUT_S)
        except BaseException:
            self._stop_loop()
            raise

    # -- lifecycle --------------------------------------------------------- #
    async def _own_session(self) -> None:
        self._stop = asyncio.Event()
        try:
            async with self.agent:
                self.connected_at = time.time()
                self._ready.set_result(True)
                await self._stop.wait()
        except BaseException as exc:
            if not self._ready.done():
                self._ready.set_exception(exc)
            raise

    @property
    def alive(self) -> bool:
        """True while the session-owning task is still running."""
        return self._ready.done() and not self._owner.done()

    def shutdown(self, timeout: float = 10.0) -> None:
        """Close the MCP session (terminating the server) and stop the loop."""
        if self._stop is not None and not self._owner.done():
            self.loop.call_soon_threadsafe(self._stop.set)
            try:
                self._owner.result(timeout=timeout)
            except Exception:  # noqa: BLE001
                logger.exception("Error while closing MCP session")
        self._stop_loop()

    def _stop_loop(self) -> None:
        if self.loop.is_running():
            self.loop.call_soon_threadsafe(self.loop.stop)

    def submit(self, coro: Coroutine[Any, Any, T]) -> concurrent.futures.Future[T]:
        """Schedule ``coro`` on the runtime loop and return a thread-safe future."""
        if not self.alive:
            coro.close()
            raise RuntimeError("MCP runtime is not connected.")
        return asyncio.run_coroutine_threadsafe(coro, self.loop)

    # -- configuration ----------------------------------------------------- #
    @staticmethod
    def make_openai_client(api_key: str) -> AsyncOpenAI:
        """Build a per-session OpenAI client (never stored on the shared agent)."""
        return AsyncOpenAI(api_key=api_key)

    # -- operations -------------------------------------------------------- #
    def run_agent(
        self,
        prompt: str,
        events: queue.Queue[AgentEvent],
        history: list[dict[str, Any]] | None = None,
        model: str | None = None,
        max_turns: int | None = None,
        openai_client: AsyncOpenAI | None = None,
    ) -> concurrent.futures.Future[AgentResult]:
        """Start a full LLM tool-calling run; events stream into ``events``.

        ``model``, ``max_turns`` and ``openai_client`` are passed *per run*: the
        runtime is shared by every browser session (``st.cache_resource``), so
        mutating the agent would leak one user's settings or API key to others.
        """

        async def _run() -> AgentResult:
            try:
                return await self.agent.run(prompt, history, on_event=events.put, model=model,
                                            max_turns=max_turns, openai_client=openai_client)
            except Exception as exc:
                events.put(AgentEvent(kind="error", turn=0, data={"message": f"{type(exc).__name__}: {exc}"}))
                raise
            finally:
                self.calls_served += 1

        return self.submit(_run())

    def dispatch_tool(
        self, name: str, arguments: dict[str, Any], events: queue.Queue[AgentEvent] | None = None
    ) -> concurrent.futures.Future[ToolCallRecord]:
        """Call an MCP tool directly (no LLM), through the same client dispatch path."""

        async def _run() -> ToolCallRecord:
            put = events.put if events is not None else None
            if put:
                put(AgentEvent(kind="turn_start", turn=1, data={"max_turns": 1}))
            started = time.perf_counter()
            record = await self.agent.execute_tool_call(
                name, json.dumps(arguments), turn=1, call_id=f"direct-{uuid.uuid4().hex[:8]}", on_event=put
            )
            self.calls_served += 1
            if put:
                put(AgentEvent(kind="final", turn=1, data={
                    "answer": record.result, "total_latency_ms": (time.perf_counter() - started) * 1000,
                }))
            return record

        return self.submit(_run())

    def refresh_tools(self) -> concurrent.futures.Future[list[dict[str, Any]]]:
        """Re-run ``session.list_tools()`` on the live server."""
        return self.submit(self.agent.refresh_tools())

    def health(self, timeout: float = 5.0) -> HealthReport:
        """Ping the server over MCP and report liveness and round-trip time."""
        if not self.alive or self.agent.session is None:
            return HealthReport(False, None, 0, "session closed")

        async def _ping() -> float:
            started = time.perf_counter()
            await self.agent.session.send_ping()  # type: ignore[union-attr]
            return (time.perf_counter() - started) * 1000

        try:
            ms = self.submit(_ping()).result(timeout=timeout)
            return HealthReport(True, ms, len(self.agent.mcp_tools))
        except Exception as exc:  # noqa: BLE001
            return HealthReport(False, None, len(self.agent.mcp_tools), f"{type(exc).__name__}: {exc}")
