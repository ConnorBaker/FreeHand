"""Between-turn writes must own the session, including its accounting and pending tool batch."""
import io
import json

import pytest
from rich.console import Console

from fakes import FakeResponses, call, make_session, meta, say, transcript
from freehand import control, session, ui
from freehand.runtime.agent import Agent, SessionBusy
from freehand.snapshots import SnapshotConflict
from test_recovery import crash, start


@pytest.fixture
def conversation(tmp_path, monkeypatch):
    # Exercise the window before the browser's watcher has noticed another process's turn, deterministically.
    monkeypatch.setattr(control.Controller, "watch", lambda self: None)
    server = FakeResponses([[say("one")], [say("two")], [say("not allowed")]])
    try:
        h = make_session(tmp_path, server.url, auth="none", max_cost_usd=0.008, gateway={"api_base": server.url})
        writer = start(h)
        assert writer.submit("first question")[0] == "replied"
        yield writer, server
    finally:
        server.close()


def terminal(writer, monkeypatch):
    app = ui.Interactive(writer.h, writer.h.parent / "work", console=Console(file=io.StringIO(), width=160))
    monkeypatch.setattr(app, "select", lambda *args, **kw: 0)
    return app


@pytest.mark.parametrize("interface", ["browser", "terminal"])
def test_rewind_retains_spending_by_another_client(conversation, monkeypatch, interface):
    writer, server = conversation
    h = writer.h
    if interface == "terminal":
        app = terminal(writer, monkeypatch)
    else:
        c = control.Controller(h, h.parent / "work")
    assert writer.submit("second question")[0] == "replied"
    before = meta(h)
    assert before["cost_usd"] > 0.008
    if interface == "terminal":
        app.rewind()
    else:
        assert c.rewind(0, "conversation")["conversation"]
    assert not transcript(h)
    assert meta(h)["model_calls"] == 2 and meta(h)["cost_usd"] == before["cost_usd"]
    assert start(h).submit("over budget")[0] == "stopped_max_cost"
    assert len(server.requests) == 2


@pytest.mark.skipif(session.fcntl is None, reason="requires session locking")
def test_busy_rewind_cannot_write_or_restore_files(conversation, monkeypatch):
    writer, _ = conversation
    h = writer.h
    app = terminal(writer, monkeypatch)
    c = control.Controller(h, h.parent / "work")
    before = transcript(h), meta(h), c.messages()
    with writer._session_lock():
        with pytest.raises(control.ControlError, match="another|working"):
            c.rewind(0, "both")
        app.rewind()
    assert (transcript(h), meta(h), c.messages()) == before
    assert "Cannot rewind" in app.c.file.getvalue()


def test_rewind_reconciles_before_cut_without_replaying_or_forgetting_receipt(conversation):
    writer, server = conversation
    h = writer.h
    server.script[1] = [call("bash", 1, command="echo once >> effects; echo private-output; exit 19")]
    crash(h, "journal")
    c = control.Controller(h, h.parent / "work")
    assert c.rewind(1, "conversation")["conversation"]
    assert len(server.requests) == 2 and meta(h)["model_calls"] == 2
    receipt = json.loads((h / ".state/recovery.json").read_text())
    assert not receipt["batch"] and receipt["operations"]["t002_c1"]["exit_code"] == 19
    a = start(h)
    assert a.read_goal()["tokens_used"] == 151
    a.cfg["max_cost_usd"] = None
    assert a.submit("ordinary")[0] == "replied"
    assert "private-output" not in str(server.requests[-1]) and "call_bash_1" not in str(transcript(h))
    assert "t002_c1: exit 19" in start(h).goal_status()
    assert (h.parent / "work/effects").read_text() == "once\n"


def test_rewind_revalidates_after_unlocked_confirmation(conversation, monkeypatch):
    writer, _ = conversation
    app = terminal(writer, monkeypatch)
    app.save_messages([{"time": 1, "text": "first question", "items": 0, "commit": "one"}])
    monkeypatch.setattr(app.snaps, "has_checkpoint", lambda _: True)
    monkeypatch.setattr(app.snaps, "changes_since", lambda _: [("M", "file")])

    def restore(commit, **kwargs):
        if kwargs.get("force"):
            pytest.fail("restored a stale selection")
        if session.fcntl is not None:
            with pytest.raises(SessionBusy):
                writer.submit("cannot interleave")
        raise SnapshotConflict(["file"])

    def confirm(exc):
        assert writer.submit("newer message")[0] == "replied"
        return True

    monkeypatch.setattr(app.snaps, "restore_to", restore)
    monkeypatch.setattr(app, "overwrite_ok", confirm)
    app.rewind()
    assert "newer message" in str(transcript(writer.h)) and meta(writer.h)["model_calls"] == 2
    assert "Cannot rewind" in app.c.file.getvalue()


@pytest.mark.skipif(session.fcntl is None, reason="requires session locking")
def test_managed_rewind_holds_both_locks_through_message_commit(tmp_path, monkeypatch):
    monkeypatch.setattr(control.Controller, "watch", lambda self: None)
    h = session.create(tmp_path, interactive=True, overrides={"auth": "none"})
    c = control.Controller(h, tmp_path)
    c.agent.items = [c.agent.provider.user([{"type": "input_text", "text": "pick me"}])]
    c.agent.journal("user", text="pick me")
    c.agent.save_transcript()
    c.agent.save_meta()
    save = c.save_messages

    def interleave(records):
        with pytest.raises(SessionBusy):
            Agent(h).add_user_context("not shared")
        with pytest.raises(RuntimeError, match="checkpoint"), session.checkpointing(h):
            pytest.fail("checkpoint unlocked")
        save(records)

    monkeypatch.setattr(c, "save_messages", interleave)
    with session.checkpointing(h), pytest.raises(control.ControlError, match="checkpoint"):
        c.rewind(0, "conversation")
    assert c.rewind(0, "conversation")["text"] == "pick me"


@pytest.mark.parametrize("edit", ["provisional", "invalid", "deleted"])
def test_rewind_cannot_promote_or_discard_an_unresolved_edit(conversation, edit):
    writer, _ = conversation
    h = writer.h
    c = control.Controller(h, h.parent / "work")
    path = h / "transcript.json"
    good = h / ".state/transcript.last_good.json"
    original, counters = good.read_bytes(), meta(h)
    if edit == "deleted":
        path.unlink()
    else:
        path.write_text(json.dumps([*transcript(h), say("edit")]) if edit == "provisional" else "{")
    before = path.read_bytes() if path.exists() else None
    with pytest.raises(control.ControlError, match="transcript"):
        c.rewind(0, "conversation")
    assert (path.read_bytes() if path.exists() else None) == before
    assert good.read_bytes() == original and meta(h) == counters
