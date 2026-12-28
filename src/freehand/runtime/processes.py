"""Best-effort cleanup for live, owned Bash leaders. Never signal a PID from disk or use a command-line match."""
from __future__ import annotations

import errno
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
    def current() -> bool:
        item = identity(pid)
        return item is not None and item.start == start and item.state not in ("X", "Z")

    try:
        if hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal"):
            try:
                handle = os.pidfd_open(pid)
                try:
                    if current():
                        signal.pidfd_send_signal(handle, sig)
                finally:
                    os.close(handle)
                return True
            except OSError as exc:
                # Python can expose newer syscalls than the kernel supports. Never bypass a denial.
                if exc.errno not in (errno.ENOSYS, errno.ENOTSUP):
                    raise
        if current():  # revalidate even if the pidfd send failed after the first identity check
            os.kill(pid, sig)
        return True
    except ProcessLookupError:
        return True
    except OSError:
        return False


def _kill_group(p: subprocess.Popen) -> None:
    # With no reliable enumeration, waiting after TERM can lose the leader while other group members
    # survive. Stop the original group in one step rather than signal a potentially reused ID later.
    try:
        if os.getpgid(p.pid) == p.pid and p.poll() is None:
            os.killpg(p.pid, signal.SIGKILL)
    except OSError:
        pass


def terminate(p: subprocess.Popen, grace: float = 0.45) -> bool:
    """Return whether the observed local tree stopped. No claims about external services or escaped daemons."""
    if p.poll() is not None:
        return False
    if sys.platform != "linux" or not (root := identity(p.pid)) or root.session != p.pid:
        _kill_group(p)
        return False  # no accounting for separate sessions on the group-only path
    if p.poll() is not None:
        return False
    known = {p.pid: root.start}
    verified = True
    for sig, duration in ((signal.SIGTERM, grace), (signal.SIGKILL, 0.25), (signal.SIGKILL, 0.25)):
        # A shell can fork between the first KILL snapshot and delivery. Recheck its session once more,
        # always using start times (never signal a group whose leader may have gone away).
        try:
            known = snapshot(p.pid, root.start, known)
        except OSError:
            _kill_group(p)
            return False
        if not known:
            return verified
        for pid, start in known.items():
            if not send(pid, start, sig):
                verified = False
        deadline = time.monotonic() + duration
        while known and time.monotonic() < deadline:
            known = {pid: start for pid, start in known.items() if (pstat := identity(pid))
                     and pstat.start == start and pstat.state not in ("X", "Z")}
            if known:
                time.sleep(0.015)
    try:
        return verified and not snapshot(p.pid, root.start, known)
    except OSError:
        return False
