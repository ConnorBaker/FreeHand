"""Local provider decisions, separate from billing, transport retries and task outcomes."""
from __future__ import annotations

import json
import os
import re
import threading
import time
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable

from freehand import session
from freehand.runtime import osutil, providers, workers
from freehand.runtime.agent import PRICING, sha


TERMINAL = ("exhausted", "not_retried", "stopped")
OUTCOMES = (*TERMINAL, "pending", "recovered", "interrupted", "unknown")
_EVENT = re.compile(rb'"kind"\s*:\s*"(?:provider_refusal|provider_flag|refusal|turn_end|interrupt)"')
_BOUNDARY = re.compile(rb'"kind"\s*:\s*"(?:user|model_call|finish|rewind)"')


def receipt(event: dict) -> dict | None:
    """Only the local correlation ID, counts and a fixed outcome may reach the conversation UI."""
    key, outcome = event.get("id"), event.get("outcome")
    flags, retries = event.get("flags"), event.get("retries")
    if (not isinstance(key, str) or not re.fullmatch("[0-9a-f]{32}", key) or outcome not in OUTCOMES
            or type(flags) is not int or type(retries) is not int or not 1 <= flags <= 101
            or not 0 <= retries <= 100 or flags - retries not in (0, 1)
            or (outcome in TERMINAL and flags != retries + 1)
            or (outcome == "not_retried" and retries) or (outcome == "stopped" and not retries)
            or (outcome == "recovered" and flags != retries)):
        return None
    return dict(id=key, flags=flags, retries=retries, outcome=outcome)


def _settle(row: dict, event: dict) -> None:
    """Missing snapshots: an interruption or stop is evidence; a later answer isn't."""
    kind = event.get("kind")
    if kind == "provider_refusal" and not receipt(event):
        return
    if event.get("turn") != row["turn"]:
        row["outcome"] = "unknown"
    elif kind == "interrupt":
        row["outcome"] = "interrupted"
    elif kind == "refusal" or (kind == "turn_end" and event.get("status") == "stopped_refusal"):
        # The terminal journal record establishes a refusal, not which retry limit applied.
        row["outcome"] = "stopped" if row["retries"] else "not_retried"
        row["flags"] = row["retries"] + 1
    elif (kind in ("turn_end", "finish", "rewind")
          or (kind == "user" and not event.get("queued") and not event.get("context_only"))
          or (kind == "provider_refusal" and event.get("id") != row["id"])):
        row["outcome"] = "unknown"


def collapse(directory: Path, events: Iterable[dict]) -> Iterable[dict]:
    """Update the entry at the first flag. The timeline buffers these entries before applying rewinds."""
    seen: dict[str, dict] = {}
    pending = None
    for event in events:
        if pending:
            _settle(pending, event)
            if pending["outcome"] != "pending":
                pending = None
        if event.get("kind") != "provider_refusal":
            yield event
            continue
        notice = receipt(event)
        if not notice:
            continue
        key = notice["id"]
        row = seen.get(key)
        if row is None:
            seen[key] = row = dict(kind="provider_refusal", ts=event.get("ts"), turn=event.get("turn"), **notice)
            yield row
        elif row["outcome"] == "pending":
            row.update(notice)
        pending = row if row["outcome"] == "pending" else None
    if pending and not workers._holds_session_lock(directory / ".state"):
        pending["outcome"] = "unknown"


def _model(name: Any) -> str:
    if isinstance(name, str) and (name in PRICING or re.fullmatch("custom-[0-9a-f]{12}", name)):
        return name
    return "unknown"


class _Index:
    """One sanitized snapshot per call; revisit only appended lines, never cache prompts or command outputs."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.stamp: os.stat_result | None = None
        self.offset = 0
        self.calls: dict[str | int, dict] = {}
        self.stops: set[int] = set()
        self.pending: dict | None = None

    def add(self, e: dict) -> None:
        turn, kind, ts = e.get("turn"), e.get("kind"), e.get("ts")
        if type(turn) is not int or turn < 0 or type(ts) not in (int, float) or not 0 < ts < 10**12:
            return
        if self.pending:
            _settle(self.pending, e)
            if self.pending["outcome"] in TERMINAL:
                self.stops.add(self.pending["turn"])
            if self.pending["outcome"] != "pending":
                self.pending = None
        if kind == "provider_refusal" and (notice := receipt(e)):
            key = notice["id"]
            if key not in self.calls:
                provider, route = e.get("provider"), e.get("route")
                if not isinstance(provider, str) or provider not in providers.PROVIDERS:
                    provider = None
                if not isinstance(route, str) or not re.fullmatch("[a-f0-9]{64}", route):
                    route = None
                self.calls[key] = dict(ts=ts, turn=turn, model=_model(e.get("model")), provider=provider,
                                       route=route, plan=e.get("plan") is True, outcome="pending")
            row = self.calls[key]
            if row["outcome"] == "pending":
                row.update(notice)
                self.pending = row if row["outcome"] == "pending" else None
                if row["outcome"] in TERMINAL:
                    self.stops.add(turn)
        elif turn and turn not in self.stops:
            flag = kind == "provider_flag" and not e.get("incident")
            stop = kind == "refusal" or (kind == "turn_end" and e.get("status") == "stopped_refusal")
            if flag or stop:
                # Older flags prove a decision but not a dispatch. The classifier and turn_end are one stop.
                row = self.calls.setdefault(turn, dict(ts=ts, turn=turn, flags=0, retries=None, model="unknown",
                                                       outcome="unknown"))
                if flag or row["outcome"] != "legacy":
                    row["flags"] += 1
                if stop:
                    row["outcome"] = "legacy"
                evidence = e.get("provider_stop") or e.get("provider_flag")
                if isinstance(evidence, dict) and row["model"] == "unknown":
                    row["model"] = _model(evidence.get("model"))

    def read(self, path: Path, start: int, stamp: os.stat_result) -> list[dict]:
        with self.lock:
            prev = self.stamp
            if not prev or not os.path.samestat(prev, stamp) or prev.st_size >= stamp.st_size:
                if (prev and os.path.samestat(prev, stamp) and prev.st_size == stamp.st_size
                        and prev.st_mtime_ns == stamp.st_mtime_ns and prev.st_ctime_ns == stamp.st_ctime_ns):
                    return self.snapshot()
                self.calls.clear()
                self.stops.clear()
                self.pending = None
                self.offset = start
            self.stamp = None
            with path.open("rb") as f:
                f.seek(self.offset)
                # Read up to the captured end; an unfinished line may be completed on the next visit.
                while (left := stamp.st_size - f.tell()) > 0:
                    line = f.readline(min(left, 65536))
                    if not line:
                        break
                    if not line.endswith(b"\n"):
                        while line and not line.endswith(b"\n"):
                            line = f.readline(min(stamp.st_size - f.tell(), 65536))
                        if not line:
                            break
                    elif _EVENT.search(line, 0, 160) or (self.pending and _BOUNDARY.search(line, 0, 160)):
                        try:
                            e = json.loads(line)
                        except (ValueError, RecursionError):
                            e = None
                        if isinstance(e, dict):
                            self.add(e)
                    self.offset = f.tell()
            self.stamp = stamp
            return self.snapshot()

    def snapshot(self) -> list[dict]:
        return [row.copy() for key, row in self.calls.items() if key not in self.stops]


@lru_cache(maxsize=4096)
def _index(path: Path, start: int) -> _Index:
    return _Index()


def _service(row: dict, config: dict, default: str) -> str:
    from freehand import ui
    route = row.get("route")
    if not route:
        return default
    provider = row["provider"]
    if provider == providers.COPILOT:
        return "GitHub Copilot"
    if row["plan"]:
        return "ChatGPT plan"
    for cfg in (config, *session.SERVICES.values()):
        if (cfg.get("provider", providers.RESPONSES) == provider
                and sha(str(cfg.get("api_base") or "").rstrip("/").encode()) == route):
            return ui.service_text(cfg, "api_key")
    return "Other service"


def records(directory: Path, *, info: dict | None = None, config: dict | None = None,
            service: str = "", busy: bool | None = None, seen: set | None = None) -> list[dict]:
    """Work performed here, including rewound calls but not activity copied from the source of a fork."""
    path = directory / "log" / "journal.jsonl"
    try:
        if any(osutil.is_link(p) for p in (directory, path.parent, path)) or not path.is_file():
            return []
        if info is None:
            info = workers._read(directory / "session.json")
        start = info.get("fork_journal_position", 0)
        stamp = path.stat()
        if type(start) is not int or not 0 <= start < stamp.st_size:
            return []
        rows = _index(path, start).read(path, start, stamp)
    except OSError:
        return []
    result = []
    lineage = None
    for row in rows:
        if seen is not None:
            # Older forks copied the runtime session ID as well as the journal, but not a byte boundary.
            if "id" not in row and lineage is None:
                meta = info.get("meta") or workers._read(directory / ".state/meta.json")
                origin = meta.get("session_id")
                lineage = origin if isinstance(origin, str) and origin else directory.name
            key = row.get("id") or (lineage, row["turn"], row["ts"])
            if key in seen:
                continue
            seen.add(key)
        outcome = row["outcome"]
        if outcome == "pending":
            if busy is None:
                busy = workers._holds_session_lock(directory / ".state")
            if not busy or row is not rows[-1]:
                outcome = "unknown"
        item = dict(ts=row["ts"], flags=row["flags"], retries=row["retries"], outcome=outcome,
                    model=row["model"], worker=bool(info.get("parent_session")))
        if config is not None:
            item["service"] = _service(row, config, service)
        result.append(item)
    return result


def collect(days: float) -> list[dict]:
    now = time.time()
    since = now - days * 86400
    result = []
    seen = set()
    for d in session.sessions_dir().glob("*"):
        if not osutil.is_link(d) and (d / "session.json").is_file():
            result.extend(r for r in records(d, seen=seen) if since <= r["ts"] <= now)
    return result


def summary(rows: list[dict]) -> list[str]:
    counts = Counter(row["outcome"] for row in rows)
    flags = sum(row["flags"] for row in rows)
    known = [row for row in rows if row["retries"] is not None]
    retries = sum(row["retries"] for row in known)
    retried = sum(row["retries"] > 0 for row in known)
    recovered = counts["recovered"]
    stops = sum(counts[k] for k in TERMINAL)
    after_retry = sum(row["retries"] > 0 and row["outcome"] in TERMINAL for row in known)

    def rate(total: int) -> str:
        return f"{100 * recovered / total:.1f}% ({recovered}/{total})" if total else "N/A"

    def count(n: int, what: str) -> str:
        return f"{n} {what}{'' if n == 1 else 's'}"

    decisions = "1 flag/refusal" if flags == 1 else f"{flags} flags/refusals"
    attempts = f"{count(retries, 'retry attempt')} on {count(retried, 'call')}" if known else "Retry attempts N/A"
    lines = [f"{count(len(rows), 'affected call')} · {decisions} · {attempts}",
             f"Recovered {recovered} · terminal refusals {stops + counts['legacy']} · exhausted {counts['exhausted']}"
             f" · ineligible {counts['not_retried']}",
             f"Retry recovery: {rate(recovered + after_retry)} · overall recovery: {rate(recovered + stops)}"]
    extras = [("stopped", "other stops after retry"), ("interrupted", "interrupted"), ("unknown", "unknown"),
              ("pending", "in progress"), ("legacy", "older stops without retry history")]
    if other := [f"{label.capitalize()}: {counts[k]}" for k, label in extras if counts[k]]:
        lines.append(" · ".join(other))
    return lines


def report(rows: list[dict], by_model: bool) -> Iterable[str]:
    if not rows:
        yield "No provider flags or refusals recorded in this period."
        return
    yield from summary(rows)
    for worker, label in ((False, "Lead"), (True, "Workers")):
        group = [r for r in rows if r["worker"] == worker]
        if group:
            yield label
            yield from ("  " + line for line in summary(group))
    if by_model:
        models = defaultdict(list)
        for row in rows:
            models[row["model"]].append(row)
        for model, group in sorted(models.items()):
            yield f"Model: {model}"
            yield from ("  " + line for line in summary(group))
    yield "Rates exclude interrupted, pending, unknown and older records. Recovery is by call, not by task."
