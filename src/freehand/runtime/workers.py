"""On-demand accounting for direct headless children. No parent writes, polling or budget decisions."""
from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any, BinaryIO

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
        linked = directory.parent.name == "sessions" and meta.get("parent_operation")
        self.link = os.environ.get(ADMISSION_ENV, "") if linked else ""
        self.owner: BinaryIO | None = None

    def export(self, env: dict[str, str], operation: str) -> None:
        # Called under the same lock as Popen and handoff. No session scan, PID, or inherited descriptor.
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
        if path.is_symlink() or not path.is_file():
            return {}
        obj = json.loads(path.read_text(encoding="utf-8"))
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
    if (_read(directory / "session.json").get("parent_session") != parent.name
            or not re.fullmatch("[0-9a-f]{32}", scope)):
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


def usage(parent: Path, meta: dict[str, Any], goal: dict[str, Any] | None = None) -> dict[str, Any]:
    """Read only local metadata, once per child ID. Never mix a legacy goal's lead with lifetime worker totals."""
    scope = (goal or {}).get("worker_scope")
    lead = goal.get("tokens_used", 0) if goal and scope else tokens(meta)
    result = {"scope": "goal" if scope else "session", "lead_tokens": lead, "worker_tokens": 0,
              "combined_tokens": lead, "sessions": 0, "active": 0, "unavailable": 0}
    if parent.parent.name != "sessions":  # a standalone runtime has no session root
        return result
    try:
        for d in parent.parent.iterdir():
            if d == parent or d.is_symlink():
                continue
            info = _read(d / "session.json")
            if info.get("parent_session") != parent.name or info.get("id") != d.name:
                continue
            state = d / ".state"
            data = {} if state.is_symlink() else _read(state / "meta.json")
            counts = data.get("worker_tokens_by_goal", {})
            if not data or not isinstance(counts, dict):
                result["unavailable"] += 1
                continue
            if scope and scope not in counts:
                continue
            try:
                amount = counts[scope] if scope else tokens(data)
                if type(amount) is not int or amount < 0:
                    raise ValueError("invalid counter")
            except ValueError:
                result["unavailable"] += 1
                continue
            result["sessions"] += 1
            result["worker_tokens"] += amount
            if (not scope or data.get("parent_goal") == scope) and data.get("status") == "running":
                if _holds_session_lock(state):
                    result["active"] += 1
                elif data.get("parent_operation"):
                    result["unavailable"] += 1  # the owner died without final accounting
    except OSError:
        result["unavailable"] += 1
    result["combined_tokens"] += result["worker_tokens"]
    return result


def describe(u: dict[str, Any]) -> str:
    unit = "session" if u["sessions"] == 1 else "sessions"
    incomplete = f" · incomplete: {u['unavailable']} unavailable" if u["unavailable"] else ""
    return (f"{u['scope'].capitalize()} uncached input + output: lead {u['lead_tokens']:,} · "
            f"workers {u['worker_tokens']:,} ({u['sessions']} {unit}, {u['active']} active) · "
            f"combined {u['combined_tokens']:,}{incomplete}")
