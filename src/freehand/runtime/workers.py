"""On-demand accounting for headless descendants. No parent writes, polling or budget decisions."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterator

try:
    from . import osutil
except ImportError:
    import osutil


GOAL_ENV = "FREEHAND_PARENT_GOAL"


def _read(path: Path) -> dict[str, Any]:
    try:
        if osutil.is_link(path) or not path.is_file():
            return {}
        obj = json.loads(osutil.read_text(path))
        return obj if isinstance(obj, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


def _holds_session_lock(state: Path) -> bool:
    if not osutil.can_lock():
        return True
    # A killed worker leaves stale metadata. Don't take an exclusive lock, create a file, or wait for a live one.
    try:
        with osutil.session_lock_path(state.parent, state.parents[2]).open("rb") as lock:
            osutil.lock(lock, exclusive=False, blocking=False)
    except BlockingIOError:
        return True
    except OSError:
        pass
    return False


def tokens(meta: dict[str, Any]) -> int:
    counts = [meta.get(k) for k in ("input_tokens", "cached_tokens", "output_tokens")]
    if any(type(n) is not int or n < 0 for n in counts):
        raise ValueError("missing token counters")
    return counts[0] - counts[1] + counts[2]


def _descendants(parent: Path) -> Iterator[tuple[Path, bool, Any]]:
    # Index immutable parent links once per report. Read live counters only for reachable sessions,
    # including grandchildren whose immediate parent's counters may be temporarily unavailable.
    children: dict[str, list[tuple[Path, Any]]] = {}
    for d in parent.parent.iterdir():
        if d == parent or osutil.is_link(d):
            continue
        info = _read(d / "session.json")
        owner = info.get("parent_session")
        if isinstance(owner, str) and info.get("id") == d.name:
            children.setdefault(owner, []).append((d, info.get("worker_token_baseline", 0)))
    pending = [parent.name]
    seen = {parent.name}
    while pending:
        owner = pending.pop()
        for d, baseline in children.get(owner, ()):
            if d.name not in seen:
                seen.add(d.name)
                pending.append(d.name)
                yield d, owner != parent.name, baseline


def usage(parent: Path, meta: dict[str, Any], goal: dict[str, Any] | None = None) -> dict[str, Any]:
    """Keep direct and nested workers disjoint. Only the lead's own usage counts toward its budget."""
    scope = goal["worker_scope"] if goal else None
    lead = goal.get("tokens_used", 0) if goal else tokens(meta)
    result = {"scope": "goal" if scope else "session", "lead_tokens": lead, "worker_tokens": 0,
              "sessions": 0, "active": 0, "nested_tokens": 0, "nested_sessions": 0, "nested_active": 0,
              "combined_tokens": lead, "unavailable": 0}
    if parent.parent.name != "sessions":  # a standalone runtime has no session root
        return result
    try:
        for d, nested, baseline in _descendants(parent):
            state = d / ".state"
            data = {} if osutil.is_link(state) else _read(state / "meta.json")
            counts = data.get("worker_tokens_by_goal", {})
            if not data or not isinstance(counts, dict):
                result["unavailable"] += 1
                continue
            if scope and scope not in counts:
                continue
            try:
                # Forked histories include the source's usage, but per-goal counters start empty.
                if not scope and (type(baseline) is not int or baseline < 0):
                    raise ValueError("invalid worker baseline")
                amount = counts[scope] if scope else tokens(data) - baseline
                if type(amount) is not int or amount < 0:
                    raise ValueError("invalid counter")
            except ValueError:
                result["unavailable"] += 1
                continue
            result["nested_sessions" if nested else "sessions"] += 1
            result["nested_tokens" if nested else "worker_tokens"] += amount
            if (not scope or data.get("parent_goal") == scope) and data.get("status") == "running":
                if _holds_session_lock(state):
                    result["nested_active" if nested else "active"] += 1
                elif data.get("parent_operation"):
                    result["unavailable"] += 1  # the owner died without final accounting
    except OSError:
        result["unavailable"] += 1
    result["combined_tokens"] += result["worker_tokens"] + result["nested_tokens"]
    return result


def describe(u: dict[str, Any]) -> str:
    def group(amount: int, sessions: int, active: int) -> str:
        unit = "session" if sessions == 1 else "sessions"
        return f"{amount:,} ({sessions} {unit}, {active} active)"

    direct = group(u["worker_tokens"], u["sessions"], u["active"])
    nested = group(u["nested_tokens"], u["nested_sessions"], u["nested_active"])
    incomplete = f" · incomplete: {u['unavailable']} unavailable" if u["unavailable"] else ""
    return (f"{u['scope'].capitalize()} uncached input + output: lead {u['lead_tokens']:,} · direct workers {direct}"
            + (f" · nested workers {nested}" if u["nested_sessions"] else "")
            + f" · combined {u['combined_tokens']:,}{incomplete}")
