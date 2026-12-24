"""A lossless record of what the model was sent and what came back, cheap enough to keep for every call.

The trace lives outside every directory the model reads or edits (trace_dir()): it holds the context the model
removed, so the model must not be able to look it up there. Two files:

    blobs.jsonl      every distinct JSON value once, keyed by the sha256 of its JSON: {"h": ..., "v": ...}
    requests.jsonl   per attempt to call the model, a request line and then its outcome:
        {"n": 7, "kind": "request", "ts": ..., "turn": 5, "frame": h, "key": "input", "keep": 41, "add": [h, ...],
         "items": 43, "sha": ..., "bytes": ...}
        {"n": 7, "kind": "response", "ts": ..., "ok": true, "latency_s": ..., "output": [h, ...], "usage": {...}}
        {"n": 8, "kind": "response", "ts": ..., "ok": false, "status": 429, "error": "<the whole error body>"}
                     per context edit, the hashes removed or added (one per occurrence), and the lists before and
                     after it (traces written before "before" was recorded do not have it):
        {"kind": "edit", "ts": ..., "turn": 9, "when": "mid-turn", "removed": [h, ...], "added": [h, ...],
         "before": [...], "after": [...]}
                     and notes about a request, such as a streamed reasoning summary:
        {"n": 7, "kind": "summary", "ts": ..., "text": "**Checking the tests** ..."}
        {"n": 7, "kind": "websocket", "ts": ..., "connection": "new", "handshake_s": 0.412}   (or "reused")
    A Claude request line may also carry "cache_points": [i, ...]: the items that were sent with a
    prompt-cache breakpoint on their last block. The items are stored unmarked, so a breakpoint that moves from call
    to call does not make an unchanged item look edited; body() puts the breakpoints back.

A request is its frame (everything but the item list: model, instructions, tools, settings) with the item list put
back under `key`; the list is the first `keep` items of the previous request's list followed by `add`. Retries and
the usual append-only growth therefore cost a few hashes per call, and the transcript's items are stored once however
often they are sent. `sha` is the sha256 of json.dumps(request), the bytes sent over HTTP, so rebuild() can be checked.

Nothing here is shown to the model; the record only grows (resumed sessions continue it).
"""
from __future__ import annotations

import hashlib
import json
import time
from collections import Counter
from pathlib import Path
from typing import Any, Iterable, Iterator

HOLE = "<items>"                                       # where the item list sits in a stored frame


def trace_dir(root: Path) -> Path:
    """Where the trace of a run rooted at *root* goes: beside it, never inside. A Freehand session
    ($FREEHAND_HOME/sessions/<id>) uses $FREEHAND_HOME/trace/<id>; anything else a hidden sibling, .<name>.trace."""
    root = Path(root)
    if root.parent.name == "sessions":
        return root.parent.parent / "trace" / root.name
    return root.parent / f".{root.name}.trace"


def _json(v: Any) -> str:
    return json.dumps(v, ensure_ascii=False, separators=(",", ":"))   # key order kept: a rebuilt request is exact


def _sha(text: str | bytes) -> str:
    return hashlib.sha256(text.encode("utf-8") if isinstance(text, str) else text).hexdigest()


def item_key(value: Any) -> str:
    """Reference an item by its recorded JSON representation, without writing a trace."""
    return _sha(_json(value))


def mark_cache_points(items: list[Any], points: list[int] | None) -> list[Any]:
    """*items* with a prompt-cache breakpoint on the last content block of each item in *points*; the items passed in
    are not changed."""
    if not points:
        return items
    out = list(items)
    for i in points:
        content = list(out[i]["content"])
        content[-1] = {**content[-1], "cache_control": {"type": "ephemeral"}}
        out[i] = {**out[i], "content": content}
    return out


class Trace:
    def __init__(self, directory: Path) -> None:
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.blobs, self.requests = self.dir / "blobs.jsonl", self.dir / "requests.jsonl"
        self.seen: set[str] = set()
        self.n, self.last = 0, []                       # the highest request number and latest item hashes
        self._offsets = {self.blobs: 0, self.requests: 0}
        self.sync()

    def sync(self) -> None:
        """Take up trace records appended by another writer before recording under the session lock."""
        for line in self._tail(self.blobs):
            # Do not mark a torn blob (or the next record glued to it by an older client) as stored.
            if (line.startswith(b'{"h":"') and line.endswith(b"}\n") and line.find(b'{"h":"', 6) < 0
                    and line[70:76] == b'","v":'):
                self.seen.add(line[6:70].decode("ascii", "replace"))
        for rec in _records(self._tail(self.requests)):
            if rec.get("kind") == "request":
                self.n = max(self.n, rec["n"])
                self.last[rec["keep"]:] = rec["add"]

    def _tail(self, path: Path) -> Iterator[bytes]:
        try:
            f = path.open("rb")
        except FileNotFoundError:
            return
        with f:
            f.seek(self._offsets[path])
            for line in f:
                if not line.endswith(b"\n"):          # an active writer may finish this line after we open the trace
                    self._offsets[path] = f.tell() - len(line)
                    return
                yield line
            self._offsets[path] = f.tell()

    def _append(self, path: Path, line: str) -> None:
        with path.open("ab+") as f:
            # Somebody else could have crashed since our last write. A reader never repairs the file.
            end = f.seek(0, 2)
            if end and end != self._offsets[path]:
                f.seek(end - 1)
                if f.read(1) != b"\n":
                    line = "\n" + line
                f.seek(0, 2)
            written = f.write(line.encode("utf-8"))
            f.flush()                                # tell() must see where the append actually landed
            end = f.tell()
            if end - written == self._offsets[path]:  # do not skip unread records from another writer
                self._offsets[path] = end

    def put(self, value: Any) -> str:
        text = _json(value)
        h = _sha(text)
        if h not in self.seen:
            self._append(self.blobs, f'{{"h":"{h}","v":{text}}}\n')
            self.seen.add(h)
        return h

    def request(self, body: dict[str, Any], key: str, turn: int, cache_points: list[int] | None = None) -> int:
        """Record a request about to be sent (its items unmarked, *cache_points* beside them); returns its number for
        response()."""
        hs = [self.put(it) for it in body.get(key) or []]
        keep = 0
        while keep < min(len(hs), len(self.last)) and hs[keep] == self.last[keep]:
            keep += 1
        sent = {**body, key: mark_cache_points(body.get(key) or [], cache_points)} if cache_points else body
        raw = json.dumps(sent).encode("utf-8")
        self.n += 1
        self._write({"n": self.n, "kind": "request", "ts": round(time.time(), 3), "turn": turn,
                     "frame": self.put({k: HOLE if k == key else v for k, v in body.items()}), "key": key,
                     "keep": keep, "add": hs[keep:], "items": len(hs), "sha": _sha(raw), "bytes": len(raw),
                     **({"cache_points": list(cache_points)} if cache_points else {})})
        self.last = hs
        return self.n

    def response(self, n: int, ok: bool, **fields: Any) -> None:
        if isinstance(fields.get("output"), list):
            fields["output"] = [self.put(it) for it in fields["output"]]
        self._write({"n": n, "kind": "response", "ts": round(time.time(), 3), "ok": ok, **fields})

    def note(self, n: int | None, kind: str, **fields: Any) -> None:
        """Something else about request n, e.g. a streamed reasoning summary ("summary", text=...)."""
        self._write({"n": n, "kind": kind, "ts": round(time.time(), 3), **fields})

    def edit(self, turn: int, when: str, old: list[dict[str, Any]], new: list[dict[str, Any]]) -> None:
        """A context edit: the items before it (`old`, without this turn's tail) and after it (`new`)."""
        def unmatched(hashes: list[str], other: list[str]) -> list[str]:
            remaining = Counter(other)
            result = []
            for h in hashes:
                if remaining[h]:
                    remaining[h] -= 1
                else:
                    result.append(h)
            return result

        before, after = [self.put(it) for it in old], [self.put(it) for it in new]
        self._write({"kind": "edit", "ts": round(time.time(), 3), "turn": turn, "when": when,
                     "removed": unmatched(before, after), "added": unmatched(after, before),
                     "before": before, "after": after})       # both lists: where in the context each change sits

    def _write(self, rec: dict[str, Any]) -> None:
        self._append(self.requests, _json(rec) + "\n")


# ---- reading ---------------------------------------------------------------------------------------------------- #
def _lines(path: Path) -> Iterator[dict[str, Any]]:
    try:
        f = open(path, "rb")
    except FileNotFoundError:
        return
    with f:
        yield from _records(f)


def _records(lines: Iterable[str | bytes]) -> Iterator[dict[str, Any]]:
    for line in lines:
        try:
            record = json.loads(line)
            if isinstance(record, dict):
                yield record
        except ValueError:                            # a line cut by a crash mid-write
            continue


class Reader:
    """Rebuilds what a run's model calls sent and received, and what its context edits did, from its trace dir."""

    def __init__(self, directory: Path) -> None:
        d = Path(directory)
        self.blobs = {rec["h"]: rec["v"] for rec in _lines(d / "blobs.jsonl")}
        self.requests: dict[int, dict[str, Any]] = {}
        self.responses: dict[int, list[dict[str, Any]]] = {}
        self.edits: list[dict[str, Any]] = []
        self.notes: list[dict[str, Any]] = []             # e.g. reasoning summaries
        last: list[str] = []
        for rec in _lines(d / "requests.jsonl"):
            if rec.get("kind") == "request":
                rec["list"] = last = last[:rec["keep"]] + rec["add"]
                self.requests[rec["n"]] = rec
            elif rec.get("kind") == "edit":
                # An edit and the following call can have the same millisecond timestamp. File order is definitive.
                rec["prior_request"] = next(reversed(self.requests), None)
                self.edits.append(rec)
            elif rec.get("kind") == "response":
                self.responses.setdefault(rec["n"], []).append(rec)
            else:
                self.notes.append(rec)

    def body(self, n: int) -> dict[str, Any]:
        """Request n exactly as it was sent."""
        rec = self.requests[n]
        frame = dict(self.blobs[rec["frame"]])
        frame[rec["key"]] = mark_cache_points([self.blobs[h] for h in rec["list"]], rec.get("cache_points"))
        return frame

    def check(self, n: int) -> bool:
        return _sha(json.dumps(self.body(n)).encode("utf-8")) == self.requests[n]["sha"]

    def output(self, n: int) -> list[Any] | None:
        for rec in self.responses.get(n, []):
            if rec.get("ok") and isinstance(rec.get("output"), list):
                return [self.blobs[h] for h in rec["output"]]
        return None
