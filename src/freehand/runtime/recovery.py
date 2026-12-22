"""One session's write-ahead tool batch, not a queue of actions to retry. See docs/interruption-recovery.md."""
from __future__ import annotations

import hashlib
import json
import re
import threading
import uuid
from pathlib import Path
from typing import Any, Callable


class RecoveryError(RuntimeError):
    """Stop before dispatch if the outstanding checkpoint cannot be preserved."""


def records(path: Path, position: int):
    if path.is_file():
        with path.open("rb") as f:
            if 0 <= position <= path.stat().st_size:
                f.seek(position)
            for line in f:
                try:
                    event = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if isinstance(event, dict):
                    yield event


class Recovery:
    def __init__(self, directory: Path, write: Callable) -> None:
        self.path = directory / ".state" / "recovery.json"
        self.journal = directory / "log" / "journal.jsonl"
        self.write = write
        self.lock = threading.RLock()
        self.markers: dict[str, str] = {}
        self.batch: dict[str, Any] = {}
        self.operations: dict[str, dict[str, Any]] = {}

    def load(self) -> None:
        # The session lock excludes other writers. Watchers only run between load and end of turn.
        try:
            data = json.loads(self.path.read_bytes())
        except FileNotFoundError:
            self.batch, self.operations, self.markers = {}, {}, {}
            return
        if (not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("batch"), dict)
                or not isinstance(data.get("operations"), dict)):
            raise RecoveryError("Unknown recovery checkpoint; refusing to replace it.")
        self.batch, self.operations = data["batch"], data["operations"]
        self.markers = data.get("markers", {})
        if not isinstance(self.markers, dict) or not all(isinstance(m, str) for m in self.markers.values()):
            raise RecoveryError("Invalid interruption marker")
        for key, op in self.operations.items():
            if not re.fullmatch(r"t[0-9]+_c[0-9]+", key) or not isinstance(op, dict):
                raise RecoveryError("Invalid recovery operation")
        # A process can die between appending a terminal receipt and updating the pending file.
        pending = {op["id"]: op for op in self.operations.values() if op["state"] in ("dispatching", "running")}
        if pending:
            start = min(op["position"] for op in pending.values())
            for event in records(self.journal, start):
                if event.get("kind") == "tool_result" and (op := pending.get(event.get("operation"))):
                    self._terminal(op, event["exit_code"], event["duration_s"], event["killed"])
            for op in pending.values():
                if op["state"] in ("dispatching", "running"):
                    op["state"] = "unknown"  # no PID probing; a recorded PID is not proof of ownership
        for op in self.operations.values():
            if op["state"] == "pending":
                op["state"] = "not_started"

    def save(self) -> None:
        try:
            if self.operations or self.batch or self.markers:
                self.write(self.path, {"version": 1, "batch": self.batch, "operations": self.operations,
                                       "markers": self.markers})
            else:
                self.path.unlink(missing_ok=True)
        except OSError as exc:
            raise RecoveryError("Cannot persist tool recovery state") from exc

    def begin(self, agent: Any, calls: list[dict[str, Any]]) -> None:
        if not calls:
            return
        with self.lock:
            keys = [agent.out_path(k).stem for k in range(1, len(calls) + 1)]
            if self.batch or any(key in self.operations for key in keys):
                raise RecoveryError("Conflicting unfinished tool batch")
            # Include any queued inputs since the last save, not the entire editable history.
            self.batch = {"provider": agent.provider.name, "keys": keys, "delta": agent.items[agent.saved_len:],
                          "start": agent.saved_len}
            scope = agent.active_goal.state.get("worker_scope") if agent.active_goal else None
            for key, call in zip(keys, calls):
                self.operations[key] = {"id": uuid.uuid4().hex, "call": call["call_id"], "state": "pending",
                                        "tool": call.get("name"), "scope": scope}
            self.save()

    def update(self, key: str, **fields: Any) -> None:
        with self.lock:
            if key in self.operations:
                self.operations[key].update(fields)
                self.save()

    @staticmethod
    def _terminal(op: dict[str, Any], code: int, duration: float, killed: bool) -> None:
        op.update(state="terminated" if code < 0 else "finished", exit_code=code, duration=duration, killed=killed)

    def terminal(self, key: str, code: int, duration: float, killed: bool) -> None:
        with self.lock:
            if key in self.operations:
                self._terminal(self.operations[key], code, duration, killed)
                self.save()

    def reply(self, key: str, text: str) -> None:
        with self.lock:
            op = self.operations[key]
            if op["state"] == "pending":
                op["state"] = "not_started"
            if op["state"] == "dispatching":
                op["state"] = "unknown" if op["tool"] == "bash" else "finished"
            if op["tool"] != "bash" or op.get("background") or "exit_code" not in op:
                op["reply"] = text  # don't duplicate a completed foreground log in every subsequent checkpoint
            self.save()

    def committing(self, raw: bytes) -> None:
        # Write the prospective digest first. A mid-turn edit can move the whole delta to a different offset.
        with self.lock:
            if self.batch:
                self.batch["committed"] = hashlib.sha256(raw).hexdigest()
                self.save()

    def complete(self) -> None:
        with self.lock:
            if self.batch:
                for key in self.batch["keys"]:
                    op = self.operations[key]
                    if op.get("background") or op.get("unreported"):
                        op.pop("reply", None)
                    else:
                        del self.operations[key]
                self.batch = {}
                self.save()

    def interrupt(self, scope: str | None, *, neutral: bool) -> None:
        with self.lock:
            self.markers[scope or "session"] = ("stop:" if neutral else "interrupt:") + uuid.uuid4().hex
            self.save()

    def release_scope(self, scope: str | None) -> None:
        if scope:
            with self.lock:
                if scope in self.markers:
                    self.markers["session"] = self.markers.pop(scope)
                for op in self.operations.values():
                    if op.get("scope") == scope:
                        op["scope"] = None
                self.save()

    def delivery(self, scope: str | None, live: set[str], included: set[str]) -> tuple[str, set[str]]:
        # A paused objective's pending facts survive unrelated questions. Neither reading /ps nor opening a
        # session creates a model request. IDs in this snapshot cannot acknowledge jobs launched by the response.
        with self.lock:
            received = {self.operations[k]["id"] for k in included if k in self.operations}
            pending = [(k, op) for k, op in self.operations.items() if k not in live and k not in included
                       and op.get("scope") in (None, scope)]
            markers = {m for owner, m in self.markers.items() if owner in ("session", scope)}
            received.update(markers)
            lines = []
            if markers:
                lines.append("[harness] the user interrupted your previous turn." if any(
                    m.startswith("interrupt:") for m in markers) else "[harness] The previous run was stopped.")
            if pending:
                lines.append("[harness] Previously interrupted work. Verify artifacts before repeating actions.")
            for key, op in pending[:12]:
                lines.append(describe(key, op))
                received.add(op["id"])
            if len(pending) > 12:
                lines.append(f"{len(pending) - 12} more pending. See .state/recovery.json.")
            return "\n".join(lines), received

    def unseen(self, scope: str | None, received: set[str]) -> bool:
        # Check before reserving the response's own operations. A count of remaining pages isn't
        # sufficient: an empty-response retry repeats the previous input instead of sending a page.
        with self.lock:
            return any(op.get("scope") in (None, scope) and op["id"] not in received
                       for op in self.operations.values())

    def acknowledge(self, received: set[str]) -> None:
        if received:
            with self.lock:
                self.markers = {k: m for k, m in self.markers.items() if m not in received}
                self.operations = {key: op for key, op in self.operations.items() if op["id"] not in received}
                self.save()

    def restore(self, agent: Any, *, interrupted: bool = False) -> None:
        """Only under exclusive ownership. Reconstruct missing results without executing a single call."""
        if not self.batch:
            return
        batch = self.batch
        if batch["provider"] != agent.provider.name:
            raise RecoveryError("Recover the previous tool batch with its original provider before switching APIs.")
        delta, start = batch["delta"], batch["start"]
        if not interrupted:
            committed = batch.get("committed")
            if committed and agent.edited_pending:
                # A crash can leave the replaced transcript ahead of metadata. If the last-good copy
                # already contains this save, an offline edit (even deletion) is authoritative. Rollback
                # will restore the exchange from that copy, not from a second appended tail.
                good = agent.state_dir / "transcript.last_good.json"
                if good.is_file() and hashlib.sha256(good.read_bytes()).hexdigest() == committed:
                    self.complete()
                    return
                # The copy may instead predate replacement. Locate the exact native delta in validated
                # history, not just a provider call ID. A prefix edit can move it in either direction.
                if agent.items[start:start + len(delta)] != delta:
                    matches = [i for i, item in enumerate(agent.items)
                               if item == delta[0] and agent.items[i:i + len(delta)] == delta]
                    if len(matches) > 1:
                        raise RecoveryError("Ambiguous tool batch in edited transcript; check the saved history.")
                    if matches:
                        start = matches[0]
                if agent.items[start:start + len(delta)] == delta:
                    # Keep this exchange if the service rejects the edited prefix.
                    agent.edit_boundary = min(start, agent.edit_boundary) if agent.edit_boundary is not None else start
            if agent.items[start:start + len(delta)] != delta:
                if committed and committed in (agent.transcript_sha, agent.meta.get("transcript_sha")):
                    self.complete()
                    return
                start = len(agent.items)
                agent.items.extend(delta)
        open_calls = set(agent.provider.open_calls(agent.items[start:]))
        for key in batch["keys"]:
            op = self.operations[key]
            if op["call"] not in open_calls:
                continue
            op["unreported"] = True
            reply = op.get("reply")
            if reply is None:
                state = op["state"]
                if state in ("pending", "not_started"):
                    op["state"] = "not_started"
                    reply = "[interrupted by the user; not started]" if interrupted else "[not started before stop]"
                elif op.get("background"):
                    reply = f"[background launch {key} interrupted; verify effects before retrying]"
                elif "exit_code" in op:
                    reply = agent.recovered_output(key, op)
                else:
                    op["state"] = "unknown"
                    reply = "[outcome unknown; inspect partial effects before retrying]"
            agent.items.append(agent.provider.tool_result(op["call"], reply))
        if not interrupted:
            agent.save_transcript()
            agent.save_meta()
            self.complete()


def describe(key: str, op: dict[str, Any]) -> str:
    # Only runtime-owned fields are instructions. Never interpolate commands, reasons or untrusted output.
    code = op.get("exit_code")
    status = "outcome unknown; partial effects possible"
    if op.get("state") == "not_started":
        status = "not started"
    elif type(code) is int:
        status = f"exit {code}" if code >= 0 else f"signal {-code}; partial effects possible"
        if op.get("killed"):
            status += " (timeout)"
    if op.get("stop_requested"):
        status += "; stop requested"
    if op.get("cleanup_unverified"):
        status += "; descendant cleanup unverified"
    path = f" · log/outputs/{key}.txt" if "header" in op else ""
    return f"{key}: {status}{path}"


def recent(path: Path) -> list[str]:
    """Bound interactive reads even for a multi-month journal. No delivery guesses from editable context."""
    try:
        start = max(0, path.stat().st_size - 128 * 1024)
        rows = []
        for event in records(path, start):
            if event.get("kind") == "tool_result" and event.get("tool") == "bash":
                key = Path(str(event.get("output"))).stem
                if re.fullmatch(r"t[0-9]+_c[0-9]+", key) and type(event.get("exit_code")) is int:
                    rows.append(describe(key, {**event, "header": 0}))
        return rows[-5:][::-1]
    except OSError:
        return []
