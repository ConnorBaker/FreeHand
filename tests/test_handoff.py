"""A planned controller transfer has one deadline for existing work and admits no new work."""
import json
import threading
import time
from unittest.mock import Mock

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


def test_controller_does_not_restart_the_grace_period_after_notifying_listeners(setup, monkeypatch):
    c, _ = setup
    clock = Mock()
    clock.monotonic.side_effect = [100, 103]
    monkeypatch.setattr(control, "time", clock)
    worker = Mock()
    worker.is_alive.side_effect = [True, False, False]
    worker.join.side_effect = lambda _: setattr(c, "busy", False)
    c.worker, c.busy = worker, True
    try:
        assert c.handoff(5)
        worker.join.assert_called_once_with(2)
    finally:
        c.worker, c.busy = None, False


def test_repeated_handoff_can_only_shorten_a_drain(setup):
    c, _ = setup
    a = c.agent
    a.cancel(drain_until=100)
    a.cancel(drain_until=200)
    assert a._drain_until == 100
    a.cancel(drain_until=90)
    assert a._drain_until == 90
    a.cancel()
    a.cancel(drain_until=200)
    assert a._drain_until is None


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


@pytest.mark.parametrize("handoff", [False, True])
def test_stop_at_turn_end_returns_steering_and_deferred_input_once(setup, monkeypatch, handoff):
    c, server = setup
    monkeypatch.setattr(session, "auto_titles", lambda: True)
    held, release = threading.Event(), threading.Event()
    events = []

    def listen(event):
        events.append(event)
        if event["type"] == "turn_end":
            held.set()
            release.wait(8)

    server.script = [[say("first")], [say("second")]]
    c.listeners.append(listen)
    c.send("question")
    try:
        assert held.wait(6)
        image = b"\x89PNG\r\n\x1a\nsteer"
        assert c.send("old steer", [("look.png", image)]) == "queued"
        assert c.send("deferred", mode="queue") == "queued"
        if handoff:
            results = []
            t = threading.Thread(target=lambda: results.append(c.handoff(4)))
            t.start()
            wait_until(lambda: c.stopping, timeout=3, what="handoff cutoff")
        else:
            c.interrupt()
    finally:
        release.set()
    if handoff:
        t.join(7)
        assert results == [True]
    c.worker.join(6)
    returned, = [event for event in events if event["type"] == "returned"]
    assert returned["texts"] == ["old steer", "deferred"]
    assert returned["images"][0]["url"] == control.image_part(image)["image_url"]
    assert not c.agent.take_pending() and not c.queued and not c.waiting
    assert len(server.requests) == 1 and not c.titling
    monkeypatch.setattr(session, "auto_titles", lambda: False)
    c.send("unrelated")
    c.worker.join(6)
    assert len(server.requests) == 2 and "old steer" not in str(server.requests[1]["input"])


def test_idle_handoff_cancels_an_already_started_title_request(setup, monkeypatch):
    c, server = setup
    monkeypatch.setattr(session, "auto_titles", lambda: True)
    started, release = threading.Event(), threading.Event()

    def title(request):
        started.set()
        release.wait(8)
        return [say("too late")]

    server.script = [[say("answer")], title]
    c.send("question")
    try:
        assert started.wait(6)
        c.worker.join(5)
        assert not c.busy and c.handoff(0)
        assert not c._title_thread.is_alive()
        assert not json.loads((c.dir / "session.json").read_text()).get("title")
    finally:
        release.set()


def test_request_hold_returns_queued_and_steered_messages_without_waking(setup, tmp_path):
    c, server = setup
    server.script = [[call("bash", 1, command=GATE, background=True, timeout_s=14)],
                     [{**say(""), "content": [{"type": "refusal", "refusal": "declined"}]}]]
    events = []
    c.listeners.append(events.append)
    c.send("start")
    wait_until(lambda: any(e["type"] == "job_hold" for e in events), timeout=6, what="held job")
    assert c.state()["job_hold"] and not c.opening_history(True)["said"]
    assert not any(e["type"] == "turn_end" for e in c.opening_history(False)["history"])
    assert c.send("queued draft", mode="queue") == "queued"
    assert c.send("steered draft") == "queued"
    (tmp_path / "release").touch()
    c.worker.join(6)
    assert not c.busy and not c.agent.take_pending() and not c.deferred and not c.waiting
    returned, = [e["texts"] for e in events if e["type"] == "returned"]
    assert returned == ["queued draft", "steered draft"]
    assert len(server.requests) == 2 and (tmp_path / "completed").exists()
    assert c.agent.meta["status"] == "stopped_refusal" and not c.titling
    receipt, = [e for e in c.opening_history(True)["history"] if e["type"] == "turn_end"]
    assert receipt["status"] == "stopped_refusal" and receipt["summary"] and not c.state()["job_hold"]


def test_reconnect_while_recording_diagnostics_sees_each_refusal_once(setup, monkeypatch):
    from freehand import stops

    c, server = setup
    refusal = {**say(""), "content": [{"type": "refusal", "refusal": "declined"}]}
    server.script = [[refusal], [refusal]]
    c.send("first")
    c.worker.join(6)
    started, ready = threading.Event(), threading.Event()
    original = stops.snapshot

    def delayed(agent):
        started.set()
        ready.wait(8)
        return original(agent)

    monkeypatch.setattr(stops, "snapshot", delayed)
    c.send("independent")
    try:
        assert started.wait(6)
        for recent in (True, False):
            page = c.opening_history(recent)
            previous, = [e for e in page["history"] if e.get("support_draft")]
            assert previous["status"] == "stopped_refusal"
    finally:
        ready.set()
        c.worker.join(6)
    live, = [e for e in c.replay_after(page["seq"]) if e.get("support_draft")]
    assert live["status"] == "stopped_refusal" and not c.busy and len(server.requests) == 2
    assert len([e for e in c.opening_history(True)["history"] if e.get("support_draft")]) == 2
