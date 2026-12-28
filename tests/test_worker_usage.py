"""On-demand worker totals are not lead usage, and do not change a goal's spending limit."""
from __future__ import annotations

import json
from pathlib import Path

from fakes import FakeResponses, call, completed_worker, say
from freehand import cli, session
from freehand.runtime import workers
from freehand.runtime.agent import Agent, write_json
from repl_driver import Driver, wait_until


def create(parent, work, **usage):
    d = session.create(work, interactive=False)
    info = json.loads((d / "session.json").read_text())
    info["parent_session"] = parent.name
    write_json(d / "session.json", info)
    child = Agent(d)
    child.meta.update(usage)
    child.save_meta()
    return child


def test_direct_and_nested_sessions_count_once_and_only_live_workers_are_active(tmp_path, isolated_home):
    lead = Agent(session.create(tmp_path, interactive=True))
    lead.meta.update(input_tokens=1500, cached_tokens=700, output_tokens=200)
    a = create(lead.h, tmp_path, input_tokens=100, cached_tokens=80, output_tokens=5)
    create(lead.h, tmp_path, output_tokens=5, status="done")
    nested = create(a.h, tmp_path, output_tokens=200)
    create(nested.h, tmp_path, output_tokens=300, status="done")
    create(Path("other"), tmp_path, output_tokens=999)
    broken = create(lead.h, tmp_path, output_tokens=-11)
    (broken.state_dir / "meta.json").write_text("not yet complete")
    expected = {"scope": "session", "sessions": 2, "active": 1, "lead_tokens": 1000,
                "worker_tokens": 30, "nested_tokens": 500, "nested_sessions": 2, "nested_active": 1,
                "combined_tokens": 1530, "unavailable": 1}
    with a._session_lock(), nested._session_lock():
        assert workers.usage(lead.h, lead.meta) == expected
        summary = lead.worker_summary()
        assert "direct workers 30" in summary and "nested workers 500 (2 sessions, 1 active)" in summary
        assert "combined 1,530" in summary and "incomplete" in summary
    if workers.osutil.can_lock():  # a killed process cannot remain live just by leaving its last receipt
        expected["active"] = expected["nested_active"] = 0
    assert workers.usage(lead.h, lead.meta) == expected
    assert not workers.usage(session.fork(lead.h), lead.meta)["sessions"]


def test_resumed_worker_costs_are_scoped_and_do_not_recharge_prior_goals(tmp_path, isolated_home, monkeypatch):
    # A real headless start and two resumes. Each invocation has different uncached input, 150, 151, 152.
    srv = FakeResponses([[say("first")], [say("second")], [say("third")]])
    try:
        session.save_setting("api_base", srv.url)
        lead = Agent(session.create(tmp_path, interactive=True))
        d = session.create(tmp_path, interactive=False)
        monkeypatch.delenv(workers.ADMISSION_ENV, raising=False)
        monkeypatch.setenv("FREEHAND_SESSION", str(lead.h))
        cli._record_parent(d, "reviewer")
        first = {"worker_scope": "1" * 32, "tokens_used": 5}
        second = {"worker_scope": "2" * 32, "tokens_used": 13}
        monkeypatch.setenv(workers.GOAL_ENV, first["worker_scope"])
        a = Agent(d)
        assert a.run() == 0
        for goal in (first, second):
            monkeypatch.setenv(workers.GOAL_ENV, goal["worker_scope"])
            a = Agent(d)
            a.start()
            assert a.submit("verify", interactive=False)[0] == "replied"
        nested = create(d, tmp_path, output_tokens=90, parent_goal=second["worker_scope"],
                        worker_tokens_by_goal={first["worker_scope"]: 17, second["worker_scope"]: 23})
        with nested._session_lock():
            assert workers.usage(lead.h, lead.meta, first) == {
                "scope": "goal", "lead_tokens": 5, "worker_tokens": 301, "combined_tokens": 323,
                "sessions": 1, "active": 0, "unavailable": 0, "nested_tokens": 17,
                "nested_sessions": 1, "nested_active": 0}
            usage = workers.usage(lead.h, lead.meta, second)
            assert usage["combined_tokens"] == 188 and usage["nested_active"] == 1
        assert workers.usage(lead.h, lead.meta)["combined_tokens"] == 543
        assert "parent_goal" not in json.loads((session.fork(d) / ".state/meta.json").read_text())
        monkeypatch.setenv("FREEHAND_SESSION", str(lead.h.parent / "different-parent"))
        workers.begin(d, a.meta, interactive=False)
        assert "parent_goal" not in a.meta
        env = {}
        permit = workers.Admission(d, a.meta)
        try:
            permit.export(env, "a" * 32)
            assert workers.GOAL_ENV not in env
        finally:
            permit.close()
        assert len(srv.requests) == 3
    finally:
        srv.close()


def test_goal_propagates_scope_and_reports_combined_usage_without_budgeting_it(tmp_path, isolated_home):
    srv = FakeResponses([])
    try:
        session.save_setting("api_base", srv.url)
        a = Agent(session.create(tmp_path, interactive=True))
        a.start()
        scope = tmp_path / "scope"

        def get_usage(body):
            current = scope.read_text()
            assert current == a.read_goal()["worker_scope"] and len(current) == 32
            kid = create(a.h, tmp_path, output_tokens=5000, worker_tokens_by_goal={current: 5000}, status="done")
            create(kid.h, tmp_path, output_tokens=2000, worker_tokens_by_goal={current: 2000}, status="done")
            return [call("get_goal", 2)]

        srv.script = [[call("bash", 1, command='printf %s "$FREEHAND_PARENT_GOAL" > scope')], get_usage,
                      [call("update_goal", 3, status="complete")], [say("done")]]
        arg = "--tokens 1000 verify"
        assert a.submit("/goal " + arg, goal=arg) == ("replied", "done")
        tools = [i for i in a.items if i.get("type") == "function_call_output"]
        state = json.loads(tools[1]["output"])
        assert state["remaining_tokens"] == 699 and "worker_scope" not in state
        assert state["worker_usage"]["combined_tokens"] == 7301
        assert state["worker_usage"]["worker_tokens"] == 5000 and state["worker_usage"]["nested_tokens"] == 2000
        assert "combined 7,606" in a.goal_status()
        assert a.read_goal()["tokens_used"] == 606 and len(srv.requests) == 4
        assert "worker_usage" not in a.read_goal()
    finally:
        srv.close()


def test_terminal_usage_is_local_and_labels_scope(tmp_path, isolated_home):
    session.save_setting("api_base", "http://127.0.0.1:1")  # no sign-in screen; the command is entirely local
    d = session.create(tmp_path, interactive=True)
    create(d, tmp_path, output_tokens=201, status="done")
    drv = Driver(d, tmp_path)
    try:
        drv.send("/usage\r")
        wait_until(lambda: "combined 201" in drv.out, what="session and worker totals")
    finally:
        drv.quit()


def test_plain_headless_has_parent_but_no_role(tmp_path, isolated_home, monkeypatch):
    from freehand import ui
    monkeypatch.chdir(tmp_path)
    parent = session.create(tmp_path, interactive=True)
    monkeypatch.setenv("FREEHAND_SESSION", str(parent))
    monkeypatch.setattr(session, "credentials_problem", lambda cfg: None)
    seen = []

    def run(d, **kw):
        seen.append(session.info(d))
        completed_worker(kw["invocation"])
        return 0, "done"

    monkeypatch.setattr(ui, "run_headless", run)
    assert cli.main(["-p", "inspect"]) == 0
    assert seen[0]["parent_session"] == parent.name and "agent" not in seen[0]


def test_goal_resume_keeps_worker_scope_but_a_new_goal_is_separate(tmp_path, isolated_home):
    srv = FakeResponses([[say("partial")], [call("update_goal", 1, status="complete")], [say("complete")],
                         [call("update_goal", 2, status="complete")], [say("other goal complete")]])
    try:
        session.save_setting("api_base", srv.url)
        a = Agent(session.create(tmp_path, interactive=True))
        a.start()
        assert a.submit("start", goal="--steps 1 first")[0] == "stopped_goal_limit"
        scope = a.read_goal()["worker_scope"]
        child = create(a.h, tmp_path, output_tokens=7, parent_goal=scope, worker_tokens_by_goal={scope: 7})
        with child._session_lock():
            assert "workers 7 (1 session, 1 active)" in a.goal_status()
        a.submit("resume", goal="resume --steps unlimited")
        assert a.read_goal()["worker_scope"] == scope and "workers 7" in a.goal_status()
        a.submit("new", goal="second")
        assert a.read_goal()["worker_scope"] != scope and "workers 0" in a.goal_status()
        assert "workers 7" in a.worker_summary()
    finally:
        srv.close()
