"""MCP server exposing three tools over stdio.

Tools:
    * ``query_database``       – strictly read-only SQL over ``data/enterprise_ops.db``
    * ``get_current_weather``  – live weather via the Open-Meteo REST API
    * ``calculate_expression`` – safe AST-based arithmetic (no ``eval``/``exec``)

Run directly (from the project root)::

    uv run python -m src.server.mcp_server

Note on the SDK: this project depends on ``mcp>=2``, where the v1 ``FastMCP``
class was renamed to ``MCPServer`` (same decorator-based API). The import below
falls back to ``FastMCP`` so the module also runs on ``mcp<2``.
"""

from __future__ import annotations

import logging
import sys

from mcp.types import ToolAnnotations

try:  # mcp >= 2.0
    from mcp.server.mcpserver import MCPServer as FastMCP
except ImportError:  # pragma: no cover - mcp 1.x
    from mcp.server.fastmcp import FastMCP  # type: ignore[no-redef]

from src.server.tools import calculator_tool, sql_tool, weather_tool

# stdout is the JSON-RPC channel for stdio transport, so logs must go to stderr.
logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(asctime)s [server] %(levelname)s %(message)s")
logger = logging.getLogger("mcp_server")

mcp = FastMCP(
    name="enterprise-ops-tools",
    instructions=(
        "Tools for an enterprise operations assistant: read-only SQL over the company "
        "operations database, live weather lookups, and exact arithmetic."
    ),
)

QUERY_DATABASE_DESCRIPTION = f"""\
Run a single READ-ONLY SQL SELECT query against the company's enterprise operations SQLite database
(customers, products, warehouses, inventory, orders, order line items).

Use this whenever the user asks about business data: order status or totals, which customer placed an
order, stock levels per warehouse, products/SKUs and prices, warehouse locations, etc.

Rules:
- Exactly one statement, beginning with SELECT or WITH. SQLite dialect.
- INSERT/UPDATE/DELETE/DROP/ALTER/CREATE/ATTACH/PRAGMA and similar are rejected.
- At most {sql_tool.MAX_ROWS} rows are returned; use WHERE, aggregates, or LIMIT for large tables.
- Prefer JOINs to fetch related data in one call.
- Returns a Markdown table, or a message starting with 'ERROR' explaining what to fix.

Schema:
{sql_tool.describe_schema()}
"""


@mcp.tool(
    name="query_database",
    description=QUERY_DATABASE_DESCRIPTION,
    annotations=ToolAnnotations(title="Query operations database (read-only)", read_only_hint=True,
                                destructive_hint=False, idempotent_hint=True, open_world_hint=False),
)
async def query_database(sql_query: str) -> str:
    """Execute a validated read-only SQL query and return the rows as a Markdown table.

    Args:
        sql_query: A single SQLite SELECT (or WITH ... SELECT) statement.
    """
    logger.info("query_database: %s", sql_query)
    return await sql_tool.query_database(sql_query)


@mcp.tool(
    name="get_current_weather",
    description=(
        "Get the CURRENT real-world weather for a city using the live Open-Meteo API. "
        "Use this for questions about present weather, temperature, rain/snow, or wind at a location "
        "(e.g. a warehouse city from the database). Not for forecasts or historical weather.\n"
        "Input: a city name, optionally qualified with state/region or country to disambiguate, "
        "e.g. 'Seattle', 'Portland, OR', 'Paris, France'.\n"
        "Returns JSON with location, temperature (°C and °F), feels-like temperature, conditions, "
        "humidity, precipitation (mm), wind speed/gusts (km/h) and direction, or an 'ERROR' message."
    ),
    annotations=ToolAnnotations(title="Current weather", read_only_hint=True, destructive_hint=False,
                                idempotent_hint=False, open_world_hint=True),
)
async def get_current_weather(city: str) -> str:
    """Return a JSON weather report for ``city``.

    Args:
        city: City name, e.g. "Boise" or "Portland, OR".
    """
    logger.info("get_current_weather: %s", city)
    return await weather_tool.get_current_weather(city)


@mcp.tool(
    name="calculate_expression",
    description=(
        "Evaluate an arithmetic/algebraic expression EXACTLY and deterministically. Always use this instead "
        "of doing math yourself: totals, differences, percentages, unit conversions, averages, etc.\n"
        "Supports numbers, + - * / // % and ** (or ^) for powers, parentheses, constants pi/e/tau, and "
        "functions: sqrt, cbrt, exp, log (natural, optional base as 2nd arg), ln, log10, log2, sin, cos, tan, "
        "asin, acos, atan, atan2, sinh, cosh, tanh, degrees, radians, hypot, floor, ceil, trunc, round, abs, "
        "min, max, factorial, gcd, lcm, comb, perm. Trig functions use radians.\n"
        "Variables are not supported: substitute concrete numbers first. "
        "Example: '(3580 * 0.085) + 3580' or 'sqrt(2)^2 + 15 % 4'.\n"
        "Returns '<expression> = <result>' or an 'ERROR' message."
    ),
    annotations=ToolAnnotations(title="Calculator", read_only_hint=True, destructive_hint=False,
                                idempotent_hint=True, open_world_hint=False),
)
async def calculate_expression(expression: str) -> str:
    """Safely evaluate ``expression`` using an AST whitelist (never ``eval``).

    Args:
        expression: Arithmetic expression such as "2 * (3 + 4) ** 2".
    """
    logger.info("calculate_expression: %s", expression)
    return calculator_tool.calculate_expression(expression)


def main() -> None:
    """Start the MCP server on the stdio transport."""
    logger.info("Starting MCP server 'enterprise-ops-tools' on stdio (db=%s)", sql_tool.get_db_path())
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
