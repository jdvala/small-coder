"""Shared inline markdown parsing for both TUI and headless display."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

SpanKind = Literal["text", "code", "bold", "strike", "link", "em"]


@dataclass(frozen=True, slots=True)
class Span:
    """A parsed inline markdown span."""

    kind: SpanKind
    text: str
    link_url: str = ""


_INLINE_RE = re.compile(
    r"(?P<ticks>`+)(?P<code>.+?)(?P=ticks)"
    r"|\*\*(?P<bold>[^*\n]+?)\*\*"
    r"|__(?P<bold2>[^_\n]+?)__"
    r"|~~(?P<strike>[^~\n]+?)~~"
    r"|\[(?P<link_text>[^\]]+)\]\((?P<link_url>[^)]+)\)"
    r"|\*(?P<em_star>[^*\n]+?)\*"
    r"|(?<!\w)_(?P<em_under>[^_\n]+?)_(?!\w)"
)


def parse_inline_markdown(text: str, *, depth: int = 0) -> list[Span]:
    """Parse inline markdown and return a list of spans.
    
    Args:
        text: The text to parse
        depth: Recursion depth (max 3 to prevent infinite loops)
    
    Returns:
        List of Span objects representing the parsed markdown
    """
    if depth > 3:
        return [Span(kind="text", text=text)]
    
    spans: list[Span] = []
    pos = 0
    
    for match in _INLINE_RE.finditer(text):
        if match.start() > pos:
            spans.append(Span(kind="text", text=text[pos:match.start()]))
        
        if match.group("code") is not None:
            spans.append(Span(kind="code", text=match.group("code")))
        elif match.group("bold") is not None or match.group("bold2") is not None:
            inner = match.group("bold") or match.group("bold2") or ""
            spans.append(Span(kind="bold", text=inner))
        elif match.group("strike") is not None:
            spans.append(Span(kind="strike", text=match.group("strike") or ""))
        elif match.group("link_text") is not None:
            label = match.group("link_text") or ""
            url = match.group("link_url") or ""
            spans.append(Span(kind="link", text=label, link_url=url))
        else:
            inner = match.group("em_star") or match.group("em_under") or ""
            spans.append(Span(kind="em", text=inner))
        
        pos = match.end()
    
    if pos < len(text):
        spans.append(Span(kind="text", text=text[pos:]))
    
    return spans


def spans_to_rich_markup(spans: list[Span]) -> str:
    """Convert spans to Rich markup string.
    
    Args:
        spans: List of Span objects
    
    Returns:
        Rich markup string (e.g., "[bold]text[/bold]")
    """
    if not spans:
        return ""
    
    result = []
    for span in spans:
        if span.kind == "text":
            result.append(span.text)
        elif span.kind == "code":
            result.append(f"[bold]{span.text}[/bold]")
        elif span.kind == "bold":
            result.append(f"[bold]{span.text}[/bold]")
        elif span.kind == "strike":
            result.append(f"[strike]{span.text}[/strike]")
        elif span.kind == "link":
            if span.link_url:
                result.append(f"[link={span.link_url}]{span.text}[/link]")
            else:
                result.append(span.text)
        elif span.kind == "em":
            result.append(f"[italic]{span.text}[/italic]")
    
    return "".join(result)
