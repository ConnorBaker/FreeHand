"""A planned controller transfer has one deadline for existing work and admits no new work."""
import json
import threading
import time

import pytest

from fakes import FakeResponses, call, say
from freehand import control, session
from freehand.runtime.agent import Agent
from repl_driver import wait_until


@pytest.fixture
def setup(tmp_path):
    server = FakeResponses([])
    session.save_setting("api_base", server.url)
    d = session.create(tmp_path, interactive=True)
    c = control.Controller(d, tmp_path)
    try:
        yield c, server
    finally:
        (tmp_path / "release").touch()
        c.interrupt()
        if c.worker:
            c.worker.join(5)
        server.close()


GATE = "touch active; until test -e release; do sleep .03; done; touch completed; echo success"


@pytest.mark.parametrize("background", [False, True])
def test_handoff_drains_without_dispatching_another_command_or_waking(tmp_path, setup, background):
    c, server = setup
    server.script = [[call("bash", 1, command=GATE, timeout_s=12, background=background),
                      *([] if background else [call("bash", 2, command="touch forbidden")])]]
    if background:
        server.script.append([say("Waiting")])
    calls = len(server.script)
    server.script.extend([[call("update_goal", 3, status="complete")], [say("done")]])
    assert c.handoff(0)
    with pytest.raises(ValueError):
        c.handoff(float("inf"))
    c.send("run", goal="check transfer")
    wait_until(lambda: (tmp_path / "active").exists() and len(server.requests) == calls, what="command")
    c.send("deferred", mode="queue")
    result = []
    t = threading.Thread(target=lambda: result.append(c.handoff(5)))
    t.start()
    wait_until(lambda: c.stopping, what="draining")
    with pytest.raises(control.ControlError, match="handoff"):
        c.send("too late")
    (tmp_path / "release").touch()
    t.join(7)
    assert result == [True] and not c.busy and not c.locked_elsewhere()
    assert (tmp_path / "completed").exists() and not (tmp_path / "forbidden").exists()
    assert len(server.requests) == calls and c.agent.read_goal()["status"] == "paused"
    assert "exit 0" in c.agent.job_command("/ps", "")
    b = Agent(c.dir)
    b.start()
    b.submit("/goal resume", goal="resume")
    sent = json.dumps(server.requests[calls]["input"])
    assert "t001_c1: exit 0" in sent and "previous run was stopped" in sent
    assert "deferred" not in sent and "too late" not in sent
    assert not b.recovery.path.exists()


@pytest.mark.parametrize("emergency", [True, False])
def test_deadline_or_emergency_stop_preempts_grace(tmp_path, setup, emergency):
    c, server = setup
    server.script = [[call("bash", 1, command=GATE, timeout_s=12)]]
    c.send("test", goal="bounded stop")
    wait_until(lambda: (tmp_path / "active").exists(), what="command")
    t0 = time.monotonic()
    result = []
    t = threading.Thread(target=lambda: result.append(c.handoff(9 if emergency else .25)))
    t.start()
    if emergency:
        wait_until(lambda: c.stopping, what="in handoff")
        c.interrupt()
    t.join(4)
    assert result == [True] and time.monotonic() - t0 < 4
    assert not (tmp_path / "completed").exists() and len(server.requests) == 1
    assert c.agent.read_goal()["status"] == "paused"
