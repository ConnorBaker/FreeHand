"""Session goals: use real loop, tool pairing and persistence with scripted local providers only."""
from __future__ import annotations

import json

import pytest

from fake_providers import FakeAnthropic, FakeChat, text, tool_use
from fakes import FakeResponses, call, make_session, say, transcript
from freehand import control, session, ui
from freehand.runtime import goals, providers
from freehand.runtime.agent import USAGE_LIMIT_CODE, Agent, Cancelled, ModelError
from repl_driver import Driver, wait_until
from test_server import Client


def complete(n=1):
    return call("update_goal", n, status="complete", reason="All tests passed.")


def start(tmp_path, srv, **config):
    agent = Agent(make_session(tmp_path, srv.url, **config))
    agent.log_to_stderr = False
    agent.start()
    return agent


@pytest.fixture
def srv():
    fake = FakeResponses([])
    yield fake
    fake.close()


def test_goal_tools_continuation_final_report_and_return_to_normal(tmp_path, srv):
    srv.script = [[say("Drafted it.")], [call("get_goal", 1)],
                  [call("bash", 2, command="printf 'done' > result")], [complete(3)],
                  [say("Finished.")], [say("Ordinary answer.")]]
    a = start(tmp_path, srv)
    assert a.submit("/goal write and test", goal="write and test") == ("replied", "Finished.")
    assert (tmp_path / "work" / "result").read_text() == "done"
    assert len(srv.requests) == 5
    assert all([t["name"] for t in r["tools"]] == ["bash", "get_goal", "update_goal"] for r in srv.requests[:4])
    assert srv.requests[4]["tools"] == []
    assert "goal turn 2" in json.dumps(srv.requests[1]["input"])
    tools = [i for i in transcript(a.h) if i.get("type") == "function_call_output"]
    state = json.loads(tools[0]["output"])
    assert state["objective"] == "write and test" and state["status"] == "active"
    assert state["tokens_used"] == 301 and "worker_scope" not in state
    assert not state.get("token_budget") and not state.get("step_budget")
    assert json.loads(tools[-1]["output"])["status"] == "complete"
    assert a.read_goal()["tokens_used"] == 760
    assert a.read_goal()["status"] == "complete" and a.read_goal()["steps"] == 5
    assert not a.provider.open_calls(a.items) and a.active_goal is None
    assert a.submit("unrelated") == ("replied", "Ordinary answer.")
    assert len(srv.requests) == 6 and [t["name"] for t in srv.requests[-1]["tools"]] == ["bash"]
    assert "No unfinished goal" in a.goal_command("resume", False, a.cancel)


@pytest.mark.parametrize("provider", [providers.CHAT, providers.ANTHROPIC])
def test_non_responses_providers(tmp_path, provider):
    if provider == providers.CHAT:
        fake = FakeChat([{"tool_calls": [("update_goal", {"status": "complete"})]}, {"content": "Done"}])
    else:
        fake = FakeAnthropic([[tool_use("update_goal", 1, status="complete")], [text("Done")]])
    try:
        a = start(tmp_path, fake, provider=provider)
        a.credentials = lambda force_refresh=False: ("test-key", "api_key")
        assert a.submit("/goal verify", goal="verify") == ("replied", "Done")
        assert a.read_goal()["status"] == "complete" and not a.provider.open_calls(a.items)
        assert not fake.requests[-1]["tools"] and len(fake.requests) == 2
    finally:
        fake.close()


def test_bad_options_never_send_a_message_or_replace_a_goal(tmp_path, srv):
    a = start(tmp_path, srv)
    saved = {"objective": "Do not lose this", "status": "paused", "steps": 6, "worker_scope": "a" * 32}
    a.save_goal(saved)
    for bad in ("--steps 0 test", "--steps -4 test", "--steps 10", "--tokens x test", "--unknown 10 test",
                "resume --tokens", "resume --steps 3 something", "--steps 5 --steps 6 test", "--derive",
                "--derive --derive task", "--derive resume", "resume --derive task"):
        assert "Use /goal" in a.goal_command(bad, False, a.cancel), bad
    assert not srv.requests and a.read_goal() == saved


def test_step_budget_resume_edit_and_clear_with_session_lock(tmp_path, srv):
    srv.script = [[say("Draft")], [say("More")], [say("hello")], [say("Another")], [say("Next")],
                  [complete()], [say("Done")]]
    a = start(tmp_path, srv)
    arg = '--steps 2 Work with "quotes"\nand spaces'
    assert a.submit("/goal " + arg, goal=arg)[0] == "stopped_goal_limit"
    assert len(srv.requests) == 2 and a.read_goal()["status"] == "paused"
    assert a.read_goal()["objective"] == 'Work with "quotes"\nand spaces'
    assert "goal turn 3" not in str(transcript(a.h))
    b = Agent(a.h)
    b.start()
    assert b.submit("question") == ("replied", "hello") and len(srv.requests) == 3
    assert a.read_goal()["tokens_used"] == 301
    assert "unfinished" in b.goal_command("replace it", False, b.cancel)
    assert "edited" in b.goal_command("edit updated objective", False, b.cancel)
    assert b.submit("/goal resume", goal="resume")[0] == "stopped_goal_limit"
    assert "updated objective" in str(srv.requests[3]["input"][-1])
    assert len(srv.requests) == 5 and b.read_goal()["steps"] == 4
    assert b.submit("/goal resume --steps unlimited", goal="resume --steps unlimited") == ("replied", "Done")
    assert not a.read_goal()["step_budget"] and a.read_goal()["steps"] == 6
    with b._session_lock():
        assert "already running" in a.goal_command("clear", False, a.cancel)
    assert "cleared" in a.goal_command("clear", False, a.cancel)
    assert not b.read_goal() and len(srv.requests) == 7


def test_token_budget_is_checked_again_between_commands_in_one_reply(tmp_path, srv, monkeypatch):
    srv.script = [[call("bash", 1, command="true"), call("bash", 2, command="touch forbidden")]]
    a = start(tmp_path, srv)
    run = a.tool_bash

    def with_keepalive(args, k):
        result = run(args, k)
        a.account({"usage": {"input_tokens": 100}}, keepalive=True)
        return result

    monkeypatch.setattr(a, "tool_bash", with_keepalive)
    assert a.submit("/goal task", goal="--tokens 200 task")[0] == "stopped_goal_budget"
    assert a.read_goal()["tokens_used"] == 250 and not (tmp_path / "work" / "forbidden").exists()
    assert a.items[-1]["output"] == "Token budget reached. No further commands were run."
    assert not a.provider.open_calls(a.items)


def test_token_budget_counts_uncached_input_and_output_across_resumes(tmp_path, srv):
    srv.script = [[call("get_goal", 1)], [call("bash", 2, command="touch forbidden")],
                  [say("Other work")], [complete()], [say("Finished")]]
    a = start(tmp_path, srv)
    assert a.submit("/goal --tokens 300 task", goal="--tokens 300 task")[0] == "stopped_goal_budget"
    assert a.read_goal()["tokens_used"] == 301 and a.read_goal()["status"] == "budget_limited"
    assert "remaining_tokens" in str(srv.requests[1]["input"])
    assert not (tmp_path / "work" / "forbidden").exists() and not a.provider.open_calls(a.items)
    assert a.submit("other") == ("replied", "Other work")
    assert "higher total" in a.goal_command("resume", False, a.cancel)
    assert a.goal_command("resume --tokens 700", False, a.cancel) is None
    assert a.submit("/goal resume --tokens 700", goal="resume --tokens 700") == ("replied", "Finished")
    assert a.read_goal()["tokens_used"] == 301 + 153 + 154 and a.read_goal()["token_budget"] == 700
    assert "608/700 tokens" in a.goal_status()


@pytest.mark.parametrize("cfg, count", [({"max_turns": 2}, 2), ({"max_cost_usd": 0.001}, 1)])
def test_session_limits_are_never_overridden(tmp_path, srv, cfg, count):
    srv.script = [[say("First")], [say("Second")], [say("Should not run")]]
    a = start(tmp_path, srv, **cfg)
    status, note = a.submit("/goal --steps unlimited test", goal="--steps unlimited test")
    assert status.startswith("stopped_max_") and a.read_goal()["status"] == "paused"
    assert len(srv.requests) == count and note.count("Goal paused") == 1

    def exhausted():
        return {"status": "incomplete", "incomplete_details": {"reason": "context_window_exceeded"},
                "output": [say("partial")], "usage": {"input_tokens": 200, "output_tokens": 20}}

    other = start(tmp_path / "exhausted", srv)
    other.call_model = exhausted
    other.compact_context = lambda *, force=False: pytest.fail("summary after limit") if force else False
    assert other.submit("work", goal="--tokens 1 work")[0] == "stopped_goal_budget"
    assert other.read_goal()["status"] == "budget_limited" and "partial" not in str(other.items)
    assert other.submit("resume", goal="resume --tokens unlimited --steps 1")[0] == "stopped_goal_limit"


def test_three_turn_blocker_audit_and_fresh_resume(tmp_path, srv):
    srv.script = [[call("update_goal", n, status="blocked", reason="Need a decision.")] for n in range(4)]
    srv.script += [[complete(5)], [say("Solved")]]
    a = start(tmp_path, srv)
    assert a.submit("/goal test", goal="test")[0] == "stopped_goal_blocked"
    assert len(srv.requests) == 3 and a.read_goal()["status"] == "blocked"
    assert a.submit("/goal resume", goal="resume") == ("replied", "Solved")
    assert len(srv.requests) == 6 and a.read_goal()["status"] == "complete"


@pytest.mark.parametrize("failure", [False, True])
def test_repeated_non_progress_pauses_and_never_claims_success(tmp_path, srv, failure):
    a = start(tmp_path, srv)
    srv.script = [[call("bash", k, command="false", description=str(k))] if failure else [say("still going")]
                  for k in range(4)]
    status, note = a.submit("/goal test", goal="test")
    assert len(srv.requests) == 3 and status == "stopped_goal_stalled" and "No progress" in note
    assert a.read_goal()["status"] == "paused" and not a.provider.open_calls(a.items)


def test_missing_log_does_not_turn_a_successful_poll_into_a_stall(tmp_path, srv):
    a = start(tmp_path, srv)
    for code in (0, 1):
        run = goals.Run(a, "check")
        result = a._bash_output(a.out_dir / "missing.txt", 0, code, 1.0, None)
        assert "unavailable" in result
        for n in range(3):
            assert run.stalled("", [("check", result)]) == (code == 1 and n == 2)


def test_unapproved_transition_and_post_completion_actions_cannot_run(tmp_path, srv):
    srv.script = [[call("update_goal", 1, status="complete", token_budget=3)],
                  [call("update_goal", 2, status="active")], [complete(3)], [call("bash", 4, command="touch bad")]]
    a = start(tmp_path, srv)
    a.submit("/goal test", goal="test")
    assert len(srv.requests) == 4 and not a.read_goal().get("token_budget")
    assert not (tmp_path / "work" / "bad").exists() and not a.provider.open_calls(a.items)


@pytest.mark.parametrize("error,status,goal_status", [
    (Cancelled(), None, "paused"), (ModelError(400, "failed"), "error", "paused"),
    (ModelError(429, "limit", USAGE_LIMIT_CODE), "stopped_usage_limit", "usage_limited"),
])
def test_cancel_and_errors_do_not_leak_into_next_turn(tmp_path, srv, error, status, goal_status):
    a = start(tmp_path, srv)
    original = a.call_model

    def fail():
        raise error

    a.call_model = fail
    if isinstance(error, Cancelled):
        with pytest.raises(Cancelled):
            a.submit("/goal test", goal="test")
    else:
        assert a.submit("/goal test", goal="test")[0] == status
    assert a.read_goal()["status"] == goal_status and a.active_goal is None
    assert a.goal_command("resume", False, a.cancel) is None
    a.call_model = original
    srv.script = [[say("Hi")]]
    assert a.submit("hi") == ("replied", "Hi") and len(srv.requests) == 1


def test_repl_only_one_budget_pause_then_edit_and_resume(tmp_path, srv):
    session.save_setting("api_base", srv.url)
    srv.script = [[say("draft")], [complete()], [say("Finished")]]
    drv = Driver(session.create(tmp_path, interactive=True), tmp_path)
    try:
        drv.turn("/goal --steps 1 Verify work")
        assert drv.out.count("Step budget reached") == 1 and "stopped_goal_limit" not in drv.out
        drv.send("/goal edit\r")
        wait_until(lambda: drv.app.prompt.buffer.text == "/goal edit Verify work", what="edit objective")
        drv.send(" again\r")
        wait_until(lambda: "Goal edited" in drv.out)
        assert len(srv.requests) == 1
        drv.turn("/goal resume --steps 2")
        assert "Goal complete" in drv.out and "Verify work again" in str(srv.requests[1]["input"])
    finally:
        drv.quit()


def test_repl_goal_pause_status_resume_and_literal(tmp_path, srv):
    srv.script = [[call("bash", 1, command="sleep 20")], [complete()], [say("Fixed")], [say("Literal")]]
    session.save_setting("api_base", srv.url)
    d = session.create(tmp_path, interactive=True)
    drv = Driver(d, tmp_path)
    assert "/goal" in ui.COMMANDS
    drv.send("/goal\r")
    wait_until(lambda: "No goal set" in drv.out, what="local status")
    drv.send("/goal Fix tests\r")
    wait_until(lambda: drv.app.agent._proc is not None, what="working on goal")
    drv.send("/goal status\r")
    wait_until(lambda: "Goal active" in drv.out, what="live goal status")
    drv.send("/goal pause\r")
    drv.wait_idle(timeout=5)
    assert drv.app.agent.read_goal()["status"] == "paused" and len(srv.requests) == 1
    drv.quit()
    drv = Driver(d, tmp_path)
    drv.turn("/goal resume")
    assert "Goal complete" in drv.out and len(srv.requests) == 3
    assert not Agent(session.fork(d)).read_goal()
    drv.send("/goal clear\r")
    wait_until(lambda: "Goal cleared" in drv.out)
    drv.turn(" /goal literal")
    assert len(srv.requests) == 4 and not drv.app.agent.read_goal()
    drv.quit()


@pytest.fixture
def web_goal(tmp_path, srv):
    client = Client(tmp_path / "project")
    try:
        session.save_setting("api_base", srv.url)
        session.set_trust(client.hub.cwd, True)
        sid = client.request("/api/sessions", {})[1]["id"]

        def command(text, **options):
            return client.request(f"/api/sessions/{sid}/message", {"text": text, **options})[1]

        yield client, client.hub.controller(sid), command
    finally:
        client.close()


def test_web_lists_and_runs_goal_but_never_expands_a_macro_into_one(web_goal, isolated_home, srv):
    client, c, command = web_goal
    srv.script = [[complete()], [say("Done")], [say("Not a command")]]
    commands = isolated_home / "commands"
    commands.mkdir(parents=True)
    (commands / "goal.md").write_text("Shadowed")
    (commands / "other.md").write_text("/goal not a command")
    matches = [cmd for cmd in client.request("/api/commands")[1]["commands"] if cmd["name"] == "goal"]
    assert len(matches) == 1 and matches[0]["kind"] == "builtin"
    assert command("/goal verify")["result"] == "started"
    wait_until(lambda: not c.busy, what="web goal")
    assert "Goal complete" in command("/goal")["note"]
    assert [e["status"] for e in control.history(c.dir) if e["type"] == "goal"] == ["active", "complete"]
    assert command("/goal clear")["result"] == "notice"
    assert command("/other")["result"] == "started"
    wait_until(lambda: not c.busy)
    assert not c.agent.read_goal() and len(srv.requests) == 3


def test_refusal_ends_goal_without_retry(tmp_path, srv):
    refusal = {"type": "message", "role": "assistant", "content": [{"type": "refusal", "refusal": "declined"}]}
    srv.script = [[refusal]]
    a = start(tmp_path, srv)
    a.submit("/goal test", goal="test")
    assert a.read_goal()["status"] == "blocked" and len(srv.requests) == 1
    assert a.active_goal is None


def test_goal_recovers_usage_only_for_the_same_scope_and_without_rollback(tmp_path):
    path = tmp_path / "goal.json"
    saved = dict(objective="Verify", steps=2, tokens_used=100, status="paused", worker_scope="a" * 32)
    path.write_text(json.dumps(saved))
    newer = dict(worker_scope=saved["worker_scope"], steps=3, tokens_used=120)
    assert goals.read(path, newer) == {**saved, **newer}
    for other in (dict(newer, worker_scope="b" * 32), dict(newer, steps=1), dict(newer, tokens_used=90)):
        assert goals.read(path, other) == saved
    path.write_text(json.dumps(dict(saved, worker_scope="invalid")))
    assert not goals.read(path, newer)


def test_reopened_running_checkpoint_needs_an_explicit_resume(tmp_path):
    a = Agent(tmp_path)
    for status in ("active", "checking"):
        a.save_goal({"objective": "A task", "steps": 3, "worker_scope": "a" * 32, "status": status})
        b = Agent(tmp_path)
        with a._session_lock():
            assert f"Goal {status}" in b.goal_status()
        assert "Goal paused" in b.goal_status() and "/goal resume" in b.goal_status()
        assert b.active_goal is None and not b.meta["model_calls"]


def test_interrupted_final_report_does_not_restart_completed_goal(tmp_path, srv):
    a = start(tmp_path, srv)
    srv.script = [[complete()]]
    original = a.call_model

    def cancel_report():
        if a.active_goal.outcome:
            assert a.read_goal()["status"] == "complete"
            raise Cancelled
        return original()

    a.call_model = cancel_report
    with pytest.raises(Cancelled):
        a.submit("/goal work", goal="work")
    assert a.read_goal()["status"] == "complete" and not a.provider.open_calls(a.items)
    assert "No unfinished goal" in a.goal_command("resume", False, a.cancel)


def test_cancelled_empty_final_report_is_charged_before_the_goal_can_be_edited(tmp_path, srv):
    srv.script = [[complete()], []]
    a = start(tmp_path, srv)

    def cancel_retry(kind, data):
        if kind == "retry" and data["layer"] == "empty":
            a.cancel()

    a.observer = cancel_retry
    with pytest.raises(Cancelled):
        a.submit("finish", goal="--tokens 300 finish")
    b = Agent(a.h)
    assert b.start() and len(srv.requests) == 2
    saved = b.read_goal()
    assert saved["status"] == "complete" and saved["tokens_used"] == 301 and saved["steps"] == 2
    assert "edited" in b.goal_command("edit verify", False, b.cancel)
    assert "higher total" in b.goal_command("resume", False, b.cancel)
    assert b.goal_command("resume --tokens 500", False, b.cancel) is None


def test_explicit_user_limits_can_be_removed_without_losing_usage():
    saved = {"objective": "a task", "status": "budget_limited", "tokens_used": 70, "token_budget": 60,
             "step_budget": 2, "steps": 2, "worker_scope": "f" * 32}
    state, resume = goals.prepare("resume --tokens unlimited --steps unlimited", saved)
    assert resume and state["tokens_used"] == 70 and not state["step_budget"] and not state["token_budget"]
    assert saved["step_budget"] == 2 and saved["token_budget"] == 60


def test_goal_clock_counts_only_active_work(tmp_path, srv, monkeypatch):
    from types import SimpleNamespace
    clock = [100.0]
    monkeypatch.setattr(goals, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    def after_work(_):
        clock[0] += 11
        return [say("End of step")]

    srv.script = [after_work, after_work]
    a = start(tmp_path, srv)
    a.submit("/goal --steps 1 test", goal="--steps 1 test")
    assert a.read_goal()["time_used_seconds"] == 11
    clock[0] += 300
    a.submit("/goal resume", goal="resume")
    assert a.read_goal()["time_used_seconds"] == 22


def test_no_extra_report_when_complete_at_budget(tmp_path, srv):
    a = start(tmp_path, srv)
    srv.script = [[complete()]]
    assert a.submit("/goal --steps 1 work", goal="--steps 1 work") == ("replied", "All tests passed.")
    assert a.read_goal()["status"] == "complete" and len(srv.requests) == 1


def create(n=1, **kwargs):
    return call("create_goal", n, objective="Verify both files and run the suite", **kwargs)


def test_derived_goal_investigation_criteria_and_limits_survive_restart(tmp_path, srv):
    srv.script = [[call("bash", 1, command="echo inspected")], [create(2)], [say("Milestone")],
                  [call("get_goal", 3)], [complete(4)], [say("Both verified")]]
    a = start(tmp_path, srv)
    arg = "--steps 2 --derive --tokens 3000 Check both files; no deployment"
    assert a.submit("/goal " + arg, goal=arg)[0] == "stopped_goal_limit"
    saved = a.read_goal()
    assert saved["tokens_used"] == 301 and saved["steps"] == 2 and saved["status"] == "paused"
    assert saved["objective"] == "Check both files; no deployment" and "both files" in saved["criteria"]
    assert "unfinished" in a.goal_command("--derive replace", False, a.cancel)
    b = Agent(a.h)
    b.start()
    assert b.submit("/goal resume --steps 5", goal="resume --steps 5") == ("replied", "Both verified")
    assert b.read_goal()["token_budget"] == 3000 and b.read_goal()["steps"] == 6
    assert b.read_goal()["status"] == "complete" and not b.provider.open_calls(b.items)
    for i, req in enumerate(srv.requests):
        assert ("create_goal" in [t["name"] for t in req["tools"]]) == (i < 2)
    latest = [next(i for i in reversed(req["input"]) if i.get("role") == "user") for req in srv.requests[2:4]]
    for record in (b.goal_status(), *map(str, latest)):
        assert saved["objective"] in record and saved["criteria"] in record
    assert "worker_scope" not in str(transcript(b.h))
    assert "edited" in b.goal_command("edit New objective", False, b.cancel)
    assert "criteria" not in b.read_goal() and b.read_goal()["steps"] == 6


def test_create_goal_needs_explicit_authorization_and_cannot_raise_budgets(tmp_path, srv):
    srv.script = [[create()], [say("Ordinary")], [create(2)], [complete(3)], [say("Direct")],
                  [complete(4)], [create(5, token_budget=90000)], [create(6), call("get_goal", 7)],
                  [call("create_goal", 8, objective="  ")], [create(9)], [call("create_goal", 10, objective="weaker")],
                  [call("update_goal", 11, status="complete")], [complete(12)], [say("Verified")]]
    a = start(tmp_path, srv, max_turns=None)
    assert a.submit("ordinary task") == ("replied", "Ordinary") and not a.read_goal()
    assert a.submit("/goal Direct", goal="Direct") == ("replied", "Direct")
    assert not a.read_goal().get("criteria")
    arg = "--derive --tokens 10000 Do it"
    assert a.submit("/goal " + arg, goal=arg) == ("replied", "Verified")
    assert a.read_goal()["token_budget"] == 10000 and a.read_goal()["criteria"].startswith("Verify both")
    assert not a.provider.open_calls(a.items) and len(srv.requests) == 14
    sent = json.dumps(srv.requests[-1]["input"])
    for message in ("First call create_goal", "Budgets cannot be changed", "Call create_goal alone",
                    "No authorization to create", "Provide verification evidence"):
        assert message in sent


def test_repl_plain_create_directive_is_not_inferred_or_expanded(tmp_path, isolated_home, srv):
    session.save_setting("api_base", srv.url)
    commands = isolated_home / "commands"
    commands.mkdir(parents=True)
    (commands / "other.md").write_text("Create a goal: not authorized")
    srv.script = [[say("No")], [say("No")], [say("No")], [create()], [complete(2)], [say("Done")]]
    drv = Driver(session.create(tmp_path, interactive=True), tmp_path)
    try:
        for directive in ("Can you create a goal?", " /goal --derive literal", "/other"):
            drv.turn(directive)
            assert not drv.app.agent.read_goal()
        drv.turn("Create a goal: --steps 1 verify files")
        state = drv.app.agent.read_goal()
        assert state["status"] == "complete" and not state.get("step_budget")
        assert "verify files" in state["objective"] and state["criteria"]
    finally:
        drv.quit()


def test_web_derives_only_for_direct_messages_and_pauses_before_spending_more(web_goal, srv):
    _, c, command = web_goal
    srv.script = [[say("Answer")], [call("bash", 1, command="echo inspected")], [create(2)], [complete(3)]]
    for payload in ({"text": "Create a goal: example", "literal": True},
                    {"text": "/goal --derive --steps 1 Verify files"}, {"text": "/goal resume --steps 2"}):
        assert command(**payload)["result"] == "started"
        wait_until(lambda: not c.busy, what="web derivation")
    assert all(t["name"] != "create_goal" for t in srv.requests[0]["tools"])
    ordinary = {"bash", "request_user_input", "get_goal", "update_goal"}
    deriving = ordinary | {"create_goal"}
    assert [{t["name"] for t in r["tools"]} for r in srv.requests[1:]] == [deriving, deriving, ordinary]
    assert c.agent.read_goal()["status"] == "complete" and c.agent.read_goal()["steps"] == 3


def test_headless_worker_brief_cannot_authorize_a_goal(tmp_path, srv):
    srv.script = [[create()], [say("Done")]]
    a = start(tmp_path, srv)
    (a.h / "task.md").write_text("Create a goal: verify files")
    assert a.run() == 0
    assert all([t["name"] for t in r["tools"]] == ["bash"] for r in srv.requests)
    assert not a.read_goal()


def test_goal_live_meter_and_longer_silence_budget_are_request_only(tmp_path, srv):
    # Neither successful polls nor changed failures count as a stall. Make enough silent calls to
    # trigger the normal (non-goal) reminder and confirm the goal uses its own interval instead.
    srv.script = [[call("bash", n, command="printf running")] for n in range(1, 4)]
    srv.script += [[call("bash", n, command=f"echo {n}; false")] for n in range(4, 7)]
    srv.script += [[complete(7)], [say("Done")]]
    a = start(tmp_path, srv, progress_updates=True, goal_progress_interval_s=3600)
    arg = "--steps 10 --tokens 80000 Test"
    assert a.submit("/goal " + arg, goal=arg) == ("replied", "Done")
    assert a.read_goal()["status"] == "complete" and len(srv.requests) == 8
    for n, req in enumerate(srv.requests):
        wire = json.dumps(req["input"])
        assert "Share a short update" not in wire
        assert wire.count("steps this run;") == int(0 < n <= 6)
        if 0 < n <= 6:
            assert f"{n}/10 steps this run;" in wire and "/80,000 lead tokens" in wire
    assert "steps this run;" not in json.dumps(transcript(a.h))


def test_web_job_commands_are_local_and_do_not_consume_interrupted_work(web_goal, srv):
    _, c, command = web_goal
    srv.script = [[call("bash", 1, command="sleep 15", background=True)], [say("Waiting")],
                  [complete()], [say("Done")]]
    assert command("/goal verify")["result"] == "started"
    wait_until(lambda: len(srv.requests) == 2 and c.agent.background_jobs(), what="live job")
    assert "t001_c1  PID" in command("/ps")["note"]
    assert "No running" in command("/stop t999_c1")["note"]
    assert "Pausing" in command("/goal pause")["note"]
    wait_until(lambda: not c.busy, what="goal stopped")
    for query in ("/ps", "/goal"):
        note = command(query)["note"]
        assert "Unreported work" in note and "t001_c1" in note and "stop requested" in note
    assert len(srv.requests) == 2
    assert command("/goal resume")["result"] == "started"
    wait_until(lambda: not c.busy, what="resumed goal")
    assert "Unreported work" not in command("/ps")["note"]
    assert "Recent exits" in command("/ps")["note"] and len(srv.requests) == 4
