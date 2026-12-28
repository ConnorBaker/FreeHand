"""Between-turn writes must own the session, including its accounting and pending tool batch."""
import io
import json
import os

import pytest
from rich.console import Console

from fakes import FakeResponses, call, make_session, meta, say, transcript
from freehand import cli, connections, control, session, ui
from freehand.runtime.agent import Agent, SessionBusy, SessionChanged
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


@pytest.mark.skipif(not session.osutil.can_lock(), reason="requires session locking")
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
        if session.osutil.can_lock():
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


@pytest.mark.skipif(not session.osutil.can_lock(), reason="requires session locking")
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


@pytest.mark.parametrize("interface", ["terminal", "browser"])
def test_cross_api_switch_keeps_newer_usage_and_history(conversation, monkeypatch, interface):
    writer, server = conversation
    h = writer.h
    if interface == "terminal":
        app = terminal(writer, monkeypatch)
        monkeypatch.setattr(app, "models", lambda: ["gemini-example"])
    else:
        c = control.Controller(h, h.parent / "work")
    assert writer.submit("second question")[0] == "replied"
    before = meta(h)
    if interface == "terminal":
        app.command("/model gemini-example")
    else:
        c.configure("model", "gemini-example")
    assert meta(h)["model_calls"] == 2 and meta(h)["cost_usd"] == before["cost_usd"]
    assert "second question" in str(transcript(h))
    fresh = start(h)
    assert fresh.provider.name == "openai-chat" and fresh.cfg["model"] == "gemini-example"
    assert fresh.submit("over budget")[0] == "stopped_max_cost"
    assert len(server.requests) == 2


def test_switch_recovers_native_batch_before_conversion(conversation):
    writer, server = conversation
    h = writer.h
    server.script[1] = [call("bash", 1, command="echo once >> effects; echo proof; exit 19")]
    crash(h, "journal")
    target = {"model": "gemini-example", "provider": "openai-chat", "connection_id": "other"}
    assert connections.move_session(writer, target, ["gateway"])
    a = start(h)
    assert a.cfg["connection_id"] == "other" and not a.cfg.get("gateway")
    a.add_user_context("local note")
    assert a.provider.name == "openai-chat" and not a.provider.open_calls(a.items)
    output, = [item for item in a.items if item.get("role") == "tool"]
    assert "proof" in output["content"] and "exit 19" in output["content"]
    assert a.read_goal()["tokens_used"] == 151 and "t002_c1: exit 19" in a.goal_status()
    assert len(server.requests) == 2 and (h.parent / "work/effects").read_text() == "once\n"


def history_files(h):
    return {name: (h / name).read_bytes() for name in ("config.json", "transcript.json", "log/journal.jsonl",
                                                       ".state/meta.json", ".state/transcript.last_good.json")}


@pytest.mark.skipif(not session.osutil.can_lock(), reason="requires session locking")
def test_switch_is_exclusive_including_config_commit(conversation, monkeypatch):
    writer, server = conversation
    h = writer.h
    c = control.Controller(h, h.parent / "work")
    app = terminal(writer, monkeypatch)
    monkeypatch.setattr(app, "models", lambda: ["gemini-example"])
    before = history_files(h)
    changes = {"model": "gemini-example", "provider": "openai-chat", "connection_id": "other"}
    with writer._session_lock():
        with pytest.raises(SessionBusy):
            connections.move_session(c.agent, changes, ["gateway"])
        with pytest.raises(control.ControlError, match="another|working"):
            c.configure("model", "gemini-example")
        app.command("/model gemini-example")
        with pytest.raises(SessionBusy):
            writer.switch_api("gemini-example", "openai-chat")
    assert history_files(h) == before and len(server.requests) == 1
    assert app.agent.provider.name == c.agent.provider.name == "openai-responses"
    assert "another" in app.c.file.getvalue()
    replace, checked = os.replace, []

    def interleave(src, dst):
        if dst in (h / "config.json", h / "transcript.json", h / ".state/meta.json"):
            with pytest.raises(SessionBusy):
                writer.add_user_context("other window")
            checked.append(dst.name)
        return replace(src, dst)

    monkeypatch.setattr("os.replace", interleave)
    c.configure("model", "gemini-example")
    assert sorted(checked) == ["config.json", "meta.json", "transcript.json"]
    checked.clear()
    assert not connections.move_session(c.agent, changes, ["gateway"])
    assert checked == ["config.json"] and "gateway" not in c.agent.cfg


def test_original_client_cannot_overwrite_a_different_provider(conversation):
    writer, server = conversation
    h = writer.h
    stale = control.Controller(h, h.parent / "work")
    control.Controller(h, h.parent / "work").configure("model", "gemini-example")
    saved = history_files(h)
    with pytest.raises(control.ControlError, match="reopen"):
        stale.rewind(0, "conversation")
    with pytest.raises(control.ControlError, match="reopen"):
        stale.configure("model", "another-gpt")
    with pytest.raises(control.ControlError, match="reopen"):
        stale.send("wrong API")
    with pytest.raises(SessionChanged, match="reopen"):
        writer.submit("wrong API")
    assert len(server.requests) == 1 and history_files(h) == saved


def test_other_window_cannot_send_new_history_to_an_old_connection(tmp_path, monkeypatch):
    monkeypatch.setattr(control.Controller, "watch", lambda self: None)
    source = FakeResponses([[say("first")], [say("wrong destination")]])
    target = FakeResponses([[say("second")], [say("third")]])
    try:
        h = session.create(tmp_path, interactive=True, overrides={"api_base": source.url, "auth": "none"})
        writer = start(h)
        assert writer.submit("first question")[1] == "first"
        stale = control.Controller(h, tmp_path)
        stale.suggestion_turn = "old"
        session.save_setting("next_question", True)
        monkeypatch.setattr(stale.suggestions, "request", lambda *_: pytest.fail("sent stale suggestion"))
        changes = {"model": "other", "provider": "openai-responses", "connection_id": "work", "api_base": target.url}
        assert not connections.move_session(writer, changes, [])
        assert writer.submit("target only")[1] == "second"
        saved = history_files(h)
        with pytest.raises(SessionChanged, match="reopen"):
            stale.agent.submit("third question")
        with pytest.raises(control.ControlError, match="reopen"):
            stale.send("third question")
        assert stale.suggest("old")["status"] == "stale"
        assert not stale.agent.sync() and history_files(h) == saved
        assert len(source.requests) == len(target.requests) == 1
        assert start(h).submit("third question")[1] == "third"
        assert "target only" in str(target.requests[-1]["input"])
    finally:
        source.close()
        target.close()


def test_session_route_check_excludes_run_overrides_but_not_a_reconfigured_profile(tmp_path):
    h = session.create(tmp_path, interactive=True)
    a = start(h)
    session.apply_run_overrides(a.cfg, {"model": "temporary", "reasoning_effort": "low"})
    saved = a.session_config()
    assert saved["model"] != a.cfg["model"]
    for key, value in (("connection_id", "other"), ("api_base", "https://other.invalid"), ("auth", "none"),
                       ("api_key_env", "OTHER"), ("gateway", {"api_base": "other"}), ("accounts", {"gw": "other"})):
        session._atomic_write_json(h / "config.json", {**saved, key: value})
        with pytest.raises(SessionChanged, match="reopen"):
            a.session_config()


def test_gateway_prefix_order_changes_the_account_even_when_the_mapping_compares_equal(tmp_path, monkeypatch):
    monkeypatch.setattr(control.Controller, "watch", lambda self: None)
    accounts = {"gw-": "first", "gw-gpt-": "second"}
    h = session.create(tmp_path, interactive=True, overrides={"api_base": "http://127.0.0.1:1", "auth": "none",
                                                             "model": "gw-gpt-6-astra", "accounts": accounts})
    c = control.Controller(h, tmp_path)
    c.suggestion_turn = "old"
    session.save_setting("next_question", True)
    monkeypatch.setattr(c.suggestions, "request", lambda *_: pytest.fail("sent stale suggestion"))
    cfg = c.agent.session_config()
    session._atomic_write_json(h / "config.json", {**cfg, "accounts": dict(reversed(accounts.items()))})
    assert c.suggest("old")["status"] == "stale"
    with pytest.raises(SessionChanged, match="reopen"):
        c.agent.submit("wrong account")


def test_refused_switch_leaves_provisional_history_and_settings_untouched(conversation):
    writer, server = conversation
    h = writer.h
    c = control.Controller(h, h.parent / "work")
    (h / "transcript.json").write_text(json.dumps([*transcript(h), say("provisional")]))
    before = history_files(h)
    with pytest.raises(control.ControlError, match="pending transcript edit"):
        c.configure("model", "gemini-example")
    assert history_files(h) == before and c.agent.provider.name == "openai-responses"
    assert len(server.requests) == 1


@pytest.mark.parametrize("action", ["rewind", "switch"])
def test_unknown_recovery_refuses_history_changes_before_writing(conversation, action):
    writer, server = conversation
    h = writer.h
    c = control.Controller(h, h.parent / "work")
    path = h / ".state/recovery.json"
    path.write_text('{"version": 999}')
    before = history_files(h)
    with pytest.raises(control.ControlError, match="Unknown recovery checkpoint"):
        if action == "rewind":
            c.rewind(0, "conversation")
        else:
            c.configure("model", "gemini-example")
    assert path.read_text() == '{"version": 999}' and history_files(h) == before
    assert c.agent.provider.name == "openai-responses" and len(server.requests) == 1


def test_stale_clients_cannot_fork_history_with_another_format(tmp_path, monkeypatch):
    monkeypatch.setattr(control.Controller, "watch", lambda self: None)
    h = session.create(tmp_path, interactive=True, overrides={"auth": "none"})
    writer = start(h)
    writer.add_user_context("shared")
    c = control.Controller(h, tmp_path)
    app = terminal(writer, monkeypatch)
    writer.switch_api("gemini-example", "openai-chat")
    saved = history_files(h)
    with pytest.raises(control.ControlError, match="reopen"):
        c.branch(0)
    app.fork()
    assert "Cannot fork" in app.c.file.getvalue() and "reopen" in app.c.file.getvalue()
    assert list(session.sessions_dir().iterdir()) == [h] and history_files(h) == saved


def test_full_forks_pick_up_offline_edits_without_allowing_an_earlier_cut(tmp_path, monkeypatch):
    monkeypatch.setattr(control.Controller, "watch", lambda self: None)
    d = session.create(tmp_path, interactive=True, overrides={"auth": "none"})
    writer = start(d)
    for text in ("first", "second"):
        writer.journal("user", text=text)
        writer.items += [writer.provider.user([{"type": "input_text", "text": text}]), say("reply")]
    writer.save_state()
    app = terminal(writer, monkeypatch)
    c = control.Controller(d, tmp_path)
    pending = [*writer.items, say("still provisional")]
    (d / "transcript.json").write_text(json.dumps(pending))
    original = history_files(d)
    try:
        with pytest.raises(control.ControlError, match="pending transcript edit"):
            c.branch(0)
        app.fork()
        assert app.dir != d
        for branch in (app.dir, c.branch(1)):
            assert meta(branch)["transcript_edit_pending"] and transcript(branch) == pending
            good = ".state/transcript.last_good.json"
            assert (branch / good).read_bytes() == original[good]
        assert history_files(d) == original
    finally:
        c.close()


@pytest.mark.skipif(not session.osutil.can_lock(), reason="requires session locking")
def test_busy_fork_requires_a_stable_billed_checkpoint(tmp_path, monkeypatch):
    d = session.create(tmp_path, interactive=False)
    writer = start(d)
    writer.meta.update(model_calls=4, cost_usd=1.25)
    writer.add_user_context("shared")
    copy = session.copy_journal

    def interleave(src, new):
        copy(src, new)
        writer.meta.update(model_calls=5, cost_usd=2.0)
        writer.journal("model_call", usage_checkpoint=writer._usage_checkpoint())
        writer.save_meta()

    with writer._session_lock():
        branch = session.fork(d)
        assert meta(branch)["cost_usd"] == 1.25 and meta(branch)["model_calls"] == 4
        with pytest.raises(SessionBusy):
            session.fork(d, rewind_users=0)
        monkeypatch.setattr(session, "copy_journal", interleave)
        with pytest.raises(SessionBusy):
            session.fork(d)
    assert set(session.sessions_dir().iterdir()) == {d, branch}
    assert meta(d)["cost_usd"] == 2.0 and meta(d)["model_calls"] == 5


@pytest.mark.skipif(not session.osutil.can_lock(), reason="requires session locking")
def test_busy_fork_cannot_capture_a_half_converted_tool_exchange(tmp_path, monkeypatch, capsys):
    d = session.create(tmp_path, interactive=True, overrides={"auth": "none"})
    a = start(d)
    tool = call("bash", 1, command="true")
    a.items = [tool, a.provider.tool_result(tool["call_id"], "ok")]
    a.journal("user", text="original")
    a.save_state()
    replace, attempts = os.replace, []

    def interleave(src, dst):
        if dst == d / "config.json":
            attempts.append(json.loads((d / "config.json").read_bytes())["provider"])
            with pytest.raises(SessionBusy):
                session.fork(d)
            assert list(session.sessions_dir().iterdir()) == [d]
            args = ["--resume", d.name, "--refresh-config"]
            assert cli.main([*args, "--json", "-p", "must not be sent"]) == 2
            result = json.loads(capsys.readouterr().out.splitlines()[-1])
            assert result["error_code"] == "session_busy" and "usage" not in result
            assert cli.main(args) == 2 and "working" in capsys.readouterr().err
        return replace(src, dst)

    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr(os, "replace", interleave)
    connections.move_session(a, {"model": "other", "provider": "openai-chat", "connection_id": "work"}, [])
    assert transcript(d)[-1]["role"] == "tool"
    a.switch_api("original", "openai-responses")
    assert attempts == ["openai-responses", "openai-chat"]
    with a._session_lock():
        branch = start(session.fork(d))
    assert branch.provider.name == a.provider.name and branch.items == a.items


def tool_history(tmp_path):
    d = session.create(tmp_path, interactive=True, overrides={"auth": "none"})
    a = start(d)
    tool = call("bash", 1, command="true")
    a.items = [tool, a.provider.tool_result(tool["call_id"], "recorded result")]
    a.meta.update(cost_usd=0.13, model_calls=1)
    a.journal("user", text="original")
    a.save_state()
    return a


@pytest.mark.skipif(not session.osutil.can_lock(), reason="requires session locking")
def test_busy_fork_only_uses_history_from_the_billed_checkpoint(tmp_path, monkeypatch):
    a = tool_history(tmp_path)
    session.set_title(a.h, "original")
    history = a.h / "transcript.json"
    original = history.read_bytes()
    converted = session.providers.convert(a.items, "openai-responses", "openai-chat")
    checkpoint, checks = session._fork_checkpoint, []

    def checked(path):
        # A failed switch restores the exact original files before the final checkpoint check.
        if checks:
            history.write_bytes(original)
        snapshot = checkpoint(path)
        if not checks:
            history.write_text(json.dumps({"items": converted}))
        checks.append(snapshot)
        return snapshot

    with a._session_lock():
        monkeypatch.setattr(session, "_fork_checkpoint", checked)
        branch = session.fork(a.h)
    assert len(checks) == 2
    assert history.read_bytes() == original
    assert start(branch).items == a.items
    assert (branch / ".state/transcript.last_good.json").read_bytes() == original


@pytest.mark.parametrize("saved", [False, True], ids=["gateway", "saved-connection"])
def test_failed_route_replacement_keeps_both_transcripts_and_the_live_client(tmp_path, monkeypatch, saved):
    a = tool_history(tmp_path)
    d = a.h
    original = (a.items.copy(), a.cfg.copy(), history_files(d))
    replace = os.replace

    def fail(src, dst):
        if dst == d / "config.json":
            raise OSError("simulated route write failure")
        return replace(src, dst)

    with monkeypatch.context() as patch, pytest.raises(OSError, match="route write failure"):
        patch.setattr(os, "replace", fail)
        if saved:
            connections.move_session(a, {"model": "other", "provider": "openai-chat", "connection_id": "work"}, [])
        else:
            a.switch_api("other", "openai-chat")
    assert (a.items, a.cfg, history_files(d)) == original
    assert a.provider.name == "openai-responses" and not a.notes
    a.add_user_context("later")
    assert start(d).items == a.items and a.items[:-1] == original[0]


@pytest.mark.parametrize("cut", ["transcript.json", "config.json", ".state/transcript.last_good.json"])
def test_crashed_switch_recovers_the_committed_route_before_fork_or_resume(tmp_path, cut, monkeypatch):
    import subprocess
    import sys

    a = tool_history(tmp_path)
    d = a.h
    # A real exit skips exception handlers and releases ownership as it would during a restart.
    script = '''
import os, sys
from pathlib import Path
from freehand.runtime.agent import Agent
h = Path(sys.argv[1])
a = Agent(h)
a.start()
replace = os.replace
def exit_after(src, dst):
    replace(src, dst)
    if dst == h / sys.argv[2]:
        os._exit(72)
os.replace = exit_after
a.switch_api("other", "openai-chat")
'''
    assert subprocess.run([sys.executable, "-c", script, str(d), cut], timeout=15).returncode == 72
    provider = json.loads((d / "config.json").read_bytes())["provider"]
    assert provider == ("openai-responses" if cut == "transcript.json" else "openai-chat")
    # Both startup and a full fork may be the first reader after the interrupted conversion.
    if cut == "config.json":
        session.write_settings(json.loads((d / "config.json").read_bytes()))
        monkeypatch.setattr("sys.stdin.isatty", lambda: True)
        monkeypatch.setattr(ui.Interactive, "run", lambda self: 0)
        assert cli.main(["--resume", d.name, "--refresh-config"]) == 0
        assert not (d / ".state/api-switch.json").exists()
        original, branch = start(d), start(session.fork(d))
    else:
        branch, original = start(session.fork(d)), start(d)
    for b in (original, branch):
        h = b.h
        assert b.provider.name == provider and not b.edited_pending and not b.provider.open_calls(b.items)
        assert b.items == json.loads((h / ".state/transcript.last_good.json").read_bytes())["items"]
        assert str(b.items).count("recorded result") == 1 and b.meta["cost_usd"] == 0.13
        assert (b.items[-1].get("role") == "tool") == (provider == "openai-chat")
        b.add_user_context("still usable")
    if provider == "openai-chat":
        with pytest.raises(SessionChanged):
            a.add_user_context("stale")


def test_switch_recovery_never_replaces_an_independent_edit(tmp_path, monkeypatch):
    a = tool_history(tmp_path)
    replace = os.replace
    edited = json.dumps([say("newer edit")]).encode()

    def edit_before_failure(src, dst):
        if dst == a.h / "config.json":
            (a.h / "transcript.json").write_bytes(edited)
            raise OSError("route unavailable")
        return replace(src, dst)

    monkeypatch.setattr(os, "replace", edit_before_failure)
    with pytest.raises(SessionChanged, match="Incomplete API switch"):
        a.switch_api("other", "openai-chat")
    with pytest.raises(SessionChanged):
        start(a.h)
    assert (a.h / "transcript.json").read_bytes() == edited
    assert json.loads((a.state_dir / "transcript.last_good.json").read_bytes())["items"] == a.items
