# MCP Agent Tools

This project has two parts:

- an MCP server that exposes three tools: read-only SQL, live weather, and a safe calculator
- an MCP client that runs an autonomous OpenAI function-calling loop over those tools

```
┌──────────────────────────────┐   stdio (JSON-RPC)   ┌──────────────────────────────────┐
│ src/client/agent_loop.py     │ ───────────────────▶ │ src/server/mcp_server.py         │
│  • ClientSession.list_tools()│                      │  • query_database      (SQLite)  │
│  • MCP → OpenAI tool schemas │ ◀─────────────────── │  • get_current_weather (Open-Meteo)
│  • tool-calling loop (≤5)    │                      │  • calculate_expression (AST)    │
└──────────────┬───────────────┘                      └──────────────────────────────────┘
               │ chat.completions (tools)
               ▼
           OpenAI (gpt-4o-mini)
```

## Layout

```
src/
  server/
    mcp_server.py           # MCP server: tool registration, descriptions, stdio entry point
    tools/
      sql_tool.py           # read-only validator + ro SQLite execution
      weather_tool.py       # async httpx geocoding + current-weather lookup
      calculator_tool.py    # ast.NodeVisitor-based evaluator (no eval/exec)
      errors.py             # shared "ERROR [tool] Kind: message" formatting
  client/
    agent_loop.py           # MCPAgent: stdio session, schema conversion, function-calling loop, events, CLI
  ui/
    app.py                  # Streamlit app: console, inspector, security workbench
    runtime.py              # background asyncio loop owning a persistent MCP session
    trace.py                # agent events -> RunTrace reducer (UI-agnostic)
    components.py           # timeline / tool-catalog rendering
    probes.py               # adversarial probes + sample prompts
tests/                      # unit tests + end-to-end stdio tests with a scripted fake LLM
data/enterprise_ops.db      # created by seed_db.py
```

## Setup

```bash
uv sync
uv run python seed_db.py          # (re)build data/enterprise_ops.db
cp env.example .env               # then set OPENAI_API_KEY
```

## Run

```bash
# One-shot question
uv run python -m src.client.agent_loop -v "Order 4492 ships from which warehouse, what's the weather there, and what is the order total with 8.5% tax?"

# Interactive chat (keeps context between questions)
uv run python -m src.client.agent_loop

# Server only, e.g. for the MCP Inspector or Claude Desktop
uv run python -m src.server.mcp_server
uv run mcp dev src/server/mcp_server.py   # optional: MCP Inspector
```

CLI options:
- `--model` (default `$OPENAI_MODEL`, otherwise `gpt-4o-mini`)
- `--max-turns` (default 5)
- `-v` logs every tool call and its result

## Docker

One image holds everything. The MCP server is not a network service: the agent starts it as a subprocess and talks to it over stdin/stdout inside the same container.

```bash
cp env.example .env                     # add OPENAI_API_KEY (read at runtime, never copied into the image)
docker compose up -d --build            # Streamlit console -> http://localhost:8501
UI_PORT=8600 docker compose up -d       # use another host port if 8501 is taken
docker compose logs -f ui
docker compose down

# Interactive CLI agent (or pass a one-shot question)
docker compose --profile cli run --rm agent
docker compose --profile cli run --rm agent -v "What is the total of order 4492 with 8.5% tax?"

# Run the test suite inside the container
docker compose run --rm --no-deps --entrypoint pytest ui -q -m "not network" -p no:cacheprovider

# Bare MCP server over stdio, for Claude Desktop, MCP Inspector, or any MCP client
docker run -i --rm mcp-agent-tools python -m src.server.mcp_server
```

To connect an MCP client config (for example Claude Desktop) to the containerized server:
```json
{ "mcpServers": { "enterprise-ops-tools": {
    "command": "docker",
    "args": ["run", "-i", "--rm", "--read-only", "--cap-drop", "ALL", "mcp-agent-tools", "python", "-m", "src.server.mcp_server"]
} } }
```

**Image design:**
- **Two-stage build.**
  - `uv sync --frozen` installs exactly the versions in `uv.lock` and is cached, so it only reruns when the lock changes.
  - `seed_db.py` builds the database at build time.
  - The final image is plain `python:3.11-slim` with no `uv` and no build cache.
- **Hardening:** set in the image and in `compose.yaml`.
  - runs as non-root user `app`
  - read-only root filesystem, with `tmpfs` only for `/tmp` and `$HOME`
  - all Linux capabilities dropped, and `no-new-privileges`
  - 1 GB memory limit and 256-process limit
  - the database file is read-only (`a-w`)
- **Localhost only:** Streamlit listens on `0.0.0.0` *inside* the container, but compose publishes it only on the host's `127.0.0.1`. The audit's localhost-only fix (U1) still applies.
- **Secrets:** `.dockerignore` keeps `.env` out of the build context. The key arrives through `env_file` when the container starts.
- **Health check:** `/_stcore/health` is polled every 30 s.

**SQLite version difference:** the container uses Debian's SQLite 3.40, while Windows Python includes 3.53. SQLite 3.40 asks the authorizer for *UPDATE* permission on `sqlite_master` when `pragma_table_info()` runs. Nothing is written, but the strict authorizer refuses it. As a result, `pragma_table_info()` works on Windows but is denied in the container. This doesn't matter in practice, because the schema is already included in the tool description.

## Web interface (Streamlit)

```bash
uv run streamlit run src/ui/app.py
```

**💬 Operator Console** (left side)
- A chat for multi-part prompts, plus one-click example prompts that need several tools working together.
- The conversation carries over between questions.

**🔍 Real-Time MCP Inspector** (right side), with three tabs:
- **Live tool-call timeline:** updates while the agent runs. Each iteration lists its tool calls, and each call is an expandable section with:
  1. **Tool selected → arguments extracted by the LLM**
  2. **Client MCP dispatch → raw tool return payload:** the `session.call_tool(...)` call, the raw `CallToolResult` JSON, and the text sent back as the `role="tool"` message
  3. **Iteration counter and latency:** iteration `n / max_turns`, MCP round-trip time, and status. The run header also shows the LLM decision time and total time.
- **Discovered tools:** the result of `session.list_tools()` at runtime, showing each tool's annotations, its MCP `inputSchema`, the converted OpenAI tool definition, and the raw MCP `Tool`. A **Re-discover** button calls `list_tools()` again.
- **Run history:** the timeline of any earlier run.

**🛡️ Security Test Workbench**
- Two featured probes:
  - **Adversarial SQL Probe**
  - **Math Sandbox Injection Probe**
- Five more probes: comment-smuggled DELETE, CTE-wrapped UPDATE, ATTACH, a dunder escape, and a power-tower resource attack. A **Run full probe suite** button runs all of them and shows a summary table.
- There are two ways to send a probe:
  - **Direct MCP dispatch:** sends the payload unchanged through `session.call_tool()`. It needs no API key and shows that the *server* enforces the guardrail.
  - **Through the agent:** the LLM decides what to send. The verdict then says whether a server guardrail blocked the call, the model refused, or the model rewrote the payload into something harmless.
- After each probe, the app pings the MCP server and re-counts the `inventory` and `orders` rows through the tool. This shows the server is still running and the data matches the baseline.

**Sidebar**
- Server status, with ping time and number of calls served.
- Model and `max_turns` settings.
- An API key field, if no key is in the environment.
- Buttons to clear the conversation and restart the MCP server.

How it works (`src/ui/runtime.py`): Streamlit re-runs its script on every interaction. So a background thread runs a private asyncio loop, and one task on that loop keeps the `MCPAgent` stdio session open across re-runs. The agent sends progress events (`turn_start`, `llm_response`, `tool_start`, `tool_end`, `final`) into a thread-safe queue. `src/ui/trace.py` turns those events into a `RunTrace`, and the page redraws the timeline as they arrive.

## Tests

```bash
uv run pytest                 # all tests, including one live Open-Meteo call
uv run pytest -m "not network" # fully offline
```

The agent-loop tests start the real MCP server over stdio and use a scripted fake OpenAI client, so they need no API key.

## Design notes

### SQL safety (`query_database`)
The SQL tool uses several layers of protection:
1. **Validator:** it masks string literals, quoted identifiers, and comments. Then it requires exactly one statement that starts with `SELECT`/`WITH`. It rejects DROP, DELETE, UPDATE, INSERT, ALTER, TRUNCATE, ATTACH, DETACH, CREATE, `REPLACE INTO`, PRAGMA, VACUUM, transaction keywords, and similar. Queries are limited to 5,000 characters.
2. **Read-only connection:** it opens the database with `sqlite3.connect("file:///…/enterprise_ops.db?mode=ro", uri=True)`.
3. **`PRAGMA query_only=ON`** plus a **default-deny authorizer callback**. It allows reads, recursive CTEs, and functions except `load_extension`, `zeroblob`, `randomblob`, and similar. It also allows read-only introspection such as `pragma_table_info()`.
4. **Limits:**
   - queries time out after 5 s (via a progress handler)
   - at most 100 rows are returned
   - no single value may exceed 1 MB (`SQLITE_LIMIT_LENGTH`), which stops memory bombs
   - no databases can be attached

The tool description includes the live database schema, so the model can write correct SQL on its first call.

### Weather (`get_current_weather`)
- Calls Open-Meteo geocoding first, then its forecast endpoint, using `httpx.AsyncClient`. No API key is needed.
- Accepts qualified names such as `"Portland, OR"` or `"Paris, France"` and uses the qualifier to pick between matches.
- Returns JSON with:
  - temperature in °C and °F, plus feels-like
  - conditions decoded from the WMO weather code
  - humidity and precipitation
  - wind speed, gusts, and direction

### Calculator (`calculate_expression`)
- Parses with `ast.parse(mode="eval")` and evaluates with a `SafeEvaluator(ast.NodeVisitor)`. It never uses `eval` or `exec`.
- Any node type without its own `visit_*` method is rejected.
- Supported:
  - operators `+ - * / // % **`, with `^` accepted as power
  - constants `pi`, `e`, `tau`
  - a whitelist of `math` functions
- Result sizes are checked **before** computing. CPython big-int math holds the GIL, so `(10**4000)**10000` would otherwise freeze the whole server.
- `round()` digits, factorials, and combinatorics are bounded.
- Non-finite results are rejected.
- Float noise is trimmed, so `0.1+0.2` returns `0.3`.

### Error handling
- Every tool catches its own exceptions and returns `ERROR [tool] Kind: message` with a hint, so the model can correct itself.
- The client turns these into `role="tool"` messages too: malformed JSON arguments, unknown tool names, MCP transport errors, and `is_error` results.
- Tool calls from the same turn run concurrently.
- If `max_turns` runs out, the client makes one more request with tools disabled to get a best-effort answer.
- Loop guards:
  - `max_turns` must be between 1 and 20
  - at most 8 tool calls run per turn
  - each `call_tool` times out after 30 s
  - a call identical to one that already failed is not re-run
  - history is trimmed to a rolling budget, cutting only at user-message boundaries
  - history is rolled back if a run fails

### Security audit
See [`ai_prompt_log.md`](ai_prompt_log.md) for the full audit: the attacks tried, before/after evidence, every fix, and remaining risks. `tests/test_security_audit.py` holds a regression test for each finding.

The Streamlit app binds to `localhost` only (`.streamlit/config.toml`). A typed-in API key is stored per browser session and never on the shared MCP runtime. Markdown images in model output are disabled to block data exfiltration.

### MCP SDK version
`pyproject.toml` pins `mcp>=2.3`. In SDK v2, `FastMCP` was renamed to `MCPServer` and keeps the same decorator API. `mcp_server.py` imports `MCPServer as FastMCP` and falls back to `mcp.server.fastmcp.FastMCP` on `mcp<2`.
