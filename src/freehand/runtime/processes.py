"""Best-effort cleanup for live, owned Bash leaders. Never signal a PID from disk or use a command-line match."""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import NamedTuple


class Identity(NamedTuple):
    parent: int
    session: int
    start: int
    state: str


def identity(pid: int) -> Identity | None:
    # comm can contain whitespace and parentheses. Field 22 is starttime, in ticks since boot.
    try:
        fields = Path(f"/proc/{pid}/stat").read_bytes().rsplit(b") ", 1)[1].split()
        return Identity(int(fields[1]), int(fields[3]), int(fields[19]), fields[0].decode())
    except (OSError, IndexError, ValueError):
        return None


def snapshot(leader: int, start: int, known: dict[int, int]) -> dict[int, int]:
    # A named child starts Bash in another session. Walk ancestry before sending TERM, while it is still intact.
    table = {}
    for name in os.listdir("/proc"):
        if name.isdigit() and (item := identity(int(name))) and item.state not in ("X", "Z"):
            table[int(name)] = item
    # Never adopt a different session which happened to reuse a reaped leader's PID.
    same_session = leader not in table or table[leader].start == start
    members = {pid: p.start for pid, p in table.items()
               if p.start == known.get(pid) or (same_session and p.session == leader)}
    while True:
        children = {pid: p.start for pid, p in table.items() if p.parent in members and pid not in members}
        if not children:
            return members
        members.update(children)


def send(pid: int, start: int, sig: int) -> bool:
    handle = None
    try:
        if hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal"):
            handle = os.pidfd_open(pid)
        current = identity(pid)
        if current is None or current.start != start or current.state in ("X", "Z"):
            return True
        if handle is None:
            os.kill(pid, sig)
        else:
            signal.pidfd_send_signal(handle, sig)
        return True
    except ProcessLookupError:
        return True
    except OSError:
        return False
    finally:
        if handle is not None:
            os.close(handle)


def terminate(p: subprocess.Popen, grace: float = 0.45) -> bool:
    """Return whether the observed local tree stopped. No claims about external services or escaped daemons."""
    if p.poll() is not None:
        return False
    if sys.platform != "linux" or not (root := identity(p.pid)) or root.session != p.pid:
        # Group-only fallback cannot vouch for nested sessions.
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(p.pid, sig)
                p.wait(timeout=grace)
                break
            except subprocess.TimeoutExpired:
                continue
            except OSError:
                break
        return False
    if p.poll() is not None:
        return False
    known = {p.pid: root.start}
    verified = True
    for sig, duration in ((signal.SIGTERM, grace), (signal.SIGKILL, 0.25)):
        try:
            known = snapshot(p.pid, root.start, known)
        except OSError:
            verified = False
            try:
                os.killpg(p.pid, sig)
            except OSError:
                pass
        for pid, start in known.items():
            if not send(pid, start, sig):
                verified = False
        deadline = time.monotonic() + duration
        while known and time.monotonic() < deadline:
            known = {pid: start for pid, start in known.items() if (pstat := identity(pid))
                     and pstat.start == start and pstat.state not in ("X", "Z")}
            if known:
                time.sleep(0.015)
    # Some tools spawn their own cleanup commands in TERM handlers.
    try:
        return verified and not snapshot(p.pid, root.start, known)
    except OSError:
        return False
