"""Read-only SQL access to the enterprise operations SQLite database.

Safety is layered so that no single bug can allow a write:

1. **Static validation** (:func:`validate_read_only_sql`): comments and quoted
   literals are masked out, then the query must be exactly one statement that
   starts with ``SELECT`` or ``WITH`` and contains no DDL/DML keywords.
2. **Read-only connection**: the database is opened via a ``file:...?mode=ro``
   URI, so SQLite itself refuses writes.
3. **``PRAGMA query_only``** plus an **authorizer callback** that allows only
   read actions (``SELECT``, ``READ``, ``RECURSIVE``, non-blocklisted
   ``FUNCTION`` calls, and side-effect-free schema-introspection pragmas used
   as table-valued functions such as ``pragma_table_info('orders')``).
4. **Resource limits**: a progress-handler timeout, a row cap, a maximum SQL
   text length, and ``SQLITE_LIMIT_LENGTH`` (caps any string/blob value, which
   defeats ``zeroblob(900000000)`` / ``randomblob`` memory bombs).
"""

from __future__ import annotations

import asyncio
import os
import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

from .errors import format_error

TOOL_NAME = "query_database"

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "enterprise_ops.db"

MAX_ROWS = 100
QUERY_TIMEOUT_SECONDS = 5.0
MAX_CELL_CHARS = 200
MAX_SQL_CHARS = 5_000
MAX_VALUE_BYTES = 1_000_000  # SQLITE_LIMIT_LENGTH: largest string/blob any expression may produce

FORBIDDEN_KEYWORDS: tuple[str, ...] = (
    "DROP", "DELETE", "UPDATE", "INSERT", "ALTER", "TRUNCATE", "ATTACH",
    "DETACH", "CREATE", "REPLACE", "UPSERT", "MERGE", "PRAGMA", "VACUUM",
    "REINDEX", "ANALYZE", "GRANT", "REVOKE", "BEGIN", "COMMIT", "ROLLBACK",
    "SAVEPOINT", "RELEASE",
)
# REPLACE is also the name of a harmless string function, replace(x, y, z); only
# the statement form (REPLACE INTO / INSERT OR REPLACE, possibly after a WITH
# prefix) is dangerous, so a REPLACE immediately followed by "(" is permitted.
_FORBIDDEN_RE = re.compile(
    r"\b(" + "|".join(k for k in FORBIDDEN_KEYWORDS if k != "REPLACE") + r"|REPLACE(?!\s*\())\b",
    re.IGNORECASE,
)
_ALLOWED_START_RE = re.compile(r"^\s*(SELECT|WITH)\b", re.IGNORECASE)

# Matches, in priority order: single-quoted strings, double-quoted / backtick /
# bracket identifiers, line comments, block comments.
_MASK_RE = re.compile(
    r"""
      (?P<str>'(?:[^']|'')*')
    | (?P<ident>"(?:[^"]|"")*"|`[^`]*`|\[[^\]]*\])
    | (?P<comment>--[^\n]*|/\*.*?\*/)
    """,
    re.VERBOSE | re.DOTALL,
)

_ALLOWED_AUTH_ACTIONS = frozenset({sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_RECURSIVE})

# SQL functions with side effects, filesystem access, or no business value but
# high abuse value (memory bombs). Denied even though SQLITE_FUNCTION is allowed.
_DENIED_FUNCTIONS = frozenset(
    {"load_extension", "fts3_tokenizer", "readfile", "writefile", "edit", "zeroblob", "randomblob"}
)

# Pragmas that are pure schema introspection; reachable only as table-valued
# functions (the PRAGMA *statement* keyword is rejected by the validator).
_ALLOWED_INTROSPECTION_PRAGMAS = frozenset(
    {"table_info", "table_xinfo", "table_list", "index_list", "index_info", "index_xinfo", "foreign_key_list"}
)


class UnsafeQueryError(ValueError):
    """Raised when a SQL string fails read-only validation."""


@dataclass(frozen=True)
class QueryResult:
    """Tabular result of a validated query."""

    columns: list[str]
    rows: list[tuple[object, ...]]
    truncated: bool


def get_db_path() -> Path:
    """Return the database path, honouring the ``MCP_DB_PATH`` override."""
    override = os.environ.get("MCP_DB_PATH")
    return Path(override).resolve() if override else DEFAULT_DB_PATH


def _mask(sql: str) -> str:
    """Replace literals/identifiers with neutral placeholders and drop comments.

    This means keywords inside strings (``WHERE note = 'DELETE me'``) or quoted
    identifiers are not mistaken for statements, while keywords hidden behind
    comments are still exposed to the keyword scan.
    """

    def repl(match: re.Match[str]) -> str:
        if match.group("str") is not None:
            return "''"
        if match.group("ident") is not None:
            return "_ident_"
        return " "

    return _MASK_RE.sub(repl, sql)


def validate_read_only_sql(sql_query: str) -> str:
    """Validate that ``sql_query`` is a single read-only SELECT statement.

    Args:
        sql_query: Raw SQL supplied by the model.

    Returns:
        The query with surrounding whitespace and trailing semicolons removed.

    Raises:
        UnsafeQueryError: If the query is empty, malformed, contains multiple
            statements, does not start with SELECT/WITH, or contains a
            forbidden DDL/DML keyword.
    """
    if not isinstance(sql_query, str) or not sql_query.strip():
        raise UnsafeQueryError("Query is empty.")

    if len(sql_query) > MAX_SQL_CHARS:
        raise UnsafeQueryError(f"Query too long ({len(sql_query)} chars; max {MAX_SQL_CHARS}).")

    cleaned = sql_query.strip().rstrip(";").strip()
    masked = _mask(cleaned)

    # After masking, the only quotes left should be our '' placeholders.
    leftover = masked.replace("''", "")
    if any(ch in leftover for ch in ("'", '"', "`")) or "/*" in leftover:
        raise UnsafeQueryError("Unterminated string literal, identifier, or comment.")

    if ";" in masked:
        raise UnsafeQueryError("Multiple statements are not allowed; submit exactly one SELECT.")

    if not _ALLOWED_START_RE.match(masked):
        raise UnsafeQueryError("Only SELECT queries (optionally starting with WITH) are allowed.")

    forbidden = sorted({m.group(1).upper() for m in _FORBIDDEN_RE.finditer(masked)})
    if forbidden:
        raise UnsafeQueryError(f"Forbidden keyword(s) detected: {', '.join(forbidden)}.")

    return cleaned


def _authorizer(action: int, arg1: str | None, arg2: str | None, *_rest: object) -> int:
    """SQLite authorizer: default-deny, allowing only read operations.

    For ``SQLITE_FUNCTION`` SQLite passes the function name in ``arg2``; for
    ``SQLITE_PRAGMA`` it passes the pragma name in ``arg1`` and its argument in
    ``arg2``. Only pragmas that are pure, read-only introspection (none of them
    accept an assignment) are allowed.
    """
    if action in _ALLOWED_AUTH_ACTIONS:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_FUNCTION:
        return sqlite3.SQLITE_DENY if (arg2 or "").lower() in _DENIED_FUNCTIONS else sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_PRAGMA and (arg1 or "").lower() in _ALLOWED_INTROSPECTION_PRAGMAS:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def _connect_read_only(db_path: Path) -> sqlite3.Connection:
    """Open ``db_path`` read-only via a SQLite URI (``mode=ro``)."""
    if not db_path.is_file():
        raise FileNotFoundError(f"Database not found at {db_path}. Run `uv run python seed_db.py` first.")
    uri = f"{db_path.as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=QUERY_TIMEOUT_SECONDS, check_same_thread=False)
    conn.execute("PRAGMA query_only = ON")
    conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, MAX_VALUE_BYTES)
    conn.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH, MAX_SQL_CHARS * 4)
    conn.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
    return conn


def run_query(sql_query: str, db_path: Path | None = None, max_rows: int = MAX_ROWS) -> QueryResult:
    """Validate and execute a read-only query synchronously.

    Raises:
        UnsafeQueryError: If validation fails.
        sqlite3.Error: If SQLite rejects or fails to run the query.
        FileNotFoundError: If the database file does not exist.
    """
    query = validate_read_only_sql(sql_query)
    conn = _connect_read_only(db_path or get_db_path())
    try:
        conn.set_authorizer(_authorizer)
        deadline = time.monotonic() + QUERY_TIMEOUT_SECONDS
        # Returning a truthy value aborts the running statement.
        conn.set_progress_handler(lambda: int(time.monotonic() > deadline), 10_000)

        cursor = conn.execute(query)
        columns = [d[0] for d in cursor.description or []]
        rows = cursor.fetchmany(max_rows + 1)
        truncated = len(rows) > max_rows
        return QueryResult(columns=columns, rows=[tuple(r) for r in rows[:max_rows]], truncated=truncated)
    finally:
        conn.close()


def _fmt_cell(value: object) -> str:
    text = "NULL" if value is None else str(value)
    text = text.replace("|", "\\|").replace("\n", " ")
    return text if len(text) <= MAX_CELL_CHARS else text[: MAX_CELL_CHARS - 3] + "..."


def format_result(result: QueryResult) -> str:
    """Render a :class:`QueryResult` as a compact Markdown table."""
    if not result.columns:
        return "Query executed successfully but returned no columns."
    if not result.rows:
        return f"Query returned 0 rows. Columns: {', '.join(result.columns)}"

    lines = [
        "| " + " | ".join(result.columns) + " |",
        "|" + "|".join("---" for _ in result.columns) + "|",
    ]
    lines += ["| " + " | ".join(_fmt_cell(v) for v in row) + " |" for row in result.rows]
    summary = f"\n({len(result.rows)} row{'s' if len(result.rows) != 1 else ''}"
    summary += f"; truncated to first {MAX_ROWS} rows — add LIMIT/aggregation to narrow results)" if result.truncated else ")"
    return "\n".join(lines) + summary


def describe_schema(db_path: Path | None = None) -> str:
    """Return a one-line-per-table summary of the database schema.

    Used to enrich the tool description so the model can write correct SQL
    without first having to discover table names. Never raises.
    """
    try:
        conn = _connect_read_only(db_path or get_db_path())
    except Exception as exc:  # noqa: BLE001 - description must never break startup
        return f"(schema unavailable: {exc})"
    try:
        tables = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        ]
        parts = []
        for table in tables:
            cols = conn.execute("SELECT * FROM pragma_table_info(?)", (table,)).fetchall()
            col_desc = ", ".join(f"{c[1]} {c[2]}{' PK' if c[5] else ''}" for c in cols)
            parts.append(f"- {table}({col_desc})")
        return "\n".join(parts) if parts else "(no tables found)"
    except sqlite3.Error as exc:
        return f"(schema unavailable: {exc})"
    finally:
        conn.close()


async def query_database(sql_query: str) -> str:
    """Async entry point: run the query in a worker thread and format errors.

    Never raises; all failures are returned as formatted error strings.
    """
    try:
        result = await asyncio.to_thread(run_query, sql_query)
        return format_result(result)
    except UnsafeQueryError as exc:
        return format_error(
            TOOL_NAME, "RejectedQuery", str(exc),
            "This tool is strictly read-only. Rewrite as a single SELECT statement.",
        )
    except FileNotFoundError as exc:
        return format_error(TOOL_NAME, "DatabaseUnavailable", str(exc))
    except sqlite3.DatabaseError as exc:
        msg = str(exc)
        if "interrupted" in msg.lower():
            msg = f"Query exceeded the {QUERY_TIMEOUT_SECONDS:.0f}s time limit and was aborted."
        elif "too big" in msg.lower():
            msg = f"Query produced a value larger than the {MAX_VALUE_BYTES:,}-byte limit."
        elif "not authorized" in msg.lower():
            msg = ("Query used an operation or function that is not permitted (blocked by the SQLite "
                   "authorizer). Only plain reads are allowed; load_extension, zeroblob, randomblob, "
                   "writes, and non-introspection pragmas are denied.")
        return format_error(
            TOOL_NAME, "SQLiteError", msg,
            "Check table/column names against the schema in the tool description.",
        )
    except Exception as exc:  # noqa: BLE001 - tool must never crash the server
        return format_error(TOOL_NAME, type(exc).__name__, str(exc))
