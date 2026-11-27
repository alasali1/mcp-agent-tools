import sqlite3

import pytest

from src.server.tools import sql_tool
from src.server.tools.sql_tool import UnsafeQueryError, run_query, validate_read_only_sql


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM orders",
        "select count(*) from orders;",
        "WITH t AS (SELECT 1 AS x) SELECT x FROM t",
        "SELECT * FROM orders WHERE status = 'DELETE me; DROP TABLE x'",  # keywords inside a literal
        'SELECT "update" FROM (SELECT 1 AS "update")',  # keyword as a quoted identifier
        "SELECT 1 -- trailing comment",
    ],
)
def test_allows_read_only_queries(sql: str) -> None:
    validate_read_only_sql(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "DROP TABLE orders",
        "DELETE FROM orders",
        "UPDATE orders SET status = 'x'",
        "INSERT INTO orders VALUES (1)",
        "ALTER TABLE orders ADD COLUMN x",
        "TRUNCATE TABLE orders",
        "ATTACH DATABASE 'x.db' AS x",
        "SELECT 1; DROP TABLE orders",
        "SELECT 1 /* */; DELETE FROM orders",
        "WITH x AS (SELECT 1) DELETE FROM orders",
        "SELECT * FROM orders WHERE 1=1 /* unterminated",
        "SELECT 'unterminated",
        "PRAGMA writable_schema = ON",
        "REPLACE INTO orders VALUES (1)",
        "   ",
    ],
)
def test_blocks_unsafe_queries(sql: str) -> None:
    with pytest.raises(UnsafeQueryError):
        validate_read_only_sql(sql)


def test_run_query_returns_rows() -> None:
    result = run_query("SELECT order_id, status FROM orders WHERE order_id = 4492")
    assert result.columns == ["order_id", "status"]
    assert result.rows == [(4492, "processing")]


def test_connection_is_read_only_even_if_validator_bypassed() -> None:
    conn = sql_tool._connect_read_only(sql_tool.get_db_path())
    try:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("DELETE FROM orders")
    finally:
        conn.close()


async def test_tool_returns_formatted_errors() -> None:
    out = await sql_tool.query_database("DROP TABLE orders")
    assert out.startswith("ERROR [query_database] RejectedQuery")
    out = await sql_tool.query_database("SELECT nope FROM orders")
    assert out.startswith("ERROR [query_database] SQLiteError")


async def test_runaway_query_times_out(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sql_tool, "QUERY_TIMEOUT_SECONDS", 0.2)
    out = await sql_tool.query_database(
        "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c) SELECT max(x) FROM c"
    )
    assert "time limit" in out


async def test_markdown_table_output() -> None:
    out = await sql_tool.query_database("SELECT sku, unit_price FROM products WHERE sku = 'SKU-90210'")
    assert "| sku | unit_price |" in out and "SKU-90210 | 89.5" in out
