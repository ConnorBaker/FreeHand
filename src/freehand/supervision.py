"""One private checkpoint per headless invocation. The launcher verifies the worker process exit."""
from __future__ import annotations

import datetime
import io
import json
import math
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import uuid
from pathlib import Path
from typing import Any, Callable

from freehand.runtime import auth, osutil, pylaunch, workers


STOP_SIGNALS = (signal.SIGINT, signal.SIGTERM) + ((signal.SIGHUP,) if hasattr(signal, "SIGHUP") else ())
REVIEW = {"done", "replied"}
LIMITS = {"stopped_usage_limit", "stopped_max_cost", "stopped_max_turns", "stopped_goal_limit", "stopped_goal_budget"}
KNOWN = REVIEW | LIMITS | {"stopped_refusal", "error", "interrupted", "context_full", "stopped_goal_stalled",
                           "stopped_goal_blocked"}
COUNTERS = ("model_calls", "tool_calls", "input_tokens", "cached_tokens", "cache_write_tokens", "output_tokens")

PARENT_IDS = ("parent_operation", "parent_invocation")
LAUNCH_FIELDS = ("started_at", "parent_session", *PARENT_IDS)


def _now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="milliseconds")


def _session_id(name: Any) -> str | None:
    return name if isinstance(name, str) and re.fullmatch(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{6}", name) else None


def _hex_id(value: Any) -> str | None:
    return value if isinstance(value, str) and re.fullmatch("[0-9a-f]{32}", value) else None


def valid_cost(cost: Any) -> bool:
    return type(cost) in (float, int) and 0 <= cost < math.inf


def _usage(usage: Any) -> dict[str, Any] | None:
    if not isinstance(usage, dict) or any(type(usage.get(k)) is not int or usage[k] < 0 for k in COUNTERS):
        return None
    known = usage.get("cost_known", True)
    if known is False and "cost_usd" in usage and usage["cost_usd"] is None:
        return {k: usage[k] for k in (*COUNTERS, "cost_usd", "cost_known")}
    if known is not True or not valid_cost(usage.get("cost_usd")):
        return None
    return {k: usage[k] for k in (*COUNTERS, "cost_usd")}


def _reason(record: dict[str, Any], rc: int | None) -> str:
    status = record["status"]
    if rc is None:
        return "missing_exit"
    if rc == 2 and (not record["session_id"] or status == "error"):
        return "startup_error"  # a busy resume has a session ID but never acquired the session
    if not record["session_id"]:
        return "missing_session"
    if status in REVIEW:
        if rc:
            return "worker_exit"
        return "review_required" if record["run_usage"] is not None else "invalid_usage"
    if status in LIMITS:
        return "limit"
    if status == "stopped_refusal":
        return "refusal"
    return status or "missing_result"


def verified_reason(record: dict[str, Any]) -> str | None:
    """Reconcile a saved result without trusting an interim decision or spawning a launcher."""
    rc, code, status = record.get("worker_exit"), record.get("cli_exit"), record.get("status")
    if (type(rc) is not int or type(code) is not int or not _session_id(record.get("session_id"))
            or type(record.get("resumed")) is not bool or not isinstance(status, str) or status not in KNOWN):
        return None
    for key in ("started_at", "ended_at"):
        try:
            if not datetime.datetime.fromisoformat(record.get(key)).tzinfo:
                return None
        except (TypeError, ValueError):
            return None
    usage = _usage(record.get("run_usage"))
    if record.get("run_usage") is not None and usage is None:
        return None  # A hold can lack usage, but a damaged bill isn't a verified receipt.
    reason = _reason({**record, "run_usage": usage}, rc)
    hold = reason != "review_required"
    if (record.get("reason") != reason or record.get("decision") != ("hold" if hold else "review")
            or code != (128 - rc if rc < 0 else rc or int(hold))):
        return None
    return reason


class Invocation:
    def __init__(self, name: str | None = None) -> None:
        self.id = name or uuid.uuid4().hex
        if not _hex_id(self.id):
            raise ValueError("invalid invocation ID")
        directory = auth.home() / "supervision"
        directory.mkdir(mode=0o700, exist_ok=True)
        if osutil.is_link(directory):
            raise OSError("unsafe supervision directory")
        self.path = directory / f"{self.id}.json"
        parent = _session_id(Path(os.environ.get("FREEHAND_SESSION", "")).name)
        self.record: dict[str, Any] = {
            "schema": 1, "invocation": self.id, "started_at": _now(), "ended_at": None,
            "parent_session": parent,
            "parent_operation": _hex_id(os.environ.get(workers.OPERATION_ENV)) if parent else None,
            "parent_invocation": _hex_id(os.environ.get(workers.INVOCATION_ENV)) if parent else None,
            "session_id": None, "resumed": None, "status": None, "run_usage": None,
            "worker_exit": None, "cli_exit": None, "decision": "pending", "reason": None,
        }
        self.control: int | None = None
        if name is None:
            self._save()
        else:
            pending = self._read()
            if pending["session_id"] or pending["status"]:
                raise ValueError("invocation already in use")
            # The launcher's identity, not a resumed session's original parent or the worker's environment.
            self.record.update({key: pending[key] for key in LAUNCH_FIELDS})

    def _save(self) -> None:
        fd, tmp = tempfile.mkstemp(dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self.record, f, allow_nan=False)
                f.write("\n")
            osutil.replace(tmp, self.path)
        finally:
            Path(tmp).unlink(missing_ok=True)

    def _read(self) -> dict[str, Any]:
        if osutil.is_link(self.path) or self.path.stat().st_size > 4096:
            raise ValueError("invalid checkpoint")
        data = json.loads(osutil.read_text(self.path))
        if not isinstance(data, dict) or data.keys() != self.record.keys():
            raise ValueError("invalid checkpoint fields")
        parent, sid, status = data["parent_session"], data["session_id"], data["status"]
        if (data["invocation"] != self.id or data["schema"] != 1 or data["decision"] != "pending"
                or data["ended_at"] is not None or not isinstance(data["started_at"], str)
                or (parent is not None and not _session_id(parent))
                or any(data[k] is not None and (not parent or not _hex_id(data[k])) for k in PARENT_IDS)
                or (sid is not None and not _session_id(sid))
                or (sid is None and data["resumed"] is not None) or (sid and type(data["resumed"]) is not bool)
                or (status is not None and (not isinstance(status, str) or status not in KNOWN | {"unknown"}))):
            raise ValueError("invalid checkpoint values")
        return data

    def session(self, name: str, resumed: bool) -> None:
        if self.record["session_id"] or self.record["status"] or not _session_id(name):
            raise OSError("invalid supervision session")
        self.record.update(session_id=name, resumed=resumed)
        self._save()

    def result(self, status: str, usage: dict[str, Any] | None = None) -> None:
        # Never log the original event: summaries, error details and commands belong only in session history.
        if self.record["status"] or status not in KNOWN:
            status = "unknown"
        self.record.update(status=status, run_usage=_usage(usage))
        self._save()

    def reviewable(self, rc: int) -> bool:
        return _reason(self.record, rc) == "review_required"

    def finish(self, rc: int | None) -> int:
        try:
            data = self._read()
            if any(data[key] != self.record[key] for key in LAUNCH_FIELDS):
                raise ValueError("inconsistent launch fields")
            self.record.update(session_id=data["session_id"], resumed=data["resumed"], status=data["status"],
                               run_usage=_usage(data["run_usage"]))
            reason = _reason(self.record, rc)
        except (OSError, ValueError, RecursionError):
            reason = "invalid_record"
        hold = reason != "review_required"
        code = 128 - rc if rc is not None and rc < 0 else rc or int(hold)
        self.record.update(ended_at=_now(), worker_exit=rc, cli_exit=code,
                           decision="hold" if hold else "review", reason=reason)
        self._save()
        if hold:
            print(f"Worker held: {reason}. Check supervision/{self.path.name} before continuing.", file=sys.stderr)
        return code

    def watch_launcher(self, stop: Callable[[int, Any], None]) -> None:
        if self.control is None:
            return
        fd = self.control

        def watch() -> None:
            # EOF is loss of the launcher, not permission to continue spending as an orphan.
            try:
                sig = os.read(fd, 1)
            except OSError:
                sig = b""
            stop(sig[0] if sig and sig[0] in STOP_SIGNALS else signal.SIGTERM, None)

        threading.Thread(target=watch, daemon=True).start()


def supervise(run: Callable[[Invocation], int]) -> int:
    """Embedded cli.main(argv) returns directly. The executable waits for an actual child process below."""
    try:
        invocation = Invocation()
        try:
            rc = run(invocation)
            sys.stdout.flush()
        except BaseException:
            invocation.finish(None)
            raise
        return invocation.finish(rc)
    except OSError:
        print("Worker held: could not finish worker or save supervision record. Check local effects.", file=sys.stderr)
        return 1


def launch(argv: list[str], read_stdin: bool) -> int:
    def run(invocation: Invocation) -> int:
        # Keep public stdout and stderr direct, so pipes, JSON streaming and terminals work as usual. Pass the
        # original arguments and optional piped task privately rather than duplicating them on a command line.
        payload = json.dumps([invocation.id, argv, sys.stdin.read() if read_stdin else ""]).encode("ascii")
        command = ([sys.executable, "__supervision__"] if getattr(sys, "frozen", False)
                   else pylaunch.module_command("freehand.supervision"))
        previous = {}
        with subprocess.Popen(command, stdin=subprocess.PIPE, env=pylaunch.child_env()) as proc:
            assert proc.stdin
            fd = proc.stdin.fileno()
            signalled = False

            def forward(sig, frame):
                nonlocal signalled
                if not signalled:
                    signalled = True
                    try:
                        os.write(fd, bytes([sig]))
                    except OSError:
                        pass  # The worker has already closed the pipe.

            try:
                proc.stdin.write(len(payload).to_bytes(8, "big") + payload)
                proc.stdin.flush()
                if threading.current_thread() is threading.main_thread():
                    for sig in STOP_SIGNALS:
                        previous[sig] = signal.signal(sig, forward)
                return proc.wait()
            finally:
                for sig, handler in previous.items():
                    signal.signal(sig, handler)

    return supervise(run)


def worker() -> int:
    from freehand import cli

    # Do not buffer the cancellation byte with the startup payload, or depend on the console's encoding.
    fd = sys.stdin.fileno()

    def receive(n: int) -> bytes:
        data = bytearray()
        while len(data) < n:
            chunk = os.read(fd, min(n - len(data), 65536))
            if not chunk:
                raise EOFError
            data.extend(chunk)
        return bytes(data)

    try:
        size = int.from_bytes(receive(8), "big")
        name, argv, task = json.loads(receive(size))
        invocation = Invocation(name)
    except (ValueError, EOFError, OSError, TypeError, RecursionError):
        return 1
    invocation.control = fd
    original = sys.stdin
    try:
        sys.stdin = io.StringIO(task)
        return cli.main(argv, _invocation=invocation)
    finally:
        sys.stdin = original


if __name__ == "__main__":
    sys.exit(worker())
