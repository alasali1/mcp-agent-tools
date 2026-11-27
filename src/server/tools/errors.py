"""Shared error formatting so every tool reports failures the same way."""

from __future__ import annotations


def format_error(tool: str, kind: str, message: str, hint: str | None = None) -> str:
    """Build an error string the LLM can read and react to.

    Args:
        tool: Name of the tool that failed.
        kind: Short error category, e.g. ``"ValidationError"``.
        message: Human-readable description of what went wrong.
        hint: Optional suggestion telling the model how to recover.

    Returns:
        A single formatted error message beginning with ``ERROR``.
    """
    text = f"ERROR [{tool}] {kind}: {message}"
    if hint:
        text += f"\nHint: {hint}"
    return text
