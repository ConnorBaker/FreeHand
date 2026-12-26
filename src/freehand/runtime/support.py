"""Local Support drafts. Only allowlisted provider evidence may enter a shareable file."""
from __future__ import annotations

import datetime
import os
import re
import tempfile
from pathlib import Path
from typing import Any

if __package__:
    from . import osutil, providers
else:  # standalone runtime
    import osutil
    import providers


SIGNALS = {
    "policy_flag": "The provider flagged a request for review.",
    "prompt_rejection": "The provider rejected the input; the reason was not established.",
    "content_filter": "The provider stopped the response with a content filter.",
    "refusal": "The provider declined the response.",
}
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


def evidence(event: dict, models: dict, policy_codes: set[str]) -> dict:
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
        "provider": choice("provider", providers.PROVIDERS), "model": choice("model", models),
        "surface": choice("surface", ("terminal", "web", "headless", "acp", "runtime")),
        "phase": choice("phase", ("request", "compaction", "cache_refresh")),
        "scope": choice("scope", ("request", "conversation")), "signal": choice("signal", SIGNALS),
        "code": choice("code", policy_codes | {"invalid_prompt"}),
        "transport": choice("transport", ("http", "websocket", "copilot-sdk")),
        "source": choice("source", ("http_error", "upgrade", "json", "sse", "stream", "sdk")),
        "status": status if type(status) is int and 100 <= status <= 599 else UNKNOWN,
        "request": providers.request_id({"x-request-id": raw.get("request_id")}) or UNKNOWN,
        "response": providers.response_id({"response_id": raw.get("response_id")}) or UNKNOWN,
        "version": _match(raw.get("version"), r"[0-9]{1,5}(?:\.[0-9]{1,5}){2}") or UNKNOWN,
        "build": _match(raw.get("src_hash"), "[0-9a-f]{64}") or UNKNOWN,
    }


def details(e: dict, *, flag: bool = False) -> str:
    scope = "individual request" if flag else f"{e['scope']} stop"
    return (f"{e['time']} (UTC) | {scope} | {e['signal']}\n"
            f"Freehand {e['version']} ({e['surface']}); provider={e['provider']}; model={e['model']}; "
            f"phase={e['phase']}\n"
            f"Transport: {e['transport']} / {e['source']}; HTTP status: {e['status']}; code: {e['code']}\n"
            f"Provider request ID: {e['request']}\nProvider response ID: {e['response']}")


def draft(e: dict, *, flag: bool = False) -> str:
    description = SIGNALS.get(e["signal"], "Freehand recorded a provider refusal. Details unavailable.")
    impact = "This concerns one request, not the final outcome of the turn." if flag else "The turn stopped."
    return ("Subject: Please review a possible false positive in Freehand\n\n"
            f"{description} {impact} Could you check whether this was expected?\n\n"
            f"{details(e, flag=flag)}\n\n"
            "This report includes diagnostic metadata only. No conversation or command output is attached.")


def path(root: Path, turn: int, *, local: bool = False, flag: int | None = None) -> Path:
    # Keep private operation and worker links out of the folder of shareable drafts.
    folder = root / "log" / "stops" if local else root / "support"
    if type(turn) is not int or turn < 0:
        raise ValueError("Invalid stop turn")
    if flag is not None:
        if type(flag) is not int or flag < 1 or local:
            raise ValueError("Invalid flag number")
        return folder / f"turn-{turn}-flag-{flag}.txt"
    return folder / f"turn-{turn}.txt"


def existing(root: Path, turn: int, *, local: bool = False) -> Path | None:
    try:
        dest = path(root, turn, local=local)
        if (not osutil.is_link(root) and not (local and osutil.is_link(root / "log"))
                and not osutil.is_link(dest.parent) and not osutil.is_link(dest) and dest.is_file()):
            return dest
    except (OSError, ValueError):
        pass
    return None


def save(root: Path, turn: int, text: str, *, local: bool = False, flag: int | None = None) -> Path:
    dest = path(root, turn, local=local, flag=flag)
    folder = dest.parent
    if osutil.is_link(root) or (local and osutil.is_link(root / "log")):
        raise OSError("Unsafe session directory")
    folder.mkdir(mode=0o700, exist_ok=True)
    if osutil.is_link(folder):
        raise OSError("Cannot safely create a new report")
    fd, tmp = tempfile.mkstemp(dir=folder, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text + "\n")
            f.flush()
            os.fsync(f.fileno())
        # A concurrent writer or a previously edited draft must not be overwritten.
        if os.name == "nt":
            os.rename(tmp, dest)
        else:
            os.link(tmp, dest)
    finally:
        Path(tmp).unlink(missing_ok=True)
    return dest
