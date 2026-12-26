"""A conversation stop is durable even when the provider rejected a turn without changing the transcript."""
import io
import json

import pytest
from rich.console import Console

from fake_providers import _Server
from fakes import FakeResponses, meta, say, send_json, transcript
from freehand import cli, control, session, suggestions, ui
from freehand.runtime import providers
from freehand.runtime.agent import Agent


@pytest.fixture
def saved(tmp_path):
    server = FakeResponses([[say("verified earlier work")], [say("not allowed")]])
    try:
        root = session.create(tmp_path, interactive=True, overrides={"api_base": server.url, "auth": "none"})
        writer = Agent(root)
        writer.start()
        assert writer.submit("initial request")[0] == "replied"
        yield writer, server
    finally:
        server.close()


def mark_stopped(agent):
    # Model a crash after persisting the stop but before any terminal journal entry, status or transcript change.
    agent.meta["conversation_stop"] = "misalignment_policy_violation"
    agent.save_meta()


def test_stale_client_goal_fork_and_bare_restart_cannot_relaunch_stopped_work(saved):
    writer, server = saved
    stale = Agent(writer.h)
    stale.start()
    before = transcript(writer.h)
    mark_stopped(writer)
    for root, client in ((writer.h, stale), (session.fork(writer.h), None)):
        if client is None:
            client = Agent(root)
            client.start()
        assert client.submit("unsubmitted")[0] == "stopped_refusal"
        assert client.submit("/goal test", goal="test")[0] == "stopped_refusal"
        assert not client.read_goal() and transcript(root) == before
        direct = Agent(root)
        direct.run()
        assert direct.meta["status"] == "stopped_refusal" and direct.meta["model_calls"] == 1
        assert transcript(root) == before
    with writer._session_lock():
        writer.prepare_history_change()
        writer.rewind_locked(0, 0)
    assert not transcript(writer.h) and writer.submit("after rewind")[0] == "stopped_refusal"
    assert len(server.requests) == 1


def test_bare_restart_is_not_a_different_request_after_ordinary_refusal(saved):
    agent, server = saved
    server.script[1] = [{**say(""), "content": [{"type": "refusal", "refusal": "declined"}]}]
    server.script.append([say("independent answer")])
    assert agent.submit("declined")[0] == "stopped_refusal"
    assert "conversation_stop" not in meta(agent.h)
    copy = Agent(session.fork(agent.h))
    assert copy.run() == 1 and len(server.requests) == 2
    reopened = Agent(agent.h)
    assert reopened.run() == 1 and len(server.requests) == 2
    assert reopened.submit("different question") == ("replied", "independent answer")
    assert len(server.requests) == 3


def test_stopped_windows_do_not_start_snapshots_titles_or_suggestions(saved, monkeypatch, tmp_path):
    writer, server = saved
    monkeypatch.setattr(control.Controller, "watch", lambda self: None)
    terminal = ui.Interactive(writer.h, tmp_path, console=Console(file=io.StringIO()))
    browser = control.Controller(writer.h, tmp_path)
    try:
        browser.suggestion_turn = "turn"
        browser.agent.cfg["next_question"] = True
        mark_stopped(writer)
        assert not terminal.send("not sent")
        with pytest.raises(control.ControlError, match="conversation"):
            browser.send("not sent")
        assert not (writer.h / "messages.json").exists()
        assert browser.suggest("turn")["status"] == "disabled"
        assert session.auto_title(writer.h) is None
        assert len(server.requests) == 1
    finally:
        browser.close()


@pytest.mark.parametrize("operation", ["title", "suggestion", "title-retry"])
def test_stop_arriving_during_auxiliary_request_preparation(saved, monkeypatch, operation):
    writer, server = saved
    sends = []

    def credentials(self, force_refresh=False):
        if operation != "title-retry":
            mark_stopped(writer)
        return None, "none"

    def send(self, agent, token, kind):
        sends.append(kind)
        raise providers.HTTPStatusError(503, "busy", None)

    monkeypatch.setattr(Agent, "credentials", credentials)
    monkeypatch.setattr(type(writer.provider), "send", send)
    monkeypatch.setattr(Agent, "_sleep", lambda self, seconds: mark_stopped(writer))
    if operation == "suggestion":
        import threading

        manager = suggestions.Suggestions(writer.state_dir / "suggestion.json", lambda data: None)
        manager.work("turn", writer.cfg.copy(), "public text", threading.Event())
    else:
        assert session.auto_title(writer.h) is None
    assert meta(writer.h)["conversation_stop"] == "misalignment_policy_violation"
    assert len(sends) == int(operation == "title-retry") and len(server.requests) == 1


@pytest.mark.parametrize("expired", [False, True])
def test_conversation_stop_survives_goal_and_headless_resume(tmp_path, isolated_home, capsys, monkeypatch, expired):
    def stop(handler, index, body):
        send_json(handler, 403, {"error": {"code": "misalignment_policy_violation", "message": "review needed"}})

    server = _Server(stop)
    try:
        root = session.create(tmp_path, interactive=True, overrides={"api_base": server.url, "auth": "none"})
        agent = Agent(root)
        agent.start()
        status, note = agent.submit("/goal verify", goal="verify")
        assert status == "stopped_refusal" and "different request" not in note
        goal = agent.read_goal()
        assert goal["status"] == "blocked" and "blocked" in agent.goal_status()
        assert agent.submit("/goal resume", goal="resume")[0] == "stopped_refusal"
        assert agent.read_goal() == goal
        state = meta(root)
        assert state["conversation_stop"] == "misalignment_policy_violation"
        if expired:
            monkeypatch.setattr(session, "credentials_problem", lambda cfg: "expired")
        assert cli.main(["--json", "--resume", root.name, "-p", "not sent"]) == 1
        events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
        assert [e["type"] for e in events] == ["session", "result"]
        result = events[-1]
        record = json.loads((isolated_home / "supervision" / f"{result['invocation']}.json").read_bytes())
        assert record["decision"] == "hold" and record["status"] == result["status"] == "stopped_refusal"
        assert record["run_usage"] == result["run_usage"] and not any(record["run_usage"].values())
        assert len(server.requests) == 1 and meta(root) == state
    finally:
        server.close()
