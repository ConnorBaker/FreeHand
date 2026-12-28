"""Restart a headless session without using the counter file as proof of a conversation."""
from __future__ import annotations

import json

import pytest

from fakes import FakeResponses, call, load_runtime, make_session, meta, say, transcript


@pytest.mark.parametrize("counters", [None, {}, [], [1], {"turn": 2}])
def test_recover_history_without_counters(tmp_path, counters):
    server = FakeResponses([[say("continued")]])
    try:
        h = make_session(tmp_path, server.url)
        runtime = load_runtime(h)
        first = runtime.Agent(h)
        assert not first.start()
        first.items = [first.provider.user([{"type": "input_text", "text": "original question"}]), say("prior work")]
        first.save_transcript()
        if counters is not None:
            (first.state_dir / "meta.json").write_text(json.dumps(counters))
        assert runtime.Agent(h).run() == 0
        assert transcript(h)[:2] == first.items
        assert "prior work" in str(server.requests[0]["input"])
        assert "Create hello.txt" not in str(server.requests[0]["input"])
        assert meta(h)["cost_known"] is False
    finally:
        server.close()


@pytest.mark.parametrize("wrapped", [True, False])
def test_recovery_accepts_an_edited_list_but_never_overwrites_invalid_history(tmp_path, wrapped):
    h = make_session(tmp_path, "http://127.0.0.1:1")
    runtime = load_runtime(h)
    path = h / "transcript.json"
    items = [say("kept")]
    path.write_text(json.dumps({"items": items} if wrapped else items))
    agent = runtime.Agent(h)
    assert agent.start() and agent.items == items
    invalid = json.dumps({"items": [1]} if wrapped else [1])
    path.write_text(invalid)
    assert runtime.main() == 1
    assert path.read_text() == invalid


def test_last_good_copy_is_validated_when_counters_are_missing(tmp_path):
    h = make_session(tmp_path, "http://127.0.0.1:1")
    runtime = load_runtime(h)
    original = runtime.Agent(h)
    original.items = [say("last accepted")]
    original.save_transcript()
    (h / "transcript.json").write_text("{")
    resumed = runtime.Agent(h)
    assert resumed.start() and resumed.items == original.items
    assert resumed.meta["cost_known"] is False


@pytest.mark.parametrize("journal", [True, False])
def test_recovery_keeps_previous_command_output(tmp_path, journal):
    server = FakeResponses([[call("bash", 1, command="printf previous")], [say("first reply")],
                            [call("bash", 2, command="printf next")], [say("second reply")]])
    try:
        h = make_session(tmp_path, server.url)
        runtime = load_runtime(h)
        assert runtime.Agent(h).run() == 0
        outputs = h / "log" / "outputs"
        old = outputs / "t001_c1.txt"
        saved = old.read_bytes()
        original = transcript(h)
        (h / ".state" / "meta.json").unlink()
        if journal:
            with (h / "log" / "journal.jsonl").open("ab") as f:
                f.write(b'{"turn":')
        else:
            (h / "log" / "journal.jsonl").unlink()
        assert runtime.Agent(h).run() == 0
        assert transcript(h)[:len(original)] == original
        assert old.read_bytes() == saved
        new = outputs / ("t003_c1.txt" if journal else "t002_c1.txt")
        assert b"next" in new.read_bytes()
        assert meta(h)["cost_known"] is False
    finally:
        server.close()


def test_missing_counters_with_budget_keeps_history_without_spending(tmp_path):
    server = FakeResponses([[say("unexpected")]])
    try:
        h = make_session(tmp_path, server.url, max_cost_usd=1)
        runtime = load_runtime(h)
        original = [say("previous answer")]
        (h / "transcript.json").write_text(json.dumps({"items": original}))
        assert runtime.Agent(h).run() == 0
        assert meta(h)["status"] == "stopped_max_cost"
        assert transcript(h) == original and not server.requests
    finally:
        server.close()


@pytest.mark.parametrize("fallback", [False, True])
def test_recovery_retries_transcript_reads_without_normalizing_bytes(tmp_path, monkeypatch, fallback):
    h = make_session(tmp_path, "http://127.0.0.1:1")
    runtime = load_runtime(h)
    original = runtime.Agent(h)
    original.items = [say("original")]
    original.save_transcript()
    current = h / "transcript.json"
    raw = json.dumps({"items": original.items}, indent=2).replace("\n", "\r\n").encode()
    target = original.state_dir / "transcript.last_good.json" if fallback else current
    target.write_bytes(raw)
    if fallback:
        current.write_bytes(b"{")
    read = type(target).read_bytes
    attempts = []

    def in_use(path):
        if path == target:
            attempts.append(path)
            if len(attempts) == 1:
                raise PermissionError("being replaced")
        return read(path)

    monkeypatch.setattr(runtime._osutil, "WINDOWS", True)
    monkeypatch.setattr(type(target), "read_bytes", in_use)
    agent = runtime.Agent(h)
    assert agent.load_state() and agent.items == original.items
    assert agent.meta["cost_known"] is False
    assert agent.transcript_sha == ("" if fallback else runtime.sha(raw))
    assert len(attempts) == 2


def test_opening_incomplete_history_is_read_only_and_a_stale_reader_reloads(tmp_path):
    server = FakeResponses([[say("new answer")], [say("last answer")]])
    try:
        h = make_session(tmp_path, server.url)
        mod = load_runtime(h)
        writer = mod.Agent(h)
        writer.start()
        writer.items = [call("bash", 1, command="true")]
        writer.save_transcript(good=False)
        writer.save_meta()
        before = (h / "transcript.json").read_bytes()
        reader = mod.Agent(h)
        with writer._session_lock():
            reader.start()
            assert (h / "transcript.json").read_bytes() == before
        reader.start()
        assert (h / "transcript.json").read_bytes() == before
        writer.submit("other client")
        reader.submit("continue")
        assert "new answer" in str(server.requests[-1]["input"])
        assert "other client" in str(transcript(h))
        assert len([i for i in transcript(h) if i.get("type") == "function_call_output"]) == 1
    finally:
        server.close()


def test_stale_counters_restore_usage_once_without_charging_output_numbers(tmp_path):
    server = FakeResponses([[say("warm")], [call("bash", 1, command="echo saved")],
                            [call("bash", 2, command="echo later")]])
    try:
        runtime = load_runtime(h := make_session(tmp_path, server.url, max_turns=1))
        first = runtime.Agent(h)
        first.start()
        first.submit("warm")
        counters = first.state_dir / "meta.json"
        stale = counters.read_bytes()
        first.submit("start", goal="test")
        goal = first.read_goal()
        first.save_goal(dict(goal, status="active", tokens_used=0, steps=0))
        counters.write_bytes(stale)
        (first.out_dir / "t999_c1.txt").write_text("keep")
        current = runtime.Agent(h)
        current.start()
        assert current.meta["turn"] == 2 and current.meta["model_calls"] == 2
        assert current.read_goal()["tokens_used"] == 151
        current.submit("continue", goal="resume")
        assert (first.out_dir / "t999_c1.txt").read_text() == "keep"
        assert "later" in (first.out_dir / "t1000_c1.txt").read_text()
        assert current.read_goal()["steps"] == 2 and current.read_goal()["tokens_used"] == 303
        assert meta(h)["model_calls"] == 3 and meta(h)["input_tokens"] == 3003
        with pytest.raises(FileExistsError):
            current.tool_bash({"command": "echo overwrite"}, 1)
    finally:
        server.close()


@pytest.mark.parametrize("damage", ["shorten", "append_older", "torn_then_valid"])
def test_older_journal_cannot_undo_usage_or_restore_unknown_cost(tmp_path, damage):
    server = FakeResponses([[say("one")], [say("two")], [say("unexpected")]])
    try:
        h = make_session(tmp_path, server.url, max_cost_usd=0.007)
        mod = load_runtime(h)
        a = mod.Agent(h)
        a.start()
        a.submit("first")
        journal = h / "log/journal.jsonl"
        earlier = journal.read_bytes()
        a.submit("second")
        saved = meta(h)
        assert saved["cost_usd"] > 0.007
        if damage == "shorten":
            journal.write_bytes(earlier)
        elif damage == "append_older":
            journal.write_bytes(journal.read_bytes() + earlier)
        else:
            a.journal("model_call", usage_checkpoint=a._usage_checkpoint())
            good = journal.read_bytes()[saved["journal_position"]:]
            journal.write_bytes(journal.read_bytes() + b'{"partial":\n' + good)
        b = mod.Agent(h)
        b.start()
        assert b.meta["cost_usd"] == saved["cost_usd"] and b.meta["model_calls"] == 2
        assert not b.meta["cost_known"]
        assert b.submit("stop")[0] == "stopped_max_cost" and len(server.requests) == 2
    finally:
        server.close()


def test_missing_usage_snapshot_is_a_gap_even_within_the_same_turn(tmp_path):
    from freehand.runtime.recovery import Recovery

    recovery = Recovery(tmp_path, pytest.fail)
    (recovery.journal.parent / "outputs").mkdir(parents=True)
    saved = {"turn": 1, "cost_known": True, "journal_position": 0}

    def cost_known(event):
        recovery.journal.write_text(json.dumps(event) + "\n")
        meta = saved.copy()
        recovery.recover_counters(meta, saved)
        return meta["cost_known"]

    assert cost_known({"turn": 1, "kind": "cache_keepalive", "ok": False})
    assert not cost_known({"turn": 1, "kind": "cache_keepalive", "ok": True})
    assert not cost_known({"turn": 1, "kind": "model_call"})
    assert not cost_known([])


def test_torn_record_keeps_later_receipts_but_blocks_capped_spending(tmp_path):
    from freehand.runtime.agent import Agent

    h = make_session(tmp_path, "http://127.0.0.1:1", max_cost_usd=1)
    a = Agent(h)
    a.start()
    a.save_meta()
    (h / "log/journal.jsonl").write_bytes(b'{"torn":\n')
    a.meta.update(turn=2, model_calls=2, cost_usd=0.25)
    a.journal("model_call", usage_checkpoint=a._usage_checkpoint())
    a.journal("tool_result", tool="bash", exit_code=7, output="t002_c1.txt")
    b = Agent(h)
    b.start()
    assert b.meta["model_calls"] == 2 and b.meta["cost_usd"] == 0.25 and not b.meta["cost_known"]
    assert "t002_c1: exit 7" in b.job_command("/ps", "")
    assert b.submit("continue")[0] == "stopped_max_cost"


def test_fork_keeps_journal_and_billed_metadata_in_one_snapshot(tmp_path, monkeypatch):
    from freehand import session
    from freehand.runtime.agent import Agent, SessionBusy

    if not session.osutil.can_lock():
        pytest.skip("requires session locking")
    server = FakeResponses([[say("one")], [say("two")]])
    try:
        h = session.create(tmp_path, interactive=True, overrides={"api_base": server.url, "auth": "none"})
        a = Agent(h)
        a.start()
        a.submit("first")
        copy, attempts = session.copy_journal, []

        def interleave(src, dst):
            copy(src, dst)
            with pytest.raises(SessionBusy):
                a.submit("second")
            attempts.append(src)

        monkeypatch.setattr(session, "copy_journal", interleave)
        branch = session.fork(h)
        assert len(attempts) == 1 and len(server.requests) == 1
        assert meta(branch)["cost_usd"] == meta(h)["cost_usd"] and meta(branch)["model_calls"] == 1
        assert a.submit("second")[0] == "replied" and meta(h)["model_calls"] == 2
    finally:
        server.close()


@pytest.mark.parametrize("stage", ["offline", "pending", "interrupted"])
def test_fork_preserves_rollback_through_a_rejected_edit(tmp_path, monkeypatch, stage):
    from fake_providers import FakeChat
    from freehand import session
    from freehand.runtime.agent import Agent

    error = ("error", 400, {"error": {"code": "validation_error", "message": "invalid history"}})
    server = FakeChat([{"content": "accepted"}, error, {"content": "recovered"}])
    try:
        h = session.create(tmp_path, interactive=True, overrides={"api_base": server.url, "auth": "none",
                                                                  "provider": "openai-chat", "model": "fake"})
        a = Agent(h)
        a.start()
        assert a.submit("initial") == ("replied", "accepted")
        good = ".state/transcript.last_good.json"
        accepted = transcript(h)
        edit = [{"role": "assistant", "content": "provisional", "reasoning_content": "native detail"}]
        (h / "transcript.json").write_text(json.dumps(edit))
        if stage == "interrupted":                        # transcript and edit-save reached disk before meta.json
            monkeypatch.setattr(a, "save_meta", lambda: None)
        if stage != "offline":
            a.add_user_context("kept context")
        tail = [] if stage == "offline" else [{"role": "user", "content": "kept context"}]
        before = {p: p.read_bytes() for p in h.rglob("*") if p.is_file()}
        branch = session.fork(h)
        b = Agent(branch)
        assert b.start() and b.edited_pending and b.items == edit + tail
        assert (branch / good).read_bytes() == before[h / good]
        assert meta(branch).get("transcript_edit_tail", []) == tail
        assert b.submit("continue") == ("replied", "recovered")
        assert len(server.requests) == 3 and "provisional" in str(server.requests[1]["messages"])
        restored = accepted + tail + [{"role": "user", "content": "continue"}]
        for items in (server.requests[2]["messages"], transcript(branch)):
            assert "provisional" not in str(items)
            assert [item for item in items if item in restored] == restored
        assert not meta(branch)["transcript_edit_pending"] and "transcript_edit_tail" not in meta(branch)
        assert all(p.read_bytes() == raw for p, raw in before.items())
    finally:
        server.close()


def test_offline_edit_cannot_become_an_accepted_baseline_when_the_backup_is_damaged(tmp_path):
    from freehand import session
    from freehand.runtime.agent import Agent

    h = session.create(tmp_path, interactive=True)
    a = Agent(h)
    a.start()
    a.add_user_context("accepted")
    (h / "transcript.json").write_text(json.dumps([say("pending")]))
    backup = h / ".state/transcript.last_good.json"
    backup.unlink()
    for damaged in (None, "{"):
        if damaged:
            backup.write_text(damaged)
        with pytest.raises(RuntimeError, match="last accepted transcript"):
            session.fork(h)
        assert list(session.sessions_dir().iterdir()) == [h]


@pytest.mark.parametrize("pending", [False, True])
def test_cut_fork_cannot_restore_discarded_history_after_an_edit(tmp_path, pending):
    from freehand import session
    from freehand.runtime.agent import Agent

    h = session.create(tmp_path, interactive=True)
    a = Agent(h)
    a.start()
    a.add_user_context("keep")
    a.add_user_context("discard")
    kept = a.items[:1]
    branch = session.fork(h, items=kept, rewind_users=1)
    assert transcript(branch) == json.loads((branch / ".state/transcript.last_good.json").read_bytes())["items"] == kept
    (h / "transcript.json").write_text(json.dumps([*a.items, say("provisional")]))
    if pending:
        a.add_user_context("later")
    for rewind in (1, None):
        with pytest.raises(RuntimeError, match="pending transcript edit"):
            session.fork(h, items=kept, rewind_users=rewind)
    assert set(session.sessions_dir().iterdir()) == {h, branch}


def test_declined_first_headless_task_does_not_reappear_on_a_followup(tmp_path):
    from fake_providers import DeclineOnce

    srv = DeclineOnce()
    try:
        h = make_session(tmp_path, srv.url, stream_max_retries=0)  # no resend budget: decline stands at once
        runtime = load_runtime(h)
        runtime.Agent(h).run()
        assert meta(h)["status"] == "stopped_refusal" and not transcript(h)
        assert len(srv.requests) == 1 and "Create hello.txt" in str(srv.requests[0]["input"])
        other = runtime.Agent(h)
        other.start()
        assert other.submit("other task", interactive=False) == ("replied", "New answer.")
        assert len(srv.requests) == 2 and "Create hello.txt" not in str(srv.requests[1]["input"])
    finally:
        srv.close()
