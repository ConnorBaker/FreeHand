"""Controller interrupts, queued input and refusal receipts across browser reconnects."""
import json
import threading

import pytest

from fakes import FakeResponses, call, say
from freehand import control, export, session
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


def test_stop_keeps_a_provisional_transcript_edit(tmp_path, setup):
    c, server = setup
    replacement = [{"role": "user", "type": "message", "content": [{"type": "input_text", "text": "edited prefix"}]}]
    (tmp_path / "replacement").write_text(json.dumps(replacement))
    cmd = f'cp replacement "$FREEHAND_SESSION/transcript.json"; {GATE}'
    server.script = [[call("bash", 1, command=cmd, timeout_s=10)],
                     [say("done"), call("update_goal", 2, status="complete")]]
    c.send("test", goal="check edits")
    wait_until(lambda: (tmp_path / "active").exists(), what="command")
    c.interrupt()
    c.worker.join(8)
    assert not c.busy and len(server.requests) == 1 and c.agent.read_goal()["status"] == "paused"
    assert not (tmp_path / "completed").exists()
    b = Agent(c.dir)
    b.start()
    assert b.edited_pending and b.items[0] == replacement[0]
    assert "edited prefix" not in (b.state_dir / "transcript.last_good.json").read_text()
    b.submit("/goal resume", goal="resume")
    assert "edited prefix" in str(server.requests[1]["input"])


def test_stop_at_turn_end_returns_steering_and_deferred_input_once(setup, monkeypatch):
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
        c.interrupt()
    finally:
        release.set()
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


def test_reconnect_before_live_receipt_sees_each_refusal_once(setup, monkeypatch):
    c, server = setup
    refusal = {**say(""), "content": [{"type": "refusal", "refusal": "declined"}]}
    server.script = [[refusal], [refusal]]
    c.send("first")
    c.worker.join(6)
    started, ready = threading.Event(), threading.Event()
    emit = c.emit

    def delayed(event):
        if event["type"] == "turn_end":
            started.set()
            ready.wait(8)
        emit(event)

    monkeypatch.setattr(c, "emit", delayed)
    c.send("independent")
    try:
        assert started.wait(6)
        for recent in (True, False):
            page = c.opening_history(recent)
            previous, = [e for e in page["history"] if e["type"] == "turn_end"]
            assert previous["status"] == "stopped_refusal"
    finally:
        ready.set()
        c.worker.join(6)
    live, = [e for e in c.replay_after(page["seq"]) if e["type"] == "turn_end"]
    assert live["status"] == "stopped_refusal" and not c.busy and len(server.requests) == 2
    assert [e["status"] for e in c.opening_history(True)["history"] if e["type"] == "turn_end"] == [
        "stopped_refusal", "stopped_refusal"]


def test_replay_keeps_unpaired_refusals_from_other_turns(tmp_path):
    records = [{"kind": "refusal", "turn": 1},
               {"kind": "turn_end", "turn": 2, "status": "stopped_refusal", "summary": "second"},
               {"kind": "refusal", "turn": 3}]
    assert [e["summary"] for e in control.history(tmp_path, records)] == ["", "second", ""]


@pytest.mark.parametrize("code", [0, 17])
def test_missing_bash_recording_and_empty_output_are_distinct_live_and_on_replay(setup, code):
    c, server = setup
    events = []
    c.listeners.append(events.append)
    command = f"exit {code}"
    server.script = [[call("bash", 1, command=command), call("bash", 2, command=command)], [say("done")]]
    c.agent.post_bash_hook = lambda *_: c.agent.out_path(1).unlink(missing_ok=True)
    c.send("check both")
    c.worker.join(6)
    assert not c.busy and len(server.requests) == 2
    warning = f"exit {code}; recorded output unavailable"
    results = [i["output"] for i in server.requests[1]["input"] if i.get("type") == "function_call_output"]
    assert results[0] == f"[{warning}]" and results[1].startswith(f"[exit {code}, ")
    for entries in (events, control.history(c.dir)):
        missing, empty = [e for e in entries if e["type"] in ("tool_end", "tool")]
        assert missing["ok"] == empty["ok"] == (code == 0)
        assert missing["status"] == warning and empty["status"].endswith("s")
        assert missing["output_missing"] and not empty.get("output_missing")
        assert missing["output"] == empty["output"] == ""
    assert export.export_html(c.dir).count(warning) == 1
    assert session.export_markdown(c.dir).count(warning) == 1


def test_timeout_and_cleanup_survive_replay_with_an_unavailable_recording(tmp_path):
    records = [{"kind": "tool_call", "tool": "bash", "args": json.dumps({"command": "wait"})},
               {"kind": "tool_result", "tool": "bash", "exit_code": -15, "output": str(tmp_path),
                "killed": True, "cleanup_unverified": True, "duration_s": 2.0}]
    entry, = control.history(tmp_path, records)
    assert not entry["ok"] and not entry["output"]
    assert entry["status"] == ("exit -15; recorded output unavailable · killed after 2.0s timeout"
                               " · descendant cleanup unverified")


def test_replay_does_not_follow_a_replaced_bash_log(tmp_path):
    target, log = tmp_path / "other", tmp_path / "output"
    target.write_text("$ run\nother data\n")
    try:
        log.symlink_to(target)
    except OSError:
        pytest.skip("symlinks unavailable")
    records = [{"kind": "tool_call", "tool": "bash", "args": json.dumps({"command": "run"})},
               {"kind": "tool_result", "tool": "bash", "exit_code": 0, "output": str(log)}]
    entry, = control.history(tmp_path, records)
    assert entry["ok"] and entry["status"] == "exit 0; recorded output unavailable" and not entry["output"]
