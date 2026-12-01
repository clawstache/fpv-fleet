"""Markdown rendering (markdown-it-py) with Obsidian [[wikilinks]] resolved to app links."""
from __future__ import annotations

import html
import re

from markdown_it import MarkdownIt
from mdit_py_plugins.tasklists import tasklists_plugin

from .vault import WIKILINK_RE

_md = MarkdownIt("commonmark", {"html": False, "linkify": False}).enable("table").enable("strikethrough").use(tasklists_plugin)


def resolve_wikilinks(text: str, targets: dict[str, str]) -> str:
    def repl(m: re.Match) -> str:
        name, alias = m.group(1).strip(), m.group(2)
        url = targets.get(name.lower())
        label = alias or name
        if url:
            return f"[{label}]({url})"
        return f"[{label}](/note/{name})"
    return WIKILINK_RE.sub(repl, text)


def render_markdown(text: str, targets: dict[str, str] | None = None) -> str:
    text = resolve_wikilinks(text, targets or {})
    return _md.render(text)


def render_inline(text: str, targets: dict[str, str] | None = None) -> str:
    """Inline markdown (bold, code, links) for single lines such as changelog entries."""
    text = resolve_wikilinks(text, targets or {})
    return _md.renderInline(text)


def escape(s: str) -> str:
    return html.escape(s, quote=True)
