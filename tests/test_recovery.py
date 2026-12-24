"""Abrupt process death, not just Cancelled: the next client sees only files, never a live Agent."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from fakes import FakeResponses, call, make_session, meta, say, transcript
from freehand.runtime.agent import Agent


CUT = '''
import os, sys
from pathlib import Path
from freehand.runtime.agent import Agent
root, cut = sys.argv[1:]
a = Agent(Path(root))
a.start()
log, save, update = a.journal, a.save_transcript, a.recovery.update

def journal(kind, **fields):
    log(kind, **fields)
    if kind == "model_call" and cut == "legacy":
        os._exit(72)
    if kind == "tool_result" and cut == "journal":
        os._exit(72)

def checkpoint(*args, **kwargs):
    if a.recovery.batch and cut == "before_copy":
        save(good=False)
        os._exit(72)
    save(*args, **kwargs)
    if a.recovery.batch and cut == "transcript":
        os._exit(72)

def dispatch(key, **fields):
    update(key, **fields)
    if fields.get("state") == "dispatching" and cut == "dispatch":
        os._exit(72)

a.journal, a.save_transcript, a.recovery.update = journal, checkpoint, dispatch
a.observer = lambda kind, _: os._exit(72) if kind == cut else None
a.submit("start", goal="resume" if cut == "legacy" else "test")
'''


def crash(h, cut):
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"))
    result = subprocess.run([sys.executable, "-c", CUT, str(h), cut], timeout=15, env=env)
    assert result.returncode == 72


def start(h):
    agent = Agent(h)
    agent.start()
    agent.log_to_stderr = False
    return agent


def test_one_commit_retires_the_batch_and_delivered_receipts_together(tmp_path, monkeypatch):
    server = FakeResponses([[call("bash", 1, command="true")], [say("done")]])
    try:
        a = Agent(make_session(tmp_path, server.url))
        a.start()
        a.recovery.interrupt(None, neutral=True)
        snapshots = []
        save = a.recovery.save

        def record():
            save()
            snapshots.append((bool(a.recovery.batch), bool(a.recovery.markers)))

        monkeypatch.setattr(a.recovery, "save", record)
        assert a.submit("continue") == ("replied", "done")
        assert (True, True) in snapshots and snapshots[-1] == (False, False)
        assert (False, True) not in snapshots and not a.recovery.path.exists()
    finally:
        server.close()


@pytest.mark.parametrize("cut", ["tool_start", "dispatch", "journal", "tool_end", "transcript"])
def test_hard_exit_does_not_repeat_or_invent_results(tmp_path, cut):
    server = FakeResponses([[say("warm")], [call("bash", 1, command="echo one >> effects; echo evidence"),
                                            call("bash", 2, command="echo two >> effects; echo other")],
                            [say("ordinary")], [say("again")]])
    try:
        h = make_session(tmp_path, server.url)
        start(h).submit("warm")
        crash(h, cut)
        agent = start(h)
        assert len(server.requests) == 2 and agent.read_goal()["tokens_used"] == 151
        assert agent.read_goal()["steps"] == 1 and "Goal paused" in agent.goal_status()
        agent.submit("inspect only")
        start(h).submit("inspect again")
        assert meta(h)["model_calls"] == 4
        for request in server.requests[2:]:
            results = [i["output"] for i in request["input"] if i.get("type") == "function_call_output"]
            assert len(results) == 2
            if cut in ("journal", "tool_end", "transcript"):
                assert results[0].startswith("evidence\n[exit 0")
            else:
                assert ("not started" if cut == "tool_start" else "unknown") in results[0]
            assert ("[exit 0" if cut == "transcript" else "not started") in results[1]
        effects = tmp_path / "work/effects"
        actual = effects.read_text().splitlines() if effects.exists() else []
        assert actual == ([] if cut in ("dispatch", "tool_start") else
                          ["one", "two"] if cut == "transcript" else ["one"])
        assert not agent.provider.open_calls(transcript(h))
    finally:
        server.close()


def test_recovery_respects_an_offline_edit_and_missing_output(tmp_path):
    server = FakeResponses([[call("bash", 1, command="echo proof; exit 15")], [say("ok")]])
    try:
        h = make_session(tmp_path, server.url)
        crash(h, "journal")
        (h / "log/outputs/t001_c1.txt").unlink()
        (h / "transcript.json").write_text(json.dumps([say("edited")]))
        start(h).submit("look")
        assert "edited" in str(server.requests[-1]["input"])
        assert "exit 15; recorded output unavailable" in str(server.requests[-1]["input"])
    finally:
        server.close()


def test_pause_during_batch_reports_only_to_matching_goal_and_survives_edit(tmp_path):
    server = FakeResponses([[call("bash", 1, command="echo never-promote; exit 17", background=True),
                             call("bash", 2, command="sleep 15"), call("bash", 3, command="touch forbidden")],
                            [say("unrelated")], [call("update_goal", 4, status="complete")], [say("finished")]])
    try:
        h = make_session(tmp_path, server.url)
        a = start(h)

        def stop(kind, data):
            if kind == "tool_start" and data["args"]["command"] == "sleep 15":
                with a._inbox_lock:
                    assert a._inbox_lock.wait_for(lambda: a._finished, timeout=6)
                raise KeyboardInterrupt

        a.observer = stop
        with pytest.raises(KeyboardInterrupt):
            a.submit("test", goal="check")
        pending = a.recovery.path
        assert pending.is_file() and len(server.requests) == 1
        (h / "transcript.json").write_text(json.dumps([say("shortened")]))
        b = start(h)
        b.submit("unrelated")
        assert "exit 17" not in str(server.requests[1]) and pending.is_file()
        start(h).submit("/goal resume", goal="resume")
        notice = str(server.requests[2]["input"])
        assert "t001_c1: exit 17" in notice and "never-promote" not in notice
        assert "t001_c3: not started" in notice and not (tmp_path / "work/forbidden").exists()
        assert "Previously interrupted work" not in str(server.requests[3]["input"])
        assert not pending.exists()
    finally:
        server.close()


def test_rejected_completion_delivery_remains_pending_for_new_client(tmp_path):
    from freehand.runtime.agent import ModelError

    server = FakeResponses([[call("bash", 1, command="echo evidence; exit 17", background=True)], [say("got it")]])
    try:
        h = make_session(tmp_path, server.url)
        a = start(h)
        send = a.call_model

        def reject():
            if not server.requests:
                return send()
            assert "[exit 17" in str(a.items)
            raise ModelError(403, "rejected")

        def wait(kind, data):
            if kind == "tool_end":
                with a._inbox_lock:
                    a._inbox_lock.wait_for(lambda: a._finished, timeout=6)

        a.observer, a.call_model = wait, reject
        assert a.submit("test")[0] == "error"
        assert a.recovery.path.is_file()
        start(h).submit("then?")
        assert "t001_c1: exit 17" in str(server.requests[1]["input"])
        assert not a.recovery.path.exists()
    finally:
        server.close()


def test_delivered_completion_never_resurrected_by_edit(tmp_path):
    server = FakeResponses([[call("bash", 1, command="echo done", background=True)], [say("ok")], [say("ok")]])
    try:
        h = make_session(tmp_path, server.url)
        a = start(h)
        a.submit("test")
        assert not a.recovery.path.exists()
        (h / "transcript.json").write_text(json.dumps([say("edited")]))
        start(h).submit("new")
        assert "t001_c1" not in str(server.requests[-1]["input"])
    finally:
        server.close()


def test_interrupt_without_tool_survives_restart_and_is_request_local(tmp_path):
    from freehand.runtime.agent import Cancelled

    server = FakeResponses([[say("resumed")], [say("done")]])
    try:
        h = make_session(tmp_path, server.url)
        a = start(h)
        a.call_model = lambda: (_ for _ in ()).throw(Cancelled())
        with pytest.raises(Cancelled):
            a.submit("stop")
        assert not server.requests
        start(h).submit("next")
        start(h).submit("again")
        assert "interrupted your previous turn" in str(server.requests[0]["input"])
        assert "interrupted your previous turn" not in str(server.requests[1]["input"]) + str(transcript(h))
        assert not a.recovery.path.exists()
    finally:
        server.close()


@pytest.mark.parametrize("cancel", [True, False])
def test_unaccepted_goal_completion_is_private_until_resume(tmp_path, cancel):
    from fake_providers import FakeChat
    from freehand.runtime.agent import Cancelled

    def reject(request):
        if cancel:
            a.cancel()
        return "error", 403, {"error": {"message": "rejected"}}

    job = {"command": "echo evidence; exit 17", "background": True}
    server = FakeChat([{"tool_calls": [("bash", job)]}, reject, {"content": "unrelated"},
                       {"tool_calls": [("update_goal", {"status": "complete"})]}, {"content": "done"}])
    try:
        h = make_session(tmp_path, server.url, provider="openai-chat")
        a = start(h)

        def wait(kind, data):
            if kind == "tool_end":
                with a._inbox_lock:
                    assert a._inbox_lock.wait_for(lambda: a._finished, timeout=6)

        a.observer = wait
        if cancel:
            with pytest.raises(Cancelled):
                a.submit("test", goal="check")
        else:
            assert a.submit("test", goal="check")[0] == "error"
        header = "background bash t001_c1 completed"
        assert header in str(server.requests[1]) and "[exit 17" in str(server.requests[1])
        assert header not in str(transcript(h)) and header not in str(a.items)
        start(h).submit("unrelated")
        assert header not in str(server.requests[2]) and "exit 17," not in str(server.requests[2])
        start(h).submit("/goal resume", goal="resume")
        assert "t001_c1: exit 17" in str(server.requests[3]) and not a.recovery.path.exists()
        assert len(server.requests) == 5
    finally:
        server.close()


def test_empty_retry_cannot_acknowledge_the_next_page(tmp_path):
    server = FakeResponses([[], [say("retried")], [say("next")]])
    try:
        h = make_session(tmp_path, server.url)
        a = start(h)
        a._sleep = lambda _: None
        a.recovery.operations = {f"t001_c{k}": {"id": f"{k:032x}", "state": "unknown"} for k in range(1, 14)}
        a.recovery.save()
        a.submit("look")
        first, retry = (request["input"] for request in server.requests)
        assert first == retry and "t001_c12:" in str(first) and "t001_c13:" not in str(first)
        assert set(a.recovery.operations) == {"t001_c13"}
        start(h).submit("next")
        assert "t001_c13:" in str(server.requests[-1]["input"]) and not a.recovery.path.exists()
    finally:
        server.close()


@pytest.mark.parametrize("moved", [True, False])
@pytest.mark.parametrize("copied", [True, False])
def test_saved_batch_survives_prefix_edit_and_rejection_once(tmp_path, moved, copied):
    from fake_providers import FakeChat

    reject = ("error", 422, {"error": {"message": "messages.1.content: invalid type"}})
    server = FakeChat([{"tool_calls": [("bash", {"command": "echo once >> effects; echo proof"})]},
                       reject, {"content": "accepted"}, {"content": "later"}])
    try:
        h = make_session(tmp_path, server.url, provider="openai-chat")
        crash(h, "transcript" if copied else "before_copy")
        items = transcript(h)
        if moved:
            items.insert(0, {"role": "user", "content": "changed prefix"})
        else:
            items[0]["content"] = "changed prefix"
        (h / "transcript.json").write_text(json.dumps(items))
        assert start(h).submit("continue")[0] == "replied"
        start(h).submit("later")
        assert len(server.requests) == 4
        for n, request in enumerate(server.requests[1:]):
            messages = request["messages"]
            assert ("changed prefix" in str(messages)) == (n == 0)
            assert sum(bool(item.get("tool_calls")) for item in messages) == 1
            result, = [item for item in messages if item["role"] == "tool"]
            assert "proof" in result["content"] and "exit 0" in result["content"]
        assert (tmp_path / "work/effects").read_text().splitlines() == ["once"]
    finally:
        server.close()


@pytest.mark.parametrize("cut", ["before_copy", "transcript"])
def test_moving_a_saved_exchange_does_not_append_a_duplicate(tmp_path, cut):
    server = FakeResponses([[say("warm")], [call("bash", 1, command="echo once >> effects")], [say("done")]])
    try:
        h = make_session(tmp_path, server.url)
        start(h).submit("first")
        crash(h, cut)
        items = transcript(h)[1:]
        (h / "transcript.json").write_text(json.dumps(items))
        start(h).submit("continue")
        for context in [server.requests[-1]["input"], transcript(h)]:
            assert sum(item.get("type") == "function_call_output" for item in context) == 1
            assert "first" not in str(context)
        assert (tmp_path / "work/effects").read_text().splitlines() == ["once"]
    finally:
        server.close()


@pytest.mark.parametrize("goal_tool", [False, True])
def test_reserved_id_survives_crash_before_log_creation(tmp_path, goal_tool):
    final = [say("done"), call("update_goal", 3, status="complete")]
    followup = [final] if goal_tool else [[call("bash", 2, command="echo new")], final]
    server = FakeResponses([[say("warm")], [call("bash", 1, command="touch forbidden")], *followup])
    try:
        h = make_session(tmp_path, server.url)
        a = start(h)
        a.submit("warm")
        high = a.out_dir / "t999_c1.txt"
        high.write_text("original")
        crash(h, "tool_start")
        b = start(h)
        assert b.submit("again", goal="resume")[0] == "replied"
        assert "t1000_c1: not started" in str(server.requests[2])
        assert high.read_text() == "original" and not (tmp_path / "work/forbidden").exists()
        assert not (a.out_dir / "t1000_c1.txt").exists()
        if not goal_tool:
            assert "new" in (a.out_dir / "t1001_c1.txt").read_text()
        assert b.read_goal()["steps"] == 1 + len(followup)
        assert b.meta["model_calls"] == len(server.requests) == 2 + len(followup)
    finally:
        server.close()


@pytest.mark.parametrize("empty", [False, True])
def test_unseen_page_prevents_goal_completion_without_overrunning_steps(tmp_path, empty):
    complete = [say("done"), call("update_goal", 1, status="complete")]
    server = FakeResponses(([[]] if empty else []) + [complete, complete])
    try:
        h = make_session(tmp_path, server.url)
        a = start(h)
        a._sleep = lambda _: None
        scope = "e" * 32
        a.save_goal(dict(worker_scope=scope, objective="review", status="paused", steps=1))
        a.recovery.operations = {f"t001_c{k}": dict(id=f"{k:032x}", state="finished", exit_code=k, scope=scope)
                                 for k in range(1, 14)}
        a.recovery.save()
        steps = 2 if empty else 1
        assert a.submit("resume", goal=f"resume --steps {steps}")[0] == "stopped_goal_limit"
        assert a.read_goal()["status"] == "paused" and len(server.requests) == steps
        assert "t001_c13:" not in str(server.requests) and "more pending" in str(server.requests[0])
        assert set(a.recovery.operations) == {"t001_c13"}
        assert "Inspect pending background results" in str(transcript(h))
        b = start(h)
        b.submit("again", goal="resume")
        assert "t001_c13: exit 13" in str(server.requests[-1]) and len(server.requests) == steps + 1
        assert b.read_goal()["status"] == "complete" and not b.recovery.path.exists()
    finally:
        server.close()


def test_chat_input_override_does_not_acknowledge_work(tmp_path):
    from fake_providers import FakeChat

    override = [{"role": "user", "content": "explicit override"}]
    server = FakeChat([{"content": "ok"}, {"content": "received"}])
    try:
        h = make_session(tmp_path, server.url, provider="openai-chat", request_extra={"messages": override})
        a = start(h)
        a.recovery.operations = {"t001_c1": dict(id="b" * 32, state="finished", exit_code=17)}
        a.recovery.interrupt(None, neutral=True)
        a.submit("question")
        assert server.requests[0]["messages"] == override
        assert a.recovery.path.exists()
        b = start(h)
        b.cfg["request_extra"] = {"temperature": 0.2}
        b.submit("next")
        assert "t001_c1: exit 17" in str(server.requests[-1]) and "previous run was stopped" in str(server.requests[-1])
        assert not b.recovery.path.exists()
    finally:
        server.close()


def test_pre_scope_goal_recovers_lead_budget_after_crash(tmp_path):
    server = FakeResponses([[say("warm")], [say("interrupted")]])
    try:
        h = make_session(tmp_path, server.url)
        a = start(h)
        a.submit("warm")
        a.save_goal(dict(objective="old", status="paused", steps=1, tokens_used=150, token_budget=300))
        crash(h, "legacy")
        b = start(h)
        goal = b.read_goal()
        assert goal["tokens_used"] == 301 and goal["steps"] == 2 and "worker_scope" not in goal
        with pytest.raises(ValueError, match="Already used 301"):
            b.submit("again", goal="resume")
        assert len(server.requests) == 2
    finally:
        server.close()


def test_pre_scope_goal_keeps_its_receipts_but_still_reports_session_worker_totals(tmp_path):
    server = FakeResponses([[call("bash", 1, command="exit 19", background=True)], [say("ordinary")],
                            [call("get_goal", 2)], [say("done"), call("update_goal", 3, status="complete")]])
    try:
        h = make_session(tmp_path, server.url)
        a = start(h)
        a.save_goal(dict(objective="old", status="paused", steps=1))

        def wait(kind, data):
            if kind == "tool_end":
                with a._inbox_lock:
                    assert a._inbox_lock.wait_for(lambda: a._finished, timeout=6)

        a.observer = wait
        a.submit("resume", goal="resume --steps 1")
        key = "t001_c1: exit 19"
        assert key in a.goal_status()
        start(h).submit("ordinary")
        assert key not in str(server.requests[1]["input"])
        b = start(h)
        b.submit("resume", goal="resume --steps 2")
        assert key in str(server.requests[2]["input"]) and not b.recovery.path.exists()
        assert "recovery_scope" not in str(transcript(h))
        result = next(i["output"] for i in transcript(h) if i.get("type") == "function_call_output"
                      and i["call_id"] == "call_get_goal_2")
        assert json.loads(result)["worker_usage"]["scope"] == "session"
    finally:
        server.close()


@pytest.mark.parametrize("cut", ["new_edit", "before_copy", "transcript"])
def test_removed_reasoning_cannot_erase_a_new_edit_or_duplicate_a_batch(tmp_path, cut, monkeypatch):
    h = make_session(tmp_path, "http://127.0.0.1:1")
    a = start(h)
    old = {"type": "reasoning", "id": "same", "summary": [], "encrypted_content": "old"}
    a.items = [a.provider.user([{"type": "input_text", "text": "first"}]), old]
    a.save_state()
    new = {**old, "encrypted_content": "new"}
    response = {"status": "completed", "output": [new, call("bash", 1, command="echo once >> effects")],
                "input_transformations": [{"type": "reasoning", "id": "same", "action": "removed"}],
                "usage": {"input_tokens": 180, "output_tokens": 20}}
    responses = iter([response, {"status": "completed", "output": [say("done")]}])
    monkeypatch.setattr(a, "call_model", lambda: next(responses))
    if cut == "new_edit":
        def edit(kind, data):
            if kind == "tool_end":
                items = transcript(h)
                items[1]["encrypted_content"] = "revised"
                (h / "transcript.json").write_text(json.dumps({"items": items}))
        a.observer = edit
        assert a.submit("second") == ("replied", "done")
    else:
        save = a.save_transcript

        def interrupt(*args, **kwargs):
            if a.recovery.batch:
                save(good=cut == "transcript")
                raise OSError("interrupted save")
            save(*args, **kwargs)

        monkeypatch.setattr(a, "save_transcript", interrupt)
        with pytest.raises(OSError, match="interrupted save"):
            a.submit("second")
        b = start(h)
        monkeypatch.setattr(b, "call_model", lambda: next(responses))
        assert b.submit("resume") == ("replied", "done")
        assert b.meta["input_tokens"] == 180 and b.meta["output_tokens"] == 20
    items = transcript(h)
    assert [item["encrypted_content"] for item in items if item["type"] == "reasoning"] == (
        ["revised", "new"] if cut == "new_edit" else ["new"])
    assert sum(item["type"] == "function_call_output" for item in items) == 1
    assert (tmp_path / "work/effects").read_text().splitlines() == ["once"]
