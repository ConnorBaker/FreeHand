"""Abrupt process death, not just Cancelled: the next client sees only files, never a live Agent."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from fake_providers import FakeChat
from fakes import FakeResponses, call, make_session, meta, say, transcript
from freehand.runtime.agent import Agent, Cancelled, ModelError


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
a.submit("start", goal="test")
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


@pytest.fixture
def scripted(tmp_path, request):
    def create(script, **config):
        server = FakeChat(script) if config.get("provider") == "openai-chat" else FakeResponses(script)
        request.addfinalizer(server.close)
        return make_session(tmp_path, server.url, **config), server

    return create


def test_one_commit_retires_the_batch_and_delivered_receipts_together(scripted, monkeypatch):
    h, _ = scripted([[call("bash", 1, command="true")], [say("done")]])
    a = start(h)
    a.recovery.interrupt(None, neutral=True)
    snapshots, writes = [], []
    save = a.recovery.save

    def record():
        save()
        snapshots.append((bool(a.recovery.batch), bool(a.recovery.markers)))
        if a.recovery.path.exists():
            writes.append(a.recovery.path.read_bytes())

    monkeypatch.setattr(a.recovery, "save", record)
    assert a.submit("continue") == ("replied", "done")
    assert len(set(writes)) == len(writes)  # no duplicate write for the completed foreground reply
    assert (True, True) in snapshots and snapshots[-1] == (False, False)
    assert (False, True) not in snapshots and not a.recovery.path.exists()


@pytest.mark.parametrize("cut", ["tool_start", "dispatch", "journal", "tool_end", "transcript"])
def test_hard_exit_does_not_repeat_or_invent_results(tmp_path, scripted, cut):
    h, server = scripted([[say("warm")], [call("bash", 1, command="echo one >> effects; echo evidence"),
                                          call("bash", 2, command="echo two >> effects; echo other")],
                          [say("ordinary")], [say("again")]])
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


def test_missing_background_output_preserves_known_exit_before_goal_completion(scripted):
    job = call("bash", 1, command="echo evidence; exit 17", background=True)
    h, server = scripted([[job], [say("waiting")], [call("update_goal", 2, status="complete")], [say("done")]])
    a = start(h)
    a.post_bash_hook = lambda *_: (a.out_dir / "t001_c1.txt").unlink()
    assert a.submit("check", goal="check") == ("replied", "done")
    deliveries = [i["content"][0]["text"] for i in server.requests[2]["input"]
                  if i.get("role") == "user" and i["content"][0]["text"].startswith("[background bash ")]
    assert len(deliveries) == 1 and "[exit 17; recorded output unavailable]" in deliveries[0]
    assert a.read_goal()["status"] == "complete" and not a.recovery.operations


def test_unavailable_output_keeps_timeout_and_cleanup_warnings(tmp_path):
    a = Agent(tmp_path)
    op = dict(header=12, exit_code=-15, duration=2, timeout=2, killed=True, cleanup_unverified=True)
    a.recovery.operations["t001_c1"] = op
    result = a.recovered_output("t001_c1", op)
    assert "[exit -15; recorded output unavailable]" in result
    assert "[killed after 2s timeout]" in result and "[descendant cleanup unverified]" in result


def test_recovery_respects_an_offline_edit_and_missing_output(scripted):
    h, server = scripted([[call("bash", 1, command="echo proof; exit 15")], [say("ok")]])
    crash(h, "journal")
    (h / "log/outputs/t001_c1.txt").unlink()
    (h / "transcript.json").write_text(json.dumps([say("edited")]))
    start(h).submit("look")
    assert "edited" in str(server.requests[-1]["input"])
    assert "exit 15; recorded output unavailable" in str(server.requests[-1]["input"])


def test_pause_during_batch_reports_only_to_matching_goal_and_survives_edit(tmp_path, scripted):
    h, server = scripted([[call("bash", 1, command="echo never-promote; exit 17", background=True),
                           call("bash", 2, command="echo skipped"), call("bash", 3, command="touch forbidden")],
                          [say("unrelated")], [call("update_goal", 4, status="complete")], [say("finished")]])
    a = start(h)

    def stop(kind, data):
        if kind == "tool_start" and data["args"]["command"] == "echo skipped":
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


def test_rejected_completion_delivery_remains_pending_for_new_client(scripted):
    h, server = scripted([[call("bash", 1, command="echo evidence; exit 17", background=True)], [say("got it")]])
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


def test_delivered_completion_never_resurrected_by_edit(scripted):
    h, server = scripted([[call("bash", 1, command="echo done", background=True)], [say("ok")], [say("ok")]])
    a = start(h)
    a.submit("test")
    assert not a.recovery.path.exists()
    (h / "transcript.json").write_text(json.dumps([say("edited")]))
    start(h).submit("new")
    assert "t001_c1" not in str(server.requests[-1]["input"])


def test_interrupt_without_tool_survives_restart_and_is_request_local(scripted):
    h, server = scripted([[say("resumed")], [say("done")]])
    a = start(h)

    def interrupt():
        raise Cancelled()

    a.call_model = interrupt
    with pytest.raises(Cancelled):
        a.submit("stop")
    assert not server.requests
    start(h).submit("next")
    start(h).submit("again")
    assert "interrupted your previous turn" in str(server.requests[0]["input"])
    assert "interrupted your previous turn" not in str(server.requests[1]["input"]) + str(transcript(h))
    assert not a.recovery.path.exists()


@pytest.mark.parametrize("cancel", [True, False])
def test_unaccepted_goal_completion_is_private_until_resume(scripted, cancel):
    def reject(request):
        if cancel:
            a.cancel()
        return "error", 403, {"error": {"message": "rejected"}}

    job = {"command": "echo evidence; exit 17", "background": True}
    h, server = scripted([{"tool_calls": [("bash", job)]}, reject, {"content": "unrelated"},
                          {"tool_calls": [("update_goal", {"status": "complete"})]}, {"content": "done"}],
                         provider="openai-chat")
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


def test_empty_retry_cannot_acknowledge_the_next_page(scripted):
    h, server = scripted([[], [say("retried")], [say("next")]])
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


@pytest.mark.parametrize("moved, copied", [(True, False), (False, True)])
def test_saved_batch_survives_prefix_edit_and_rejection_once(tmp_path, scripted, moved, copied):
    reject = ("error", 422, {"error": {"message": "messages.1.content: invalid type"}})
    h, server = scripted([{"tool_calls": [("bash", {"command": "echo once >> effects; echo proof"})]},
                          reject, {"content": "accepted"}, {"content": "later"}], provider="openai-chat")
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


def test_moving_a_saved_exchange_does_not_append_a_duplicate(tmp_path, scripted):
    h, server = scripted([[say("warm")], [call("bash", 1, command="echo once >> effects")], [say("done")]])
    start(h).submit("first")
    crash(h, "before_copy")
    items = transcript(h)[1:]
    (h / "transcript.json").write_text(json.dumps(items))
    start(h).submit("continue")
    for context in [server.requests[-1]["input"], transcript(h)]:
        assert sum(item.get("type") == "function_call_output" for item in context) == 1
        assert "first" not in str(context)
    assert (tmp_path / "work/effects").read_text().splitlines() == ["once"]


@pytest.mark.parametrize("goal_tool", [False, True])
def test_reserved_id_survives_crash_before_log_creation(tmp_path, scripted, goal_tool):
    final = [say("done"), call("update_goal", 3, status="complete")]
    followup = [final] if goal_tool else [[call("bash", 2, command="echo new")], final]
    h, server = scripted([[say("warm")], [call("bash", 1, command="touch forbidden")], *followup])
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


@pytest.mark.parametrize("empty", [False, True])
def test_unseen_page_prevents_goal_completion_without_overrunning_steps(scripted, empty):
    complete = [say("done"), call("update_goal", 1, status="complete")]
    h, server = scripted(([[]] if empty else []) + [complete, complete])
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


def test_chat_input_override_does_not_acknowledge_work(scripted):
    override = [{"role": "user", "content": "explicit override"}]
    h, server = scripted([{"content": "ok"}, {"content": "received"}],
                         provider="openai-chat", request_extra={"messages": override})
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


def test_pending_prefix_and_crash_after_journal_keep_the_exchange_once(tmp_path, scripted):
    reject = ("error", 422, {"error": {"message": "messages.1.content: invalid type"}})
    h, server = scripted([{"tool_calls": [("bash", {"command": "echo once >> effects; echo proof"})]},
                          reject, {"content": "ok"}], provider="openai-chat")
    start(h).add_user_context("base")
    (h / "transcript.json").write_text(json.dumps([{"role": "user", "content": "edit"}]))
    crash(h, "journal")
    # Another edit before restart must roll back to the accepted first edit and recovered command.
    (h / "transcript.json").write_text(json.dumps([*transcript(h), {"role": "user", "content": "second edit"}]))
    assert start(h).submit("again") == ("replied", "ok")
    sent = server.requests[-1]["messages"]
    result, = [item for item in sent if item["role"] == "tool"]
    assert "proof" in result["content"] and (tmp_path / "work/effects").read_text() == "once\n"
    assert sum(bool(item.get("tool_calls")) for item in sent) == 1
    users = [item["content"] for item in sent if item["role"] == "user"]
    assert "edit" in users and "second edit" not in users and sum(text.startswith("start\n") for text in users) == 1


def test_second_tool_edit_rolls_back_only_the_unaccepted_prefix(scripted):
    h, _ = scripted([])
    a = start(h)
    replies = iter([call("bash", 1, command="true"), call("bash", 2, command="true"), None, say("ok")])

    def respond():
        reply = next(replies)
        if not reply:
            raise ModelError(400, "invalid second edit")
        return {"status": "completed", "output": [reply]}

    def edit(kind, data):
        if kind == "tool_end":
            (h / "transcript.json").write_text(json.dumps([*transcript(h), say(f"edit {a.meta['turn']}")]))

    a.call_model, a.observer = respond, edit
    assert a.submit("test") == ("replied", "ok")
    restored = transcript(h)
    assert say("edit 1") in restored and say("edit 2") not in restored
    assert [i.get("call_id") for i in restored if i.get("type") == "function_call_output"] == [
        "call_bash_1", "call_bash_2"]
