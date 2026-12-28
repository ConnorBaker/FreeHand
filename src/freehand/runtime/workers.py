"""On-demand accounting for headless descendants. No parent writes, polling or budget decisions."""
from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any, BinaryIO, Iterator

try:
    from . import osutil
except ImportError:
    import osutil


GOAL_ENV = "FREEHAND_PARENT_GOAL"
OPERATION_ENV = "FREEHAND_PARENT_OPERATION"
INVOCATION_ENV = "FREEHAND_PARENT_INVOCATION"
ADMISSION_ENV = "FREEHAND_WORKER_ADMISSION"


class Admission:
    """One live permit per Bash-bearing turn. Nested workers pass on the original owner's permit."""

    def __init__(self, directory: Path, meta: dict[str, Any]) -> None:
        self.directory = directory
        self.scope = meta.get("parent_goal")
        linked = directory.parent.name == "sessions" and meta.get("parent_operation")
        self.link = os.environ.get(ADMISSION_ENV, "") if linked else ""
        self.owner: BinaryIO | None = None

    def export(self, env: dict[str, str], operation: str) -> None:
        # begin() validated the current caller against the original parent. Forward only that
        # scope, not the raw environment of a resumed worker, and never override a local goal.
        if self.scope:
            env.setdefault(GOAL_ENV, self.scope)
        if not osutil.can_lock() or self.directory.parent.name != "sessions":
            return
        if not self.link:
            state = self.directory / ".state"
            # Publish an already locked file. Its contents alone never authorize a stale invocation.
            # Windows cannot replace an open file. The per-turn name is published only via the child env.
            path = state / (f"worker-{operation}.lock" if osutil.WINDOWS else "worker-admission")
            if osutil.WINDOWS:
                f = path.open("xb")
                name = str(path)
            else:
                fd, name = tempfile.mkstemp(dir=state)
                f = os.fdopen(fd, "wb")
            try:
                f.write(operation.encode("ascii"))
                f.flush()
                osutil.lock(f, blocking=False)
                if not osutil.WINDOWS:
                    os.replace(name, path)
            except BaseException:
                f.close()
                Path(name).unlink(missing_ok=True)
                raise
            self.owner = f
            self.link = f"{self.directory.name}:{operation}"
        env[ADMISSION_ENV] = self.link

    def closed(self) -> bool:
        if self.owner is not None:
            return self.owner.closed
        if not self.link:
            return False
        if not osutil.can_lock() or not (match := re.fullmatch(r"([a-zA-Z0-9_-]+):([0-9a-f]{32})", self.link)):
            return True
        parent = self.directory.parent / match[1]
        permit = f"worker-{match[2]}.lock" if osutil.WINDOWS else "worker-admission"
        path = parent / ".state" / permit
        try:
            if any(osutil.is_link(p) for p in (parent, path.parent, path)) or not path.is_file():
                return True
            with path.open("rb") as f:
                try:
                    osutil.lock(f, exclusive=False, blocking=False)
                except BlockingIOError:
                    return f.read(33) != match[2].encode("ascii")
        except OSError:
            pass
        return True  # unlocked, absent or unreadable: do not dispatch new work

    def close(self) -> None:
        if self.owner is not None and not self.owner.closed:
            self.owner.close()
            if osutil.WINDOWS:
                try:
                    Path(self.owner.name).unlink(missing_ok=True)
                except OSError:
                    pass  # unlocked files cannot authorize a worker


def _read(path: Path) -> dict[str, Any]:
    try:
        if osutil.is_link(path) or not path.is_file():
            return {}
        obj = json.loads(osutil.read_text(path))
        return obj if isinstance(obj, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


def begin(directory: Path, meta: dict[str, Any], interactive: bool) -> None:
    """A resumed child keeps its original parent, but each headless invocation may serve a different goal."""
    meta.pop("parent_goal", None)
    scope = os.environ.get(GOAL_ENV, "")
    meta.pop("parent_operation", None)
    if interactive:
        return
    parent = Path(os.environ.get("FREEHAND_SESSION", ""))
    if parent.parent != directory.parent:
        return
    # A resumed worker must obey the current caller's admission cutoff, even when a different
    # session created it. Only the original parent owns the lifetime and goal accounting.
    operation = os.environ.get(OPERATION_ENV, "")
    if re.fullmatch("[0-9a-f]{32}", operation):
        meta["parent_operation"] = operation
    if (not re.fullmatch("[0-9a-f]{32}", scope)
            or _read(directory / "session.json").get("parent_session") != parent.name):
        return
    by_goal = meta.setdefault("worker_tokens_by_goal", {})
    if isinstance(by_goal, dict):
        meta["parent_goal"] = scope
        by_goal.setdefault(scope, 0)


def account(meta: dict[str, Any], tokens: int) -> None:
    scope, counts = meta.get("parent_goal"), meta.get("worker_tokens_by_goal")
    if isinstance(scope, str) and isinstance(counts, dict) and type(counts.get(scope)) is int:
        counts[scope] += tokens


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


def fork_baseline(directory: Path) -> int:
    # Use the copy after journal recovery. Its source may already have moved on.
    meta = _read(directory / ".state" / "meta.json")
    try:
        amount = tokens(meta)
    except ValueError as exc:
        raise RuntimeError("missing token counters for worker fork") from exc
    if meta["cached_tokens"] > meta["input_tokens"]:
        raise RuntimeError("invalid cached token count for worker fork")
    return amount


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
