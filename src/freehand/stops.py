"""On-demand provider-stop diagnostics, including linked workers and late job exits."""
from __future__ import annotations

import datetime
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from freehand import supervision
from freehand.runtime import agent, failures, osutil, providers, recovery


UNKNOWN = "unknown"


def _utc(value: Any) -> str:
    if type(value) in (int, float):
        try:
            when = datetime.datetime.fromtimestamp(value, datetime.timezone.utc)
            return when.isoformat(timespec="milliseconds").replace("+00:00", "Z")
        except (OverflowError, ValueError, OSError):
            pass
    return UNKNOWN


def _match(value: Any, pattern: str) -> str | None:
    return value if isinstance(value, str) and re.fullmatch(pattern, value) else None


def evidence(event: dict) -> dict:
    # Sessions can be imported or hand-edited. Don't interpolate even the stored diagnostic verbatim.
    raw = event.get("provider_stop")
    raw = raw if isinstance(raw, dict) else {}

    def choice(name, choices):
        value = raw.get(name)
        return value if isinstance(value, str) and value in choices else UNKNOWN

    status = raw.get("http_status")
    return {
        "time": _utc(raw.get("ts", event.get("ts"))),
        "trace_incomplete": event.get("trace_incomplete") is True,
        "journal_incomplete": event.get("journal_incomplete") is True,
        "provider": choice("provider", providers.PROVIDERS), "model": choice("model", agent.PRICING),
        "surface": choice("surface", ("terminal", "web", "headless", "acp", "runtime")),
        "phase": choice("phase", ("request", "compaction", "cache_refresh")),
        "scope": choice("scope", ("request", "conversation")),
        "signal": choice("signal", ("policy_flag", "prompt_rejection", "refusal", "content_filter")),
        "code": choice("code", failures.POLICY_STOPS | {"invalid_prompt"}),
        "transport": choice("transport", ("http", "websocket", "copilot-sdk")),
        "source": choice("source", ("http_error", "upgrade", "json", "sse", "stream", "sdk")),
        "status": status if type(status) is int and 100 <= status <= 599 else UNKNOWN,
        "request": providers.request_id({"x-request-id": raw.get("request_id")}) or UNKNOWN,
        "response": providers.response_id({"response_id": raw.get("response_id")}) or UNKNOWN,
        "version": _match(raw.get("version"), r"[0-9]{1,5}(?:\.[0-9]{1,5}){2}") or UNKNOWN,
        "build": _match(raw.get("src_hash"), "[0-9a-f]{64}") or UNKNOWN,
    }


def details(e: dict) -> str:
    scope = f"{e['scope']} stop"
    return (f"{e['time']} (UTC) | {scope} | {e['signal']}\n"
            f"Freehand {e['version']} ({e['surface']}); provider={e['provider']}; model={e['model']}; "
            f"phase={e['phase']}\n"
            f"Transport: {e['transport']} / {e['source']}; HTTP status: {e['status']}; code: {e['code']}\n"
            f"Provider request ID: {e['request']}\nProvider response ID: {e['response']}")


@dataclass
class Stop:
    turn: int | None
    evidence: dict
    invocation: str | None
    operations: list[Operation]
    fallback: str | None = None


@dataclass
class Operation:
    turn: int | None
    operation: str | None
    job: str | None
    exit: int | None = None
    outcome: str = "pending/unknown"
    late: bool = False

    def receipt(self, event: dict) -> None:
        code = event.get("exit_code")
        if type(code) is not int:
            return
        self.exit = code
        if event.get("killed"):
            self.outcome = "timed out"
        elif code < 0 or event.get("stop_requested"):
            self.outcome = "interrupted"
        else:
            self.outcome = "completed" if code == 0 else "failed"
        if event.get("cleanup_unverified"):
            self.outcome += "; cleanup unverified"


def _journal(directory: Path):
    path = directory / "log" / "journal.jsonl"
    if any(osutil.is_link(p) for p in (directory, path.parent, path)):
        raise OSError("Unsafe journal path")
    yield from recovery.records(path, 0)


def _saved_stop(directory: Path) -> Stop | None:
    # The restart guard precedes turn_end. Without that receipt there is no reliable invocation or job boundary.
    path = directory / ".state" / "meta.json"
    try:
        if any(osutil.is_link(p) for p in (directory, path.parent, path)) or not path.is_file():
            return None
        meta = json.loads(osutil.read_text(path))
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(meta, dict) or meta.get("status") != "stopped_refusal":
        return None
    turn = meta.get("turn")
    saved = evidence({"provider_stop": meta.get("provider_stop"), "journal_incomplete": True})
    if type(turn) is int and turn > 0 and saved["signal"] != UNKNOWN:
        return Stop(turn, saved, None, [], fallback="saved stop metadata")
    return None


def _classifier_stop(turn: int, event: dict) -> Stop:
    # A classifier event can outlive the checkpoint. Its details can include arbitrary provider text.
    e = evidence({"ts": event.get("ts"), "provider_stop": event.get("provider_stop"), "journal_incomplete": True})
    if e["signal"] == UNKNOWN:
        raw = event.get("details")
        filtered = isinstance(raw, dict) and raw.get("type") == "content_filter"
        e["signal"] = "content_filter" if filtered else "refusal"
    return Stop(turn, e, None, [], fallback="classifier evidence")


def _stops(directory: Path) -> list[Stop]:
    # A single streaming pass. Keep only IDs and receipt facts; a result can follow turn_end.
    stops: list[Stop] = []
    saved = _saved_stop(directory)
    classified: set[int] = set()
    covered: set[int | None] = set()
    batch: list[Operation] = []
    pending: dict[tuple, Operation] = {}
    for event in _journal(directory):
        if not event:
            continue
        kind = event.get("kind")
        turn = event.get("turn")
        if type(turn) is not int or turn < 0:
            turn = None
        elif saved and saved.turn is not None:
            # A matching receipt or newer journal turn supersedes the checkpoint.
            if turn > saved.turn or (turn == saved.turn and kind == "turn_end"):
                saved = None
        if kind == "refusal" and turn and turn not in classified:
            classified.add(turn)
            stops.append(_classifier_stop(turn, event))
        if kind == "turn_end":
            covered.add(turn)
        if event.get("tool") == "bash" and kind in ("tool_call", "tool_result"):
            op = supervision._hex_id(event.get("operation"))
            job = event.get("background_id")
            if not isinstance(job, str) or not re.fullmatch(r"t[0-9]{1,18}_c[0-9]{1,18}", job):
                job = None
            if not op:
                continue
            if kind == "tool_call":
                call = pending[op, job] = Operation(turn, op, job)
                batch.append(call)
            elif call := pending.pop((op, job), None):
                call.receipt(event)
        if kind == "turn_end" and event.get("status") == "stopped_refusal":
            start = event.get("after_turn")
            calls = [c for c in batch if type(start) is not int or (c.turn is not None and c.turn > start)]
            for call in calls:
                call.late = call.exit is None
            invocation = supervision._hex_id(event.get("invocation"))
            if invocation is None and event.get("invocation") is not None:
                invocation = UNKNOWN  # A damaged ID is not the same as an interactive session.
            stops.append(Stop(turn, evidence(event), invocation, calls))
        if (kind in ("finish", "turn_end", "rewind") or
                (kind == "user" and not event.get("queued") and not event.get("context_only"))):
            batch = []
    # Keep journal order, but prefer any final outcome, then the current checkpoint, over a classifier marker.
    if saved:
        covered.add(saved.turn)
    stops = [s for s in stops if not s.fallback or s.turn not in covered]
    if saved:
        stops.append(saved)
    return stops


def _worker_outcome(directory: Path, data: dict) -> str:
    reason = supervision.verified_reason(data)
    if reason == "review_required":
        return "completed; review required"
    if reason == "refusal":
        # A resume of a stopped conversation can return the same status without a provider call.
        # Even a fresh refusal can have zero billed calls. Only a matching receipt distinguishes them.
        try:
            for event in _journal(directory.parent / data["session_id"]):
                if (event and event.get("kind") == "turn_end" and event.get("status") == "stopped_refusal"
                        and event.get("invocation") == data["invocation"]
                        and isinstance(event.get("provider_stop"), dict)):
                    return "independent worker refusal"
        except OSError:
            pass
        return "refusal hold; new provider decision unconfirmed"
    if reason == "interrupted":
        return "interrupted"
    return "held" if reason else "pending/unknown"


def _workers(directory: Path, stop: Stop) -> dict[str, list[str]]:
    """Correlate direct invocations only. A child's latest session state can belong to a later assignment."""
    by_op: dict[str, list[str]] = {}
    root = directory.parent.parent / "supervision"
    operations = {c.operation for c in stop.operations if c.operation}
    if not operations or directory.parent.name != "sessions" or osutil.is_link(root):
        return by_op
    for path in sorted(root.glob("*.json")):
        if not supervision._hex_id(path.stem):
            continue
        try:
            if osutil.is_link(path) or not path.is_file() or path.stat().st_size > 4096:
                continue
            data = json.loads(osutil.read_text(path))
        except (OSError, ValueError, RecursionError):
            continue
        if (not isinstance(data, dict) or data.get("schema") != 1 or data.get("invocation") != path.stem
                or data.get("parent_session") != directory.name):
            continue
        parent = data.get("parent_invocation")
        if (parent is not None and not supervision._hex_id(parent)) or parent != stop.invocation:
            continue
        op = supervision._hex_id(data.get("parent_operation"))
        if op not in operations:
            continue
        outcome = _worker_outcome(directory, data)
        usage = supervision._usage(data.get("run_usage"))
        child = supervision._session_id(data.get("session_id")) or UNKNOWN
        calls = usage["model_calls"] if usage else UNKNOWN
        by_op.setdefault(op, []).append(f"worker {path.stem} session={child}: {outcome}; run model calls={calls}")
    return by_op


def report(directory: Path, *, turn: int | None = None) -> str | None:
    stops = _stops(directory)
    selected = next((s for s in reversed(stops) if turn is None or s.turn == turn), None)
    if not selected:
        return None
    return _local(directory, selected, stops[:-1] if turn is None else [])


def _local(directory: Path, selected: Stop, earlier: list[Stop]) -> str:
    e = selected.evidence
    lines = [f"Lead stop · turn {selected.turn if selected.turn is not None else UNKNOWN}", details(e),
             f"Runtime SHA-256: {e['build']}"]
    if selected.fallback:
        lines.append(f"Journal incomplete: no turn_end receipt. Showing {selected.fallback} only.")
    elif e["journal_incomplete"]:
        lines.append("Journal incomplete: a diagnostic write failed. The refusal receipt was saved.")
    if e["trace_incomplete"]:
        lines.append("Call trace incomplete: a trace write failed. The refusal receipt was saved.")
    if selected.invocation:
        lines.append(f"Lead invocation: {selected.invocation}")
    children = _workers(directory, selected)
    for call in selected.operations:
        workers = children.get(call.operation, [])
        if not call.job and not workers:
            continue
        label = f"job {call.job}" if call.job else "foreground"
        outcome = call.outcome + (f" (exit {call.exit})" if call.exit is not None else "")
        if call.late and call.exit is not None:
            outcome += "; receipt after stop"
        lines.append(f"  {label} operation={call.operation or UNKNOWN}: {outcome}")
        lines.extend(f"    {worker}" for worker in workers)
    lines.append("Only linked receipts shown. Missing receipts are unknown. Verify effects before continuing.")
    if earlier:
        lines.append("Earlier stops (select with --turn N):")
        lines.extend(f"  {s.turn if s.turn is not None else UNKNOWN}  {s.evidence['time']}  {s.evidence['signal']}"
                     for s in reversed(earlier))
    return "\n".join(lines)
