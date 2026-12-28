"""Break Mistral 5 Flash replay loops in the outbound Chat history, never in the execution record."""
from __future__ import annotations

import json
import re
from typing import Any, NamedTuple


class Replay(NamedTuple):
    items: list[dict[str, Any]]
    collapsed: int = 0
    retained: int = 0
    withheld: int = 0


_EXIT = re.compile(r"\[exit (-?\d+)(?:, \d+\.\d+s)?\]")


class _Receipt(NamedTuple):
    arguments: str
    command: str
    result: tuple[str, str] | None


def _batch(items: list[dict[str, Any]], start: int) -> list[_Receipt] | None:
    """Only complete, ordered foreground bash receipts can stand in for one another."""
    calls = items[start].get("tool_calls")
    if not calls or start + len(calls) >= len(items):
        return None
    receipts = []
    ids, commands = set(), set()
    for n, call in enumerate(calls, 1):
        result = items[start + n]
        key = call.get("id")
        fn = call.get("function") or {}
        raw = fn.get("arguments")
        if (not isinstance(key, str) or not key or key in ids or call.get("type") != "function"
                or fn.get("name") != "bash" or not isinstance(raw, str)
                or result.get("role") != "tool" or result.get("tool_call_id") != key):
            return None
        try:
            args = json.loads(raw)
        except (ValueError, RecursionError):
            return None
        if (not isinstance(args, dict) or not isinstance(args.get("command"), str)
                or args.get("background", False) is not False or args["command"] in commands):
            return None
        output = result.get("content")
        if not isinstance(output, str):
            return None
        # Only the runtime's final duration is incidental. Exit-looking lines in stdout are data.
        body, _, footer = output.rpartition("\n")
        exit_code = _EXIT.fullmatch(footer)
        if not exit_code:
            return None
        ids.add(key)
        commands.add(args["command"])
        # Even identical clipped excerpts can point to different evidence.
        value = None if "; full output: " in body else (body, exit_code[1])
        receipts.append(_Receipt(raw, args["command"], value))
    return receipts


def _thinking(message: dict[str, Any]) -> str:
    content = message.get("content")
    if not isinstance(content, list):
        return ""
    chunks = []
    for part in content:
        if part.get("type") != "thinking":
            continue
        trace = part.get("thinking")
        if isinstance(trace, str):
            chunks.append(trace)
        elif isinstance(trace, list):
            for block in trace:
                if not isinstance(block, dict):
                    return ""
                if block.get("type") == "tool_reference":
                    continue
                if block.get("type") != "text" or not isinstance(block.get("text"), str):
                    return ""
                chunks.append(block["text"])
        else:
            return ""
    return "".join(chunks)


def _echo(before: dict[str, Any], after: dict[str, Any]) -> bool:
    """Ignore short plans. Sample across the whole trace so small insertions don't hide a long copy."""
    # Sample the longer trace: quoting a small part of a prior plan does not make it a copy.
    shorter, longer = sorted((_thinking(before), _thinking(after)), key=len)
    if len(shorter) < 1024:
        return False
    # Bound the number of searches even for very long reasoning. A shared prefix alone isn't enough.
    width = 128
    samples = min(16, len(longer) // width)
    starts = ((len(longer) - width) * i // (samples - 1) for i in range(samples))
    offset = hits = 0
    for start in starts:
        match = shorter.find(longer[start:start + width], offset)
        if match >= 0:
            # Match in order and only once: one shared fragment cannot account for an entire trace.
            offset = match + width
            hits += 1
    return hits * 4 >= samples * 3


def _echoes(items: list[dict[str, Any]], batches: dict[int, tuple[str, ...]], omit: set[int]) -> set[int]:
    # Compare neighbors before and after collapsing receipts. Two different lead-ins can become
    # adjacent when a redundant batch between them disappears from the outgoing request.
    echoes: set[int] = set()
    previous = retained = None
    end = 0
    for i, arguments in batches.items():
        if i != end:  # Not a continuous run of complete foreground batches.
            previous = retained = None
        neighbors = {previous}
        if i not in omit:
            neighbors.add(retained)
            retained = i
        for other in neighbors:
            if other is not None and batches[other] == arguments and _echo(items[other], items[i]):
                echoes.update((other, i))
        previous = i
        end = i + 1 + len(arguments)
    return echoes


def project(items: list[dict[str, Any]]) -> Replay:
    """Match nonconsecutive batches too, but never across a user, delivery, note, or unfinished exchange.

    Receipt counts require matching visible text. For copied thinking, even the latest copy can seed
    another repeat; only compare consecutive complete batches, regardless of the visible wording.
    """
    seen: dict[tuple[str, tuple[str, ...]], tuple[int, list[_Receipt]]] = {}
    last: dict[str, int] = {}
    counts: dict[int, int] = {}
    omit: set[int] = set()
    changed: dict[int, dict[str, Any]] = {}
    batches: dict[int, tuple[str, ...]] = {}
    collapsed = 0
    i = 0
    while i < len(items):
        msg = items[i]
        batch = _batch(items, i) if msg.get("role") == "assistant" else None
        if batch is None:
            seen.clear()
            last.clear()
            i += 1
            continue
        arguments = tuple(op.arguments for op in batch)
        batches[i] = arguments
        content = msg.get("content")
        if isinstance(content, str):
            text = content
        elif isinstance(content, list) and all(part.get("type") in ("thinking", "text") for part in content):
            text = "".join(part["text"] for part in content if part["type"] == "text")
        else:
            text = ""
        if text.strip():
            key = text, arguments
            if key in seen:
                old, previous = seen[key]
                keep = []
                for j, op in enumerate(previous):
                    # An intervening observation can have a different lead-in or belong to another batch.
                    if last[op.command] == old and op.result is not None and op.result == batch[j].result:
                        # Even identical, empty output can represent multiple writes. Count only observed pairs.
                        counts[i + 1 + j] = counts.pop(old + 1 + j, 1) + 1
                        omit.add(old + 1 + j)
                    else:
                        keep.append(items[old]["tool_calls"][j])
                if keep:
                    # Replaying the older thinking alone also reproduces the loop. Keep the actual operations
                    # and their changed results, not another copy of the assistant's lead-in.
                    changed[old] = {"role": "assistant", "content": "", "tool_calls": keep}
                else:
                    omit.add(old)
                    collapsed += 1
            seen[key] = i, batch
        for op in batch:
            last[op.command] = i
        i += 1 + len(batch)

    # Older matches may already be gone or reduced to calls with distinct results.
    echoes = _echoes(items, batches, omit).difference(omit, changed)
    if not omit and not changed and not echoes:
        return Replay(items)
    retained = len(changed)
    for index in echoes:
        message = items[index]
        visible = [part for part in message["content"] if part.get("type") != "thinking"]
        changed[index] = {**message, "content": visible or ""}
    for index, count in counts.items():
        receipt = items[index]
        note = f"\n[harness] {count} matching executions, including this one."
        changed[index] = {**receipt, "content": receipt["content"] + note}
    result = [changed.get(i, msg) for i, msg in enumerate(items) if i not in omit]
    return Replay(result, collapsed, retained, len(echoes))
