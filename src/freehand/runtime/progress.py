"""Opt-in progress communication; reminders ride existing model requests, never start their own."""
from __future__ import annotations

import re
import time
from types import SimpleNamespace
from typing import Any, Callable

PROMPT = """
## Progress updates
Before your first tool call, state in one sentence what you are about to do. While working, give short updates at
key moments: when you find something, change direction, or hit a blocker. Brief is good; silent is not. One sentence
per update is almost always enough. Use the person's language.
Share useful findings, decisions and next steps, not your internal deliberation. Group related operations into one
update rather than narrating each tool call. Do not invent progress or repeat an update when nothing has changed.
Before a lengthy operation, briefly say what you are doing and why. If work remains, include your update with the
next tool call in the same response: a reply without a tool call ends your turn. Finish with the result, not a promise
to keep working.
"""
REMINDER = ("[harness] The user hasn't heard from you in a while. As you continue, keep them updated when there's "
            "something to tell: a finding, a change of plan, or a blocker. One short sentence is enough; don't "
            "narrate internal deliberation or invent progress. If work remains, include the update with your next "
            "tool call in the same response.")
SILENT_RESPONSES = 5
SILENT_SECONDS = 60
MAX_REMINDERS = 3
METER = re.compile(r"\[harness\] turn \d+ \| context [\d,]+(?: / [\d,]+)? tokens \| total in [\d,]+ "
                   r"\(cached [\d,]+\) out [\d,]+(?: \| \$[\d.]+)? \| [\d.]+ min elapsed")


def old_note(item: dict[str, Any]) -> bool:
    role, text = item.get("role"), item.get("content")
    if role == "developer" and isinstance(text, list) and len(text) == 1:
        part = text[0]
        if isinstance(part, dict) and part.get("type") == "input_text":
            text = part.get("text")
    # A person or tool can quote an entire note. Only match complete system or developer messages.
    if role not in ("developer", "system") or not isinstance(text, str) or not text.startswith("[harness]"):
        return False
    return all(line == REMINDER or METER.fullmatch(line) for line in text.splitlines())


def for_request(agent: Any, provider: Any, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep dynamic instructions out of transcript edits, summaries, last-good snapshots and later requests."""
    current = [item for item in items if not old_note(item)]
    note = getattr(agent, "request_note", "")
    if note:
        # On a new submission, keep the user's words last. A completion delivery while working isn't a new request.
        pending = current.pop() if (getattr(agent, "initial_meter", False) and current
                                    and current[-1].get("role") == "user") else None
        # Claude may merge a note into the last system item. Never mutate the saved item or an earlier request.
        if current and current[-1].get("role") == "system":
            current[-1] = dict(current[-1])
        provider.add_note(SimpleNamespace(items=current, cfg=agent.cfg), note)
        if pending is not None:
            current.append(pending)
    return current


class Reminder:
    """One user turn's silence budget. Tool output and reasoning are not user-facing progress reports."""

    def __init__(self, clock: Callable[[], float] | None = None, *, interval: int | None = None) -> None:
        self.interval = interval
        self.clock = clock or time.monotonic
        self.since = self.clock()
        self.silent = 0
        self.sent = 0

    def observe(self, text: str) -> None:
        if text.strip():
            self.since = self.clock()
            self.silent = self.sent = 0
        else:
            self.silent += 1

    def note(self) -> str | None:
        if not self.silent or self.sent >= MAX_REMINDERS:
            return None
        elapsed = self.clock() - self.since
        if self.interval is not None:  # goals can make hundreds of calls per hour; time, not turns
            if not self.interval or elapsed < self.interval:
                return None
        elif self.silent < SILENT_RESPONSES and elapsed < SILENT_SECONDS:
            return None
        self.sent += 1
        # Re-arm from this reminder, not from the original update, so time-based reminders cannot pile up.
        self.silent = 0
        self.since = self.clock()
        return REMINDER
