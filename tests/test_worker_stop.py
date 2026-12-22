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
from freehand import session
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
def test_real_cli_reports_stop_and_contains_nested_bash(tmp_path, wrapper, sig):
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
