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


@pytest.mark.parametrize("background,drain", [(False, True), (True, True), (False, False)])
def test_stop_keeps_a_provisional_transcript_edit(tmp_path, setup, background, drain):
    c, server = setup
    replacement = [{"role": "user", "type": "message", "content": [{"type": "input_text", "text": "edited prefix"}]}]
    (tmp_path / "replacement").write_text(json.dumps(replacement))
    edit = 'cp replacement "$FREEHAND_SESSION/transcript.json"'
    cmd = f"{GATE}; {edit}" if drain else f"{edit}; {GATE}"
    server.script = [[call("bash", 1, command=cmd, timeout_s=10, background=background)]]
    if background:
        server.script.append([say("waiting")])
    n = len(server.script)
    server.script.append([say("done"), call("update_goal", 2, status="complete")])
    c.send("test", goal="check edits")
    wait_until(lambda: (tmp_path / "active").exists() and len(server.requests) == n, what="command")
    if drain:
        results = []
        t = threading.Thread(target=lambda: results.append(c.handoff(5)))
        t.start()
        wait_until(lambda: c.agent._cancel.is_set(), what="handoff cutoff")
        (tmp_path / "release").touch()
        t.join(8)
        assert results == [True]
    else:
        c.interrupt()
        c.worker.join(8)
    assert not c.busy and len(server.requests) == n
    b = Agent(c.dir)
    b.start()
    assert b.edited_pending and b.items[0] == replacement[0]
    assert "edited prefix" not in (b.state_dir / "transcript.last_good.json").read_text()
    b.submit("/goal resume", goal="resume")
    assert "edited prefix" in str(server.requests[n]["input"])
    if drain:
        assert "t001_c1: exit 0" in str(server.requests[n]["input"])
