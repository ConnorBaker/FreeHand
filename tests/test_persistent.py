"""Provider-managed Persistent reasoning; no real API, clock or timeouts."""
from __future__ import annotations

import json

import pytest

from fake_ws import FakeResponsesWS
from fakes import FakeResponses, call, expected_prompt, load_runtime, make_session, say, transcript
from freehand import cli, session
from freehand.runtime import auth, providers

MODEL = "gpt-6.3-astra"
DEADLINE = {"type": "reasoning_deadline", "id": "rd_1", "deadline": "2026-12-08T14:00:00Z", "reason": "activated"}
TIMING = [DEADLINE, {"type": "current_time_reminder", "id": "ctr_1", "current_time": "2026-12-07T14:00:00Z"},
          {"type": "clock_call", "id": "cc_1", "call_id": "clock_1"},
          {"type": "clock_call_output", "id": "cco_1", "call_id": "clock_1", "output": "2026-12-07T14:20:00Z"}]


def test_picker_and_cli_limit_persistent_to_native_connections(tmp_path, monkeypatch):
    cfg = session.new_config(tmp_path, interactive=True, overrides={"model": MODEL})
    assert session.model_efforts(cfg)[-1] == "persistent"
    assert session.model_efforts(cfg, "gpt-6.2-astra") == session.model_efforts(cfg)[:-1]
    for other in ({"auth": "chatgpt"}, {"provider": providers.CHAT}, {"api_base": "https://gateway.example/v1"},
                  {"gateway": {"api_base": providers.Responses.api_base}}):
        assert "persistent" not in session.model_efforts({**cfg, **other})
    from fakes import completed_worker

    def check(task, cwd, overrides, *a, **kw):
        assert overrides["reasoning_effort"] == "persistent"
        return completed_worker(kw["invocation"])

    monkeypatch.setattr(cli, "run_print", check)
    args = ["--model", MODEL, "--effort", "persistent", "-p", "verify"]
    assert cli.main(args) == 0
    monkeypatch.setattr(auth.Store, "has_login", lambda self: True)
    assert "persistent" not in session.model_efforts(cfg)
    assert "persistent" in session.model_efforts({**cfg, "auth": "api_key"})
    assert cli.main(args) == 2


def native(tmp_path, monkeypatch, url, **settings):
    h = make_session(tmp_path, url, model=MODEL, reasoning_effort="persistent", auth="api_key", **settings)
    mod = load_runtime(h)
    monkeypatch.setattr(mod._providers.Responses, "api_base", url)
    monkeypatch.setattr(mod.Agent, "credentials", lambda self, force_refresh=False: (None, "api_key"))
    return h, mod


@pytest.mark.parametrize("transport", ["sse", "json", "websocket"])
def test_native_clock_replay_after_bash(tmp_path, monkeypatch, transport):
    script = [[*TIMING, {**say("Checking"), "phase": "commentary"}, call("bash", 1, command="echo done")],
              [call("bash", 2, command="echo again")], [{**say("Finished"), "phase": "final_answer"}]]
    ws = transport == "websocket"
    server = FakeResponsesWS(script) if ws else FakeResponses(script)
    try:
        h, mod = native(tmp_path, monkeypatch, server.url, stream=transport != "json", mid_turn_steering=ws)
        agent = mod.Agent(h)
        agent.start()
        agent.steerable = ws
        assert agent.submit("Verify") == ("replied", "Finished")
        bodies = server.creates if ws else server.requests
        assert len(bodies) == 3 and agent.meta["tool_calls"] == 2
        for body in bodies:
            assert body["reasoning"] == {"experimental": {"persistent": {"deadline": "24h"}}}
            assert body["tools"] == [*agent.tools, {"type": "clock"}]
            assert body["instructions"] == expected_prompt(h) and not body["store"]
            assert body["include"] == ["reasoning.encrypted_content"]
        for body in bodies[1:]:
            items = body["input"]
            assert [i for i in items if i["type"] in {t["type"] for t in TIMING}] == TIMING
            i = items.index(DEADLINE)
            if not ws:
                assert items[i - 1]["encrypted_content"] == "enc0"
            assert items[i + 4]["phase"] == "commentary"
            assert items[i + 5]["call_id"] == items[i + 6]["call_id"] == "call_bash_1"
        assert any(item.get("phase") == "final_answer" for item in transcript(h))
    finally:
        server.close()


def test_no_restart_after_resume_and_no_timing_in_fixed_mode(tmp_path, monkeypatch):
    server = FakeResponses([[DEADLINE, call("bash", 1, command="echo ok")], [say("done")], [say("normal")]])
    try:
        h, mod = native(tmp_path, monkeypatch, server.url, max_turns=1)
        assert mod.Agent(h).run() == 0
        assert mod.Agent(h).run() == 0
        assert server.requests[1]["input"].count(DEADLINE) == 1
        agent = mod.Agent(h)
        agent.start()
        agent.cfg["reasoning_effort"] = "high"
        assert agent.submit("next") == ("replied", "normal")
        body = server.requests[-1]
        assert DEADLINE not in body["input"] and body["reasoning"] == {"effort": "high"}
        assert {"type": "clock"} not in body["tools"] and DEADLINE in transcript(h)
    finally:
        server.close()


@pytest.mark.parametrize("case", ["incomplete", "http", "unsupported", "missing"])
def test_fail_closed_without_retry_or_tool_execution(tmp_path, monkeypatch, case):
    h, mod = native(tmp_path, monkeypatch, "http://127.0.0.1:1")
    agent = mod.Agent(h)
    agent.start()
    sent = []

    def reply(*args):
        sent.append(1)
        assert len(sent) == 1
        if case in ("http", "unsupported"):
            code = "invalid_request_error" if case == "unsupported" else "reasoning_deadline_exceeded"
            raise mod.ModelError(400, json.dumps({"error": {"code": code, "message": "reasoning.persistent"}}))
        if case == "incomplete":
            return {"status": "incomplete", "incomplete_details": {"reason": "reasoning_deadline_exceeded"},
                    "output": [DEADLINE, say("partial")]}
        return {"status": "completed", "output": [call("bash", 1, command="echo no")]}

    agent.call_model = reply
    status, text = agent.submit("begin")
    assert status == "error" and "persistent" in text.lower()
    if case in ("http", "incomplete"):
        assert "expired" in text.lower()
    assert sent == [1] and not agent.meta["tool_calls"]


def test_compaction_keeps_cutoff_without_starting_another_clock(tmp_path, monkeypatch):
    from test_compaction import history

    server = FakeResponses([[say("checkpoint")], [say("done")]])
    try:
        h, mod = native(tmp_path, monkeypatch, server.url, compaction={"enabled": True, "threshold_tokens": 2000,
                                                                     "keep_recent_tokens": 200})
        agent = mod.Agent(h)
        agent.start()
        agent.items = history()
        agent.items.insert(1, DEADLINE)
        agent.save_transcript()
        assert agent.run_turn() == ("done", "done")
        summary, task = server.requests
        assert not summary["tools"] and "reasoning" not in summary
        assert task["input"].count(DEADLINE) == 1 and task["tools"][-1] == {"type": "clock"}
    finally:
        server.close()


def test_unsupported_route_never_starts_a_request(tmp_path, monkeypatch):
    h = make_session(tmp_path, "https://gateway.example/v1", model=MODEL, reasoning_effort="persistent")
    agent = load_runtime(h).Agent(h)
    agent.start()
    monkeypatch.setattr(agent, "_send_request", lambda *args: pytest.fail("unsupported request"))
    status, text = agent.submit("start")
    assert status == "error" and "Persistent" in text


def test_terminal_effort_selection(tmp_path, monkeypatch):
    from repl_driver import Driver, wait_until

    monkeypatch.setattr(session, "credentials_problem", lambda cfg: None)
    session.set_trust(tmp_path, True)
    h = session.create(tmp_path, interactive=True, overrides={"model": MODEL, "auth": "api_key"})
    terminal = Driver(h, tmp_path)
    try:
        terminal.send("/effort persistent\r")
        wait_until(lambda: "Reasoning effort: persistent" in terminal.out)
        assert terminal.app.agent.cfg["reasoning_effort"] == "persistent"
        assert terminal.app.agent.meta["model_calls"] == 0
    finally:
        terminal.quit()


def test_explicit_persistent_is_not_downgraded_when_auth_changes(tmp_path, monkeypatch):
    session.save_setting("model", MODEL)
    session.save_setting("reasoning_effort", "persistent")
    monkeypatch.setattr(auth.Store, "has_login", lambda self: True)
    cfg = session.new_config(tmp_path, interactive=True)
    assert cfg["reasoning_effort"] == "persistent" and "persistent" not in session.model_efforts(cfg)
    assert session.model_changes(cfg, "gpt-6.2-astra")["reasoning_effort"] == "high"
    h, mod = native(tmp_path, monkeypatch, "http://127.0.0.1:1")
    agent = mod.Agent(h)
    agent.start()
    agent.credentials = lambda force_refresh=False: (None, "chatgpt")
    agent._send_request = lambda *a: pytest.fail("must not switch billing source")
    status, text = agent.submit("continue")
    assert status == "error" and "Persistent" in text


@pytest.mark.parametrize("interactive", [True, False])
def test_new_task_replays_final_phase_and_uses_new_server_deadline(tmp_path, monkeypatch, interactive):
    second = {**DEADLINE, "id": "rd_2", "deadline": "2026-12-09T14:00:00Z"}
    server = FakeResponses([[DEADLINE, {**say("One"), "phase": "final_answer"}],
                            [second, call("bash", 1, command="echo ok")], [say("Two")]])
    try:
        h, mod = native(tmp_path, monkeypatch, server.url)
        agent = mod.Agent(h)
        agent.start()
        assert agent.submit("First task") == ("replied", "One")
        assert agent.submit("Second task", interactive=interactive) == ("replied", "Two")
        assert any(item.get("phase") == "final_answer" for item in server.requests[1]["input"])
        deadlines = [i for i in server.requests[2]["input"] if i["type"] == "reasoning_deadline"]
        assert deadlines == [DEADLINE, second]
    finally:
        server.close()


def test_expired_stream_never_retries(tmp_path, monkeypatch):
    import fakes

    error = {"code": "reasoning_deadline_exceeded", "message": "Deadline exceeded"}
    event = {"type": "response.failed", "response": {"status": "failed", "error": error}}
    monkeypatch.setattr(fakes, "stream_events", lambda resp: [event])
    server = FakeResponses([[]])
    try:
        h, mod = native(tmp_path, monkeypatch, server.url, stream=True)
        agent = mod.Agent(h)
        agent.start()
        agent._sleep = lambda *a: pytest.fail("must not retry after expiry")
        status, text = agent.submit("Check")
        assert status == "error" and "expired" in text.lower()
        assert len(server.requests) == 1
    finally:
        server.close()


def test_empty_reply_keeps_its_reasoning_when_the_api_reports_removed_input(tmp_path, monkeypatch):
    server = FakeResponses([[DEADLINE], [{**say("Done"), "phase": "final_answer"}]])
    try:
        h, mod = native(tmp_path, monkeypatch, server.url)
        monkeypatch.setattr(mod, "RETRY_DELAY_S", 0)
        account = mod.Agent.account

        def with_removals(self, resp):
            if len(server.requests) == 1:
                resp["input_transformations"] = [{"type": "reasoning", "action": "removed", "id": "rs0"}]
            return account(self, resp)

        monkeypatch.setattr(mod.Agent, "account", with_removals)
        agent = mod.Agent(h)
        agent.start()
        assert agent.submit("Verify") == ("replied", "Done")
        retry = server.requests[1]["input"]
        assert [i["encrypted_content"] for i in retry if i["type"] == "reasoning"] == ["enc0"]
        assert [i for i in retry if i["type"] == "reasoning_deadline"] == [DEADLINE]
    finally:
        server.close()


@pytest.mark.parametrize("change", [False, True], ids=["resume", "edited-cutoff"])
def test_goal_resume_keeps_deadline_across_retry_and_tool_free_report(tmp_path, monkeypatch, change):
    server = FakeResponses([[DEADLINE, call("get_goal", 1)],
                            [call("update_goal", 2, status="complete", reason="verified")], [say("done")]])
    try:
        h, mod = native(tmp_path, monkeypatch, server.url)
        a = mod.Agent(h)
        a.start()
        assert a.submit("verify", goal="--steps 1 verify")[0] == "stopped_goal_limit"
        if change:
            (h / "transcript.json").write_text(json.dumps([i for i in transcript(h) if i != DEADLINE]))
        a = mod.Agent(h)
        a.start()
        send, attempts = a.provider.send, []

        def transient(agent, token, kind):
            attempts.append(a.provider.body(agent, False))
            if len(attempts) == 1:
                raise mod._providers.HTTPStatusError(429, "busy", 0)
            return send(agent, token, kind)

        monkeypatch.setattr(a.provider, "send", transient)
        status, text = a.submit("/goal resume", goal="resume --steps 3")
        if change:
            assert status == "error" and "deadline" in text and not attempts
            return
        assert (status, text) == ("replied", "done") and a.read_goal()["status"] == "complete"
        assert len(attempts) == 3 and attempts[0] == attempts[1] and attempts[1]["input"].count(DEADLINE) == 1
        assert attempts[-1]["tools"] == [] and "reasoning" not in attempts[-1]
        assert a.meta["model_calls"] == 3 and a.read_goal()["steps"] == 3
    finally:
        server.close()


SECOND = {**DEADLINE, "id": "rd_2", "deadline": "2026-12-09T14:00:00Z"}


@pytest.mark.parametrize("case", ["continue", "changed", "new-task"])
def test_retry_uses_only_the_failed_tasks_deadline(tmp_path, monkeypatch, case):
    first = say("Finished") if case == "new-task" else call("bash", 1, command="echo once >> ran")
    answer = [say("Done")] if case == "continue" else [SECOND, say("Done")]
    server = FakeResponses([[DEADLINE, first], answer])
    try:
        h, mod = native(tmp_path, monkeypatch, server.url)
        agent = mod.Agent(h)
        agent.start()
        send = agent.call_model

        def offline():
            if not server.requests:
                return send()
            raise mod.ModelError(502, "offline")

        monkeypatch.setattr(agent, "call_model", offline)
        if case == "new-task":
            assert agent.submit("first task") == ("replied", "Finished")
        assert agent.submit("verify")[0] == "error"
        reopened = mod.Agent(h)
        reopened.start()
        status, text = reopened.submit(mod.Resume(agent.meta["turn"]))
        if case == "changed":
            assert status == "error" and "changed the Persistent deadline" in text
        else:
            assert (status, text) == ("replied", "Done")
        assert len(server.requests) == 2 and server.requests[1]["input"].count(DEADLINE) == 1
        if case != "new-task":
            assert (tmp_path / "work" / "ran").read_text().splitlines() == ["once"]
    finally:
        server.close()


@pytest.fixture
def interleaved(tmp_path, monkeypatch):
    other = {**TIMING[1], "id": "ctr_2", "current_time": "2026-12-08T14:00:00Z"}
    server = FakeResponses([[DEADLINE, call("get_goal", 1)],
                            [SECOND, other, {**say("Unrelated answer"), "phase": "final_answer"}]])
    try:
        h, mod = native(tmp_path, monkeypatch, server.url)
        a = mod.Agent(h)
        a.start()
        assert a.submit("Check", goal="--steps 1 Check")[0] == "stopped_goal_limit"
        assert a.submit("Independent question") == ("replied", "Unrelated answer")
        assert a.read_goal()["persistent_deadline"] == DEADLINE
        yield a, mod, server
    finally:
        server.close()


def timing(body):
    return [item for item in body["input"] if item["type"] in providers.Responses.TIMING]


@pytest.mark.parametrize("case", ["idle", "restart", "edited-text"])
def test_interleaved_goal_replays_only_its_own_clock(interleaved, case):
    a, mod, server = interleaved
    server.script.extend([[*TIMING[2:], call("get_goal", 2)],
                          [call("update_goal", 3, status="complete", reason="verified")], [say("done")]])
    if case == "edited-text":
        items = transcript(a.h)
        items.append(a.provider.user([{"type": "input_text", "text": "extra context"}]))
        (a.h / "transcript.json").write_text(json.dumps(items))
    if case != "idle":
        a = mod.Agent(a.h)
        a.start()
    assert a.submit("/goal resume", goal="resume --steps 3") == ("replied", "done")
    work, continuation, report = server.requests[2:]
    assert timing(work) == [DEADLINE] and timing(continuation) == [DEADLINE, *TIMING[2:]]
    assert work["tools"][-1] == continuation["tools"][-1] == {"type": "clock"}
    assert not report["tools"] and "reasoning" not in report and not timing(report)
    history = work["input"]
    final = next(item for item in history if item.get("phase") == "final_answer")
    assert final["content"][0]["text"] == "Unrelated answer" and history.index(DEADLINE) > history.index(final)
    assert "Independent question" in str(history) and "call_get_goal_1" in str(history)
    if case == "edited-text":
        assert "extra context" in str(history)
    assert a.read_goal()["status"] == "complete" and a.read_goal()["persistent_deadline"] == DEADLINE
    assert [item for item in transcript(a.h) if item["type"] == "reasoning_deadline"] == [DEADLINE, SECOND]


@pytest.mark.parametrize("paused", [False, True])
def test_interleaved_goal_survives_summary_and_another_restart(interleaved, paused):
    a, mod, server = interleaved
    a.add_user_context("long prefix" + "x" * 22000)
    a.add_user_context("tail" + "x" * 1500)
    a.cfg["compaction"] = {"enabled": True, "threshold_tokens": 1500, "keep_recent_tokens": 150}
    server.script.extend([[say("summary")], [call("get_goal", 2)],
                          [call("update_goal", 3, status="complete")], [say("done")]])
    if paused:
        assert a.compact_context(force=True)
        a = mod.Agent(a.h)
        a.start()
    assert a.submit("/goal resume", goal="resume --steps 1")[0] == "stopped_goal_limit"
    b = mod.Agent(a.h)
    b.start()
    assert b.submit("/goal resume", goal="resume --steps 2") == ("replied", "done")
    assert list(map(timing, server.requests[2:])) == [[], [DEADLINE], [DEADLINE], []]
    assert b.read_goal()["persistent_deadline"] == DEADLINE


@pytest.mark.parametrize("case", ["deleted", "changed", "forged", "changed-other"])
def test_interleaved_goal_rejects_changed_deadlines(interleaved, case):
    a, mod, server = interleaved
    items = transcript(a.h)
    if case == "deleted":
        items.remove(DEADLINE)
    elif case == "forged":
        items.append({**SECOND, "id": "rd_forged"})
    else:
        original = SECOND if case == "changed-other" else DEADLINE
        items[items.index(original)]["deadline"] = "2026-12-11T14:00:00Z"
    (a.h / "transcript.json").write_text(json.dumps(items))
    a = mod.Agent(a.h)
    a.start()
    status, why = a.submit("/goal resume", goal="resume --steps 3")
    assert status == "error" and "deadline" in why and len(server.requests) == 2
    assert a.read_goal()["persistent_deadline"] == DEADLINE


@pytest.mark.parametrize("case", ["refusal", "expired", "changed"])
def test_interleaved_goal_cannot_restart_or_extend_its_clock(interleaved, monkeypatch, case):
    a, _, server = interleaved
    if case == "expired":
        import fakes
        error = {"code": "reasoning_deadline_exceeded", "message": "Deadline exceeded"}
        event = {"type": "response.failed", "response": {"status": "failed", "error": error}}
        monkeypatch.setattr(fakes, "stream_events", lambda resp: [event])
    refusal = [{"type": "refusal"}] if case == "refusal" else []
    server.script.append([SECOND, *refusal, call("update_goal", 3, status="complete")])
    a._sleep = lambda *args: pytest.fail("must not retry")
    status, why = a.submit("/goal resume", goal="resume --steps 3")
    assert len(server.requests) == 3 and timing(server.requests[-1]) == [DEADLINE]
    if case == "refusal":
        assert status == "stopped_refusal" and a.read_goal()["status"] == "blocked"
    else:
        assert status == "error" and case in why and a.read_goal()["status"] == "paused"
    assert a.meta["tool_calls"] == 1 and a.read_goal()["persistent_deadline"] == DEADLINE


def test_edit_during_compaction_cannot_drop_goal_cutoff_before_dispatch(interleaved):
    a, _, server = interleaved
    a.add_user_context("old" + "x" * 22000)
    a.add_user_context("recent" + "x" * 1500)
    a.cfg["compaction"] = {"enabled": True, "threshold_tokens": 1500, "keep_recent_tokens": 150}

    def edit(body):
        assert not body["tools"]
        items = [item for item in transcript(a.h) if item != DEADLINE]
        (a.h / "transcript.json").write_text(json.dumps(items))
        return [say("summary")]

    server.script.extend([edit, [say("must not send")]])
    status, why = a.submit("/goal resume", goal="resume --steps 2")
    assert len(server.requests) == 3 and status == "error" and "deadline" in why
    assert a.meta["transcript_edits"] == 1 and a.read_goal()["persistent_deadline"] == DEADLINE


def test_resume_clock_follows_the_unrelated_task_including_its_queued_input(tmp_path, monkeypatch):
    def queue(body):
        a.queue_message("follow up")
        return [SECOND, call("bash", 2, command="true")]

    other = {**say("other final"), "phase": "final_answer"}
    server = FakeResponses([[DEADLINE, call("get_goal", 1)], queue, [*TIMING[2:], other],
                            [TIMING[1], call("get_goal", 3)], [call("update_goal", 4, status="complete")],
                            [say("verified")]])
    try:
        h, mod = native(tmp_path, monkeypatch, server.url)
        a = mod.Agent(h)
        a.start()
        assert a.submit("Check", goal="--steps 1 Check")[0] == "stopped_goal_limit"
        assert a.submit("Other") == ("replied", "other final")
        a = mod.Agent(h)
        a.start()
        assert a.submit("/goal resume", goal="resume --steps 3") == ("replied", "verified")
        work, more, report = server.requests[3:]
        assert timing(work) == [DEADLINE] and timing(more) == TIMING[:2] and not timing(report)
        for body in (work, more):
            history = body["input"]
            pos = history.index(DEADLINE)
            assert "follow up" in str(history[:pos]) and "other final" in str(history[:pos])
            assert "/goal resume" in str(history[pos + 1:])
    finally:
        server.close()


def test_split_summary_replays_the_resumed_clock_before_retained_goal_work(interleaved):
    a, _, server = interleaved
    a.add_user_context("long prefix" + "x" * 22000)

    def work(body):
        a.cfg["compaction"] = {"enabled": True, "threshold_tokens": 500, "keep_recent_tokens": 20}
        return [call("get_goal", 2), *TIMING[1:]]

    server.script.extend([work, [say("history")], [say("prefix")],
                          [call("update_goal", 3, status="complete"), say("verified")]])
    assert a.submit("/goal resume", goal="resume --steps 3") == ("replied", "verified")
    first, history, prefix, continuation = server.requests[2:]
    assert timing(first) == [DEADLINE] and not history["tools"] and not prefix["tools"]
    items = continuation["input"]
    assert "/goal resume" not in str(items)
    assert timing(continuation) == TIMING
    assert items.index(DEADLINE) < next(i for i, item in enumerate(items) if item.get("name") == "get_goal")


def test_editing_completed_goal_keeps_its_clock_through_an_accepted_summary(tmp_path, monkeypatch):
    def done(n):
        return call("update_goal", n, status="complete", reason="verified")

    third = {**SECOND, "id": "rd_3", "deadline": "2026-12-10T14:00:00Z"}
    server = FakeResponses([[DEADLINE, done(1)], [say("report")], [SECOND, say("other")], [say("summary")],
                            [third, say("accepted")], [done(2)], [say("revised")]])
    try:
        h, mod = native(tmp_path, monkeypatch, server.url, compaction={"enabled": False, "keep_recent_tokens": 150})
        a = mod.Agent(h)
        a.start()
        assert a.submit("check", goal="check") == ("replied", "report")
        assert a.submit("independent task") == ("replied", "other")
        a.add_user_context("old" + "x" * 22000)
        a.add_user_context("recent" + "x" * 1500)
        assert a.compact_context(force=True)
        assert a.submit("accept summary") == ("replied", "accepted")
        a = mod.Agent(h)
        a.start()
        assert a.read_goal()["status"] == "complete" and not a.edited_pending
        a.goal_command("edit review", False, a.cancel)
        assert a.submit("/goal resume", goal="resume --steps 2") == ("replied", "revised")
        assert timing(server.requests[-2]) == [DEADLINE] and not timing(server.requests[-1])
    finally:
        server.close()
