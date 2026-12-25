"""Approval UI components for the TUI."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.keys import Keys

from small_coder.core.permissions import ApprovalOutcome, ApprovalPromptInfo
from small_coder.ui.tui_fragments import _text_fragment


def _approval_choice_for_key(key: str, *, person_only: bool) -> ApprovalOutcome | None:
    lower = key.lower()
    if key in (Keys.ControlM, Keys.ControlJ, Keys.Enter, "\r", "\n") or lower == "y":
        return ApprovalOutcome(approved=True, scope="once")
    if key in (Keys.Escape, Keys.ControlC) or lower == "n":
        return ApprovalOutcome(approved=False, reason="Denied by user.")
    if lower == "s" and not person_only:
        return ApprovalOutcome(approved=True, scope="target")
    if lower == "t" and not person_only:
        return ApprovalOutcome(approved=True, scope="tool")
    return None


@dataclass
class PendingApproval:
    """In-flight permission prompt rendered inline above the editor."""

    info: ApprovalPromptInfo
    future: asyncio.Future[ApprovalOutcome]


def _approval_fragments(info: ApprovalPromptInfo) -> StyleAndTextTuples:
    tool = info.call.tool_name
    subject = " ".join(info.subject.splitlines()).strip()
    if len(subject) > 96:
        subject = f"{subject[:93]}..."
    heading = f"Protected Command - `{tool}`" if info.person_only else f"Allow - `{tool}`"
    return [
        _text_fragment("approval.border", " ▎ "),
        _text_fragment("approval.title", heading),
        _text_fragment("approval.border", "\n ▎ "),
        _text_fragment("approval.subject", subject),
    ]


def _approval_hint_fragments(info: ApprovalPromptInfo) -> StyleAndTextTuples:
    tool = info.call.tool_name
    fragments: StyleAndTextTuples = [
        _text_fragment("approval.border", " ▎ "),
        _text_fragment("approval.key.primary", " Enter "),
        _text_fragment("approval.hint", " Allow   "),
    ]
    if not info.person_only:
        fragments.extend(
            [
                _text_fragment("approval.key", " s "),
                _text_fragment("approval.hint", " This target   "),
                _text_fragment("approval.key", " t "),
                _text_fragment("approval.hint", f" All {tool}   "),
            ]
        )
    fragments.extend(
        [
            _text_fragment("approval.key.danger", " Esc "),
            _text_fragment("approval.hint", " Deny   "),
            _text_fragment("approval.key", " d "),
            _text_fragment("approval.hint", " Reason"),
        ]
    )
    return fragments
