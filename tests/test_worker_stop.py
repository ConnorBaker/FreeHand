"""Run actual child CLIs with local scripted providers and a bounded, disposable write gate."""
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import subprocess
import sys
import threading

import pytest

from fakes import FakeResponses, call, say, meta
from freehand import session, stops
from freehand.runtime import workers
from freehand.runtime.agent import Agent, Cancelled
from freehand.runtime.processes import identity
from repl_driver import wait_until


pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux descendant tracking")
SRC = str(Path(__file__).resolve().parents[1] / "src")
LEAF = ("echo $$ > pid; touch ready; end=$((SECONDS+12)); "
        "while [[ ! -e gate && SECONDS -lt end ]]; do sleep .03; done; [[ ! -e gate ]] || touch late")


def cli(url):
    return [sys.executable, "-m", "freehand", "--api-base", url, "--model", "fake", "--json", "-p", "test"]


def stopped(work):
    proc = identity(int((work / "pid").read_text()))
    assert proc is None or proc.state in ("X", "Z")
    (work / "gate").touch()
    assert not (work / "late").exists()


@pytest.mark.parametrize("wrapper,sig", [("timeout 15", signal.SIGTERM), ("setsid", signal.SIGTERM),
                                         ("setsid", signal.SIGINT)])
def test_real_cli_reports_stop_and_contains_nested_bash(tmp_path, isolated_home, wrapper, sig):
    if not shutil.which(wrapper.split()[0]):
        pytest.skip("requires " + wrapper)
    cmd = f"{wrapper} bash -c {shlex.quote(LEAF)}; echo done"
    server = FakeResponses([[call("bash", 1, command=cmd)]])
    try:
        with subprocess.Popen(cli(server.url), stdout=subprocess.PIPE, stdin=subprocess.DEVNULL, cwd=tmp_path,
                              env=dict(os.environ, PYTHONPATH=SRC), start_new_session=True) as p:
            wait_until(lambda: (tmp_path / "ready").exists(), timeout=10, what="nested Bash")
            p.send_signal(sig)
            stdout, _ = p.communicate(timeout=6)
            assert p.returncode == 128 + sig
            events = [json.loads(line) for line in stdout.splitlines() if line.strip()]
            assert [e["status"] for e in events if e["type"] == "result"] == ["interrupted"]
            receipt = isolated_home / "supervision" / f"{events[0]['invocation']}.json"
            record = json.loads(receipt.read_text(encoding="utf-8"))
            assert record["status"] == "interrupted" and record["decision"] == "hold"
            assert record["worker_exit"] == record["cli_exit"] == 128 + sig
            assert record["run_usage"] == events[-1]["run_usage"] and record["run_usage"]["model_calls"] == 1
            stopped(tmp_path)
    finally:
        (tmp_path / "gate").touch()
        server.close()


@pytest.mark.parametrize("pause", [True, False])
def test_linked_worker_closes_own_shell_and_accounts_before_return(tmp_path, isolated_home, pause):
    (isolated_home / "agents").mkdir(parents=True)
    (isolated_home / "agents/reviewer.md").write_text("---\nname: reviewer\ndescription: Test\n---\nTest fixture")
    child = FakeResponses([[call("bash", 1, command=LEAF)]])
    cmd = shlex.join(["env", f"PYTHONPATH={SRC}", f"FREEHAND_HOME={isolated_home}",
                      *cli(child.url), "--agent", "reviewer"])
    lead = FakeResponses([[call("bash", 1, command=cmd, background=True, timeout_s=18)], [say("waiting")],
                          [call("update_goal", 2, status="complete")], [say("report")]])
    parent = session.create(tmp_path, interactive=True, overrides={"api_base": lead.url, "auth": "none"})
    a = Agent(parent)
    a.start()
    ready = threading.Event()
    a.observer = lambda kind, _: ready.set() if kind == "background_wait" else None
    outcomes = []

    def submit():
        try:
            outcomes.append(a.submit("test", goal="check")[0])
        except Cancelled:
            outcomes.append("cancelled")

    t = threading.Thread(target=submit)
    t.start()
    try:
        assert ready.wait(10)
        wait_until(lambda: (tmp_path / "ready").is_file(), timeout=10, what="named child command")
        kid, = [k for k in parent.parent.iterdir() if k != parent and k.is_dir()]
        key, leader, _ = a.background_jobs()[0]
        assert os.getsid(int((tmp_path / "pid").read_text())) != leader
        assert meta(kid)["parent_operation"] == a.recovery.operations[key]["id"]
        assert workers.usage(parent, a.meta, a.read_goal())["active"] == 1
        if pause:
            a.goal_command("pause", True, a.cancel)
        else:
            assert a.stop_background(key)
        t.join(6)
        assert outcomes == (["cancelled"] if pause else ["replied"])
        stopped(tmp_path)
        usage = workers.usage(parent, a.meta, a.read_goal())
        assert len(child.requests) == 1 and usage["active"] == 0 and usage["worker_tokens"] == 150
    finally:
        (tmp_path / "gate").touch()
        a.cancel()
        t.join(6)
        lead.close()
        child.close()


def test_forced_cleanup_and_unknown_worker_accounting(tmp_path, isolated_home):
    from freehand.runtime import processes

    with subprocess.Popen(["bash", "-c", "trap '' TERM; touch ready; exec sleep 8"], cwd=tmp_path,
                          start_new_session=True) as proc:
        wait_until(lambda: (tmp_path / "ready").exists(), what="TERM-ignoring leader")
        assert processes.terminate(proc, grace=0.05)
        assert proc.wait(timeout=3) == -signal.SIGKILL
    parent = session.create(tmp_path, interactive=True)
    kid = session.create(tmp_path, interactive=False)
    info = json.loads((kid / "session.json").read_text())
    (kid / "session.json").write_text(json.dumps(dict(info, parent_session=parent.name)))
    a = Agent(kid)
    a.meta.update(parent_operation="a" * 32, status="running")
    a.save_meta()
    assert workers.usage(parent, Agent(parent).meta)["unavailable"] == 1


@pytest.mark.parametrize("background,stage", [(False, "next"), (True, "next"), (True, "sibling"), (False, "launch")])
def test_worker_respects_handoff_while_a_command_drains(tmp_path, isolated_home, background, stage):
    from freehand.control import Controller

    (isolated_home / "agents").mkdir(parents=True)
    (isolated_home / "agents/reviewer.md").write_text("---\nname: reviewer\ndescription: Test\n---\nTest fixture")
    gate = "touch ready; until test -e release; do sleep .03; done; touch drained"
    later = call("bash", 2, command="touch forbidden")
    first = [call("bash", 1, command=gate, timeout_s=10)]
    child = FakeResponses({"next": [first, [later], [say("done")]], "sibling": [[*first, later], [say("done")]],
                           "launch": [[later], [say("done")]]}[stage])
    cmd = shlex.join(["env", f"PYTHONPATH={SRC}", f"FREEHAND_HOME={isolated_home}",
                      *cli(child.url), "--agent", "reviewer"])
    if stage == "launch":
        cmd = gate + "; " + cmd
    lead = FakeResponses([[call("bash", 1, command=cmd, background=background, timeout_s=18)], [say("waiting")]])
    parent = session.create(tmp_path, interactive=True, overrides={"api_base": lead.url, "auth": "none"})
    c = Controller(parent, tmp_path)
    ended = []
    try:
        c.send("run", goal="review")
        count = 2 if background else 1
        wait_until(lambda: (tmp_path / "ready").is_file() and len(lead.requests) == count, timeout=9, what="gate")
        t = threading.Thread(target=lambda: ended.append(c.handoff(5)))
        t.start()
        wait_until(lambda: c.agent._cancel.is_set(), timeout=4, what="admission cutoff")
        (tmp_path / "release").touch()
        t.join(9)
        assert ended == [True] and (tmp_path / "drained").exists()
        assert not (tmp_path / "forbidden").exists() and len(lead.requests) == count
        assert len(child.requests) == (0 if stage == "launch" else 1)
        usage = workers.usage(parent, c.agent.meta, c.agent.read_goal())
        assert usage["active"] == 0 and usage["worker_tokens"] == len(child.requests) * 150
        assert c.agent.read_goal()["status"] == "paused"
    finally:
        (tmp_path / "release").touch()
        c.interrupt()
        if c.worker:
            c.worker.join(6)
        c.closed = True
        lead.close()
        child.close()


def test_worker_permit_cannot_be_revived_by_the_next_turn(tmp_path, monkeypatch):
    root, kid, nested = [session.create(tmp_path, interactive=False) for _ in range(3)]
    (root / ".state").mkdir(exist_ok=True)
    env = {}
    first, next_turn = workers.Admission(root, {}), workers.Admission(root, {})
    try:
        first.export(env, "a" * 32)
        monkeypatch.setenv(workers.ADMISSION_ENV, env[workers.ADMISSION_ENV])
        child = workers.Admission(kid, {"parent_operation": "a" * 32})
        second = {}
        child.export(second, "b" * 32)
        assert second == env
        grandchild = workers.Admission(nested, {"parent_operation": "b" * 32})
        assert not child.closed() and not grandchild.closed()
        first.close()
        assert child.closed() and grandchild.closed()
        next_turn.export({}, "c" * 32)
        assert child.closed() and grandchild.closed()
        # An ordinary interactive session did not inherit this live parent/operation link.
        assert not workers.Admission(kid, {}).closed()
    finally:
        first.close()
        next_turn.close()


@pytest.mark.parametrize("mode", ["open", "send", "group", "enumeration"])
def test_cleanup_when_process_primitives_are_unavailable(tmp_path, monkeypatch, mode):
    import errno
    from freehand.runtime import processes

    def unavailable(*args):
        raise OSError(errno.ENOSYS, "not supported here")

    # The leader exits on TERM but its same-group child ignores it. Neither may write after stop.
    script = 'trap "" TERM; ' + LEAF
    cmd = f"bash -c {shlex.quote(script)} & wait"
    with subprocess.Popen(["bash", "-c", cmd], cwd=tmp_path, start_new_session=True) as proc:
        try:
            wait_until(lambda: (tmp_path / "ready").exists(), timeout=5, what="TERM-ignoring child")
            with monkeypatch.context() as patch:
                if mode == "group":
                    patch.setattr(processes, "identity", lambda pid: None)
                elif mode == "enumeration":
                    patch.setattr(processes, "snapshot", unavailable)
                else:
                    patch.setattr(os, "pidfd_open", unavailable if mode == "open" else
                                  lambda pid: os.open(os.devnull, os.O_RDONLY), raising=False)
                    patch.setattr(signal, "pidfd_send_signal", unavailable, raising=False)
                assert processes.terminate(proc, grace=0.05) == (mode in ("open", "send"))
            assert proc.wait(timeout=2) < 0
            pid = int((tmp_path / "pid").read_text())
            wait_until(lambda: not (p := identity(pid)) or p.state in ("X", "Z"), timeout=2, what="child stop")
            stopped(tmp_path)
        finally:
            (tmp_path / "gate").touch()


def test_denied_signal_or_changed_identity_never_falls_back_to_pid(monkeypatch):
    import errno
    from freehand.runtime import processes

    def fail(code):
        def send(*args):
            raise OSError(code, "unavailable")
        return send

    monkeypatch.setattr(os, "kill", lambda *args: pytest.fail("unexpected PID signal"))
    monkeypatch.setattr(os, "pidfd_open", lambda pid: os.open(os.devnull, os.O_RDONLY), raising=False)
    monkeypatch.setattr(signal, "pidfd_send_signal", fail(errno.EPERM), raising=False)
    current = processes.Identity(1, 2, 3, "R")
    monkeypatch.setattr(processes, "identity", lambda pid: current)
    assert not processes.send(123, 3, signal.SIGTERM)
    monkeypatch.setattr(signal, "pidfd_send_signal", fail(errno.ENOSYS))
    reads = iter([current, current._replace(start=4)])
    monkeypatch.setattr(processes, "identity", lambda pid: next(reads))
    assert processes.send(123, 3, signal.SIGTERM)
    assert not list(reads)


def test_no_group_signal_after_losing_the_leader_during_enumeration(monkeypatch):
    from types import SimpleNamespace
    from freehand.runtime import processes

    proc = SimpleNamespace(pid=123, poll=lambda: None)

    def lost(*args):
        proc.poll = lambda: -15
        raise OSError("enumeration failed")

    monkeypatch.setattr(processes, "identity", lambda pid: processes.Identity(1, pid, 3, "R"))
    monkeypatch.setattr(processes, "snapshot", lost)
    monkeypatch.setattr(processes, "send", lambda *args: True)
    monkeypatch.setattr(os, "getpgid", lambda pid: pid)
    monkeypatch.setattr(os, "killpg", lambda *args: pytest.fail("signalled a group after leader exit"))
    assert not processes.terminate(proc, grace=0)


@pytest.mark.parametrize("loss", ["launcher", "hangup"])
def test_worker_cancels_after_launcher_loss_or_terminal_hangup(tmp_path, isolated_home, loss):
    server = FakeResponses([[call("bash", 1, command=LEAF)], [say("must not continue")]])
    try:
        with subprocess.Popen(cli(server.url), stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=tmp_path,
                              env=dict(os.environ, PYTHONPATH=SRC), start_new_session=True) as p:
            wait_until(lambda: (tmp_path / "ready").exists(), timeout=10, what="worker started")
            if loss == "launcher":
                p.kill()
            else:
                os.killpg(p.pid, signal.SIGHUP)
            stdout, _ = p.communicate(timeout=8)
            assert p.returncode != 0 and len(server.requests) == 1
            stopped(tmp_path)
            events = [json.loads(line) for line in stdout.splitlines()]
            assert events[-1]["status"] == "interrupted"
            receipt = isolated_home / "supervision" / f"{events[0]['invocation']}.json"
            record = json.loads(receipt.read_text(encoding="utf-8"))
            assert record["status"] == "interrupted" and record["run_usage"]["model_calls"] == 1
            if loss == "launcher":
                assert record["decision"] == "pending" and record["worker_exit"] is None
            else:
                assert record["decision"] == "hold" and record["cli_exit"] == p.returncode == 128 + signal.SIGHUP
    finally:
        (tmp_path / "gate").touch()
        server.close()


@pytest.mark.parametrize("resumed", [False, True])
def test_held_lead_closes_dispatch_for_its_current_worker(tmp_path, isolated_home, resumed):
    # The current launcher can differ from the original owner recorded for lifetime accounting.
    gate = "touch ready; until test -e release; do sleep .03; done; touch drained"
    later = call("bash", 2, command="touch forbidden")
    child = FakeResponses([[call("bash", 1, command=gate, timeout_s=10), later], [say("unexpected")]])
    invocation = cli(child.url)
    if resumed:
        saved = session.create(tmp_path, interactive=False, overrides={"api_base": child.url, "auth": "none"})
        invocation = [sys.executable, "-m", "freehand", "--json", "--resume", saved.name, "-p", "test"]
    cmd = shlex.join(["env", f"PYTHONPATH={SRC}", f"FREEHAND_HOME={isolated_home}", *invocation])
    release = threading.Event()

    def refuse(_):
        release.wait(12)
        return [{**say(""), "content": [{"type": "refusal", "refusal": "declined"}]}]

    lead = FakeResponses([[call("bash", 1, command=cmd, background=True, timeout_s=18)], refuse])
    parent = session.create(tmp_path, interactive=True, overrides={"api_base": lead.url, "auth": "none"})
    a = Agent(parent)
    a.start()
    waiting = threading.Event()
    a.observer = lambda kind, _: waiting.set() if kind == "job_hold" else None
    results = []
    t = threading.Thread(target=lambda: results.append(a.submit("lead")))
    t.start()
    try:
        wait_until(lambda: (tmp_path / "ready").exists(), timeout=9, what="worker already in a foreground command")
        release.set()
        assert waiting.wait(5)
        (tmp_path / "release").touch()
        t.join(10)
        assert not t.is_alive() and results[0][0] == "stopped_refusal"
        assert (tmp_path / "drained").exists() and not (tmp_path / "forbidden").exists()
        assert len(lead.requests) == 2 and len(child.requests) == 1
        record, = (isolated_home / "supervision").glob("*.json")
        outcome = json.loads(record.read_bytes())
        assert outcome["status"] == "interrupted" and outcome["run_usage"]["model_calls"] == 1
        assert workers.usage(parent, a.meta)["sessions"] == int(not resumed)
        local = stops.report(parent)
        assert outcome["parent_operation"] in local and local.count(outcome["invocation"]) == 1
        assert "receipt after stop" in local and "interrupted; run model calls=1" in local
        assert "worker refusal" not in local and outcome["invocation"] not in stops.report(parent, support=True)
        assert Agent(parent).run() == 1 and len(lead.requests) == 2 and len(child.requests) == 1
    finally:
        release.set()
        (tmp_path / "release").touch()
        a.cancel()
        t.join(5)
        lead.close()
        child.close()
