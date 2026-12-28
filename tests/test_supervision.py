"""The launcher checks the worker exit and keeps one private outcome per invocation."""
from __future__ import annotations

import json
import os
import shlex
import stat
import subprocess
import sys

import pytest

from fake_providers import DeclineOnce
from fakes import PKG, FakeResponses, call, meta, say, stream_events, transcript
from freehand import cli, session, supervision, ui
from freehand.runtime import pylaunch, workers


def read(home, invocation=None):
    root = home / "supervision"
    if invocation is None:
        path, = root.glob("*.json")
    else:
        path = root / f"{invocation}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert path.stem == data["invocation"] and data["schema"] == 1
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert not root.stat().st_mode & 0o077
    return data


def events(capsys):
    return [json.loads(line) for line in capsys.readouterr().out.splitlines()]


def test_automatic_private_invocations_and_resumed_usage(tmp_path, isolated_home, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    parent = session.create(tmp_path, interactive=True)
    monkeypatch.delenv(workers.ADMISSION_ENV, raising=False)
    monkeypatch.setenv("FREEHAND_SESSION", str(parent))
    (isolated_home / "agents").mkdir()
    (isolated_home / "agents/reviewer.md").write_text("---\nname: reviewer\ndescription: Test\n---\nprivate role")

    def first(body):
        record = read(isolated_home)
        assert record["decision"] == "pending" and not record["ended_at"]
        assert session.find(record["session_id"]) and record["parent_session"] == parent.name
        assert "private role" in str(body)
        return [call("bash", 1, command="printf private-output")]

    server = FakeResponses([first, [say("private answer")], [say("second")], [say("third")]])
    try:
        session.save_setting("api_base", server.url)
        assert cli.main(["agent", "run", "reviewer", "private task"]) == 0
        assert capsys.readouterr().out == "private answer\n"
        one = read(isolated_home)
        assert one["status"] == "done" and one["resumed"] is False
        assert one["run_usage"]["tool_calls"] == 1 and one["run_usage"]["model_calls"] == 2
        sid = one["session_id"]
        caller = session.create(tmp_path, interactive=False)
        monkeypatch.setenv("FREEHAND_SESSION", str(caller))
        monkeypatch.setenv(workers.OPERATION_ENV, "a" * 32)
        assert cli.main(["--resume", sid, "--json", "-p", "private follow-up"]) == 0
        second = events(capsys)
        assert second[0]["invocation"] == second[-1]["invocation"] != one["invocation"]
        two = read(isolated_home, second[-1]["invocation"])
        assert two["run_usage"] == second[-1]["run_usage"] != second[-1]["usage"]
        assert two["run_usage"]["model_calls"] == 1 and two["run_usage"]["tool_calls"] == 0
        assert two["status"] == "replied" and meta(session.find(sid))["status"] == "idle"
        assert two["resumed"] is True and two["session_id"] == sid
        assert two["parent_session"] == caller.name and two["parent_operation"] == "a" * 32
        assert session.info(session.find(sid))["parent_session"] == parent.name
        assert cli.main(["-c", "-p", "private more"]) == 0
        assert capsys.readouterr().out == "third\n"
    finally:
        server.close()
    records = [read(isolated_home, p.stem) for p in (isolated_home / "supervision").iterdir()]
    assert len(records) == 3 and one in records and two in records
    assert sum(r["run_usage"]["model_calls"] for r in records) == len(server.requests) == 4
    assert "private" not in str(records) and str(tmp_path) not in str(records)
    for r in records:
        assert r["started_at"] <= r["ended_at"] and r["session_id"] == sid
        assert r["decision"] == "review" and r["worker_exit"] == r["cli_exit"] == 0
        assert "usage" not in r and "summary" not in r


@pytest.mark.parametrize("refused", [False, True])
def test_unknown_cost_in_headless_result_and_receipt(tmp_path, isolated_home, monkeypatch, capsys, refused):
    monkeypatch.chdir(tmp_path)
    message = say("answer")
    if refused:
        message["content"] = [{"type": "refusal", "refusal": "no"}]
    server = FakeResponses([[message], [say("next")]])
    try:
        session.save_setting("api_base", server.url)
        with monkeypatch.context() as patch:
            bill = {"input_tokens": "bad", "output_tokens": 11}
            patch.setattr("fakes.stream_events", lambda r: stream_events({**r, "usage": bill}))
            assert cli.main(["--json", "-p", "first"]) == int(refused)
        result = events(capsys)[-1]
        receipt = read(isolated_home)
        assert supervision.verified_reason(receipt) == ("refusal" if refused else "review_required")
        assert result["usage"] == result["run_usage"] == receipt["run_usage"]
        usage = result["usage"]
        assert usage["output_tokens"] == 11 and usage["model_calls"] == 1
        assert usage["cost_known"] is False and usage["cost_usd"] is None
        del receipt["run_usage"]["cost_usd"]
        assert supervision.verified_reason(receipt) is None
        if not refused:
            assert cli.main(["--json", "--resume", receipt["session_id"], "-p", "next"]) == 0
            result = events(capsys)[-1]
            assert result["usage"]["cost_known"] is False and result["usage"]["cost_usd"] is None
            assert result["run_usage"] == read(isolated_home, result["invocation"])["run_usage"]
            assert result["run_usage"]["cost_usd"] > 0 and "cost_known" not in result["run_usage"]
    finally:
        server.close()


def test_headless_forks_charge_only_new_work_to_the_caller(tmp_path, monkeypatch, capsys):
    from freehand.runtime.agent import Agent

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("FREEHAND_SESSION", raising=False)
    monkeypatch.delenv(workers.ADMISSION_ENV, raising=False)
    lead = Agent(session.create(tmp_path, interactive=True))
    first, second = ({"worker_scope": k * 32} for k in "ab")

    def run(*args):
        assert cli.main([*args, "--json", "-p", "test"]) == 0
        start, *_, result = events(capsys)
        return session.find(start["id"]), result

    server = FakeResponses([[say("ok")]] * 5)
    try:
        session.save_setting("api_base", server.url)
        source, _ = run()
        monkeypatch.setenv("FREEHAND_SESSION", str(lead.h))
        monkeypatch.setenv(workers.GOAL_ENV, first["worker_scope"])
        monkeypatch.setenv(workers.OPERATION_ENV, "c" * 32)
        branch, result = run("-c", "--fork")
        assert session.info(branch)["parent_session"] == lead.h.name
        assert workers.tokens(result["usage"]) == 301 and workers.tokens(result["run_usage"]) == 151
        monkeypatch.setenv("FREEHAND_SESSION", str(branch))
        monkeypatch.setenv(workers.GOAL_ENV, second["worker_scope"])
        monkeypatch.setenv(workers.OPERATION_ENV, "d" * 32)
        nested, _ = run("--resume", branch.name, "--fork")
        assert session.info(nested)["parent_session"] == branch.name and meta(nested)["parent_operation"] == "d" * 32
        monkeypatch.setenv("FREEHAND_SESSION", str(lead.h))
        run("--resume", branch.name)
        monkeypatch.delenv("FREEHAND_SESSION")
        standalone, _ = run("--resume", branch.name, "--fork")
    finally:
        server.close()
    assert not {"parent_session", "worker_token_baseline"}.intersection(session.info(standalone))
    assert session.info(branch)["worker_token_baseline"] == workers.tokens(meta(source)) == 150
    total = workers.usage(lead.h, lead.meta)
    assert total["worker_tokens"] == 151 + 153 and total["nested_tokens"] == 152
    assert workers.usage(lead.h, lead.meta, first)["combined_tokens"] == 151
    scoped = workers.usage(lead.h, lead.meta, second)
    assert scoped["worker_tokens"] == 153 and scoped["nested_tokens"] == 152

    # A bad baseline must not charge the copied history or hide a valid descendant.
    path = branch / "session.json"
    info = json.loads(path.read_bytes())
    for invalid in (False, -1, None, 1000):
        path.write_text(json.dumps(dict(info, worker_token_baseline=invalid)))
        total = workers.usage(lead.h, lead.meta)
        assert total["unavailable"] == 1 and total["worker_tokens"] == 0 and total["nested_tokens"] == 152


def test_headless_fork_obeys_closed_admission(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    parent = session.create(tmp_path, interactive=True)
    monkeypatch.setenv("FREEHAND_SESSION", str(parent))
    monkeypatch.setenv(workers.OPERATION_ENV, "a" * 32)
    monkeypatch.setenv(workers.ADMISSION_ENV, f"{parent.name}:{'a' * 32}")
    server = FakeResponses([])
    try:
        source = session.create(tmp_path, interactive=False, overrides={"api_base": server.url, "auth": "none"})
        assert cli.main(["--resume", source.name, "--fork", "--json", "-p", "test"]) == 130
        assert events(capsys)[-1]["status"] == "interrupted" and not server.requests
    finally:
        server.close()


def test_launch_links_survive_interrupted_worker_checkpoints(tmp_path, isolated_home, monkeypatch):
    parent = session.create(tmp_path, interactive=False)
    monkeypatch.setenv("FREEHAND_SESSION", str(parent))
    monkeypatch.setenv(workers.OPERATION_ENV, "a" * 32)
    monkeypatch.setenv(workers.INVOCATION_ENV, "b" * 32)

    def checkpoint():
        data = read(isolated_home)
        assert data["parent_session"] == parent.name and data["parent_operation"] == "a" * 32
        assert data["parent_invocation"] == "b" * 32
        return data

    launcher = supervision.Invocation()
    pending = checkpoint()
    assert pending["decision"] == "pending" and pending["session_id"] is None
    monkeypatch.delenv("FREEHAND_SESSION")
    worker = supervision.Invocation(launcher.id)
    worker.session("20261021-093000-123abc", resumed=True)
    assert checkpoint()["resumed"]
    worker.result("interrupted")
    assert checkpoint()["status"] == "interrupted"
    assert launcher.finish(130) == 130
    assert checkpoint()["reason"] == "interrupted"


@pytest.mark.parametrize("parent,operation,invocation", [("bad", "a" * 32, "b" * 32),
                                                       ("20261021-093000-123abc", "A" * 32, "b" * 31),
                                                       ("20261021-093000-123abc", "a" * 33, "x" * 32)])
def test_unknown_or_malformed_links_are_not_recorded(isolated_home, monkeypatch, parent, operation, invocation):
    monkeypatch.setenv("FREEHAND_SESSION", parent)
    monkeypatch.setenv(workers.OPERATION_ENV, operation)
    monkeypatch.setenv(workers.INVOCATION_ENV, invocation)
    supervision.Invocation()
    pending = read(isolated_home)
    assert pending["parent_operation"] is pending["parent_invocation"] is None


@pytest.mark.parametrize("change", [{"parent_operation": []}, {"parent_invocation": "private"},
                                    {"parent_session": None}])
def test_invalid_launch_links_are_held(tmp_path, isolated_home, monkeypatch, change):
    monkeypatch.setenv("FREEHAND_SESSION", str(session.create(tmp_path, interactive=True)))
    monkeypatch.setenv(workers.OPERATION_ENV, "a" * 32)
    launcher = supervision.Invocation()
    launcher.path.write_text(json.dumps({**launcher.record, **change}))
    with pytest.raises(ValueError):
        supervision.Invocation(launcher.id)
    assert launcher.finish(0) == 1
    record = read(isolated_home)
    assert record["reason"] == "invalid_record" and record["parent_operation"] == "a" * 32
    assert "private" not in str(record)


@pytest.mark.parametrize("interactive", [False, True])
def test_nested_worker_records_only_its_immediate_caller(tmp_path, isolated_home, monkeypatch, capsys, interactive):
    from freehand.runtime.agent import Agent

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(workers.INVOCATION_ENV, "c" * 32)  # Never pass a grandparent ID through to Bash.
    child = FakeResponses([[say("child")]])
    command = shlex.join(["env", f"PYTHONPATH={PKG.parent}", f"FREEHAND_HOME={isolated_home}", sys.executable,
                          "-m", "freehand", "--json", "--api-base", child.url, "-p", "test"]) + " > events"
    lead = FakeResponses([[call("bash", 1, command=command, timeout_s=15)], [say("lead")]])
    try:
        if interactive:
            parent = session.create(tmp_path, interactive=True, overrides={"api_base": lead.url, "auth": "none"})
            agent = Agent(parent)
            agent.start()
            assert agent.submit("test") == ("replied", "lead")
            expected = None
        else:
            # The headless parent must pass its own caller's goal through Bash to this nested worker.
            root = session.create(tmp_path, interactive=True)
            goal = {"worker_scope": "d" * 32, "tokens_used": 5}
            monkeypatch.delenv(workers.ADMISSION_ENV, raising=False)
            monkeypatch.setenv("FREEHAND_SESSION", str(root))
            monkeypatch.setenv(workers.GOAL_ENV, goal["worker_scope"])
            assert cli.main(["--json", "--api-base", lead.url, "-p", "test"]) == 0
            start = events(capsys)[0]
            parent, expected = session.find(start["id"]), start["invocation"]
            usage = workers.usage(root, {}, goal)
            assert usage["worker_tokens"] == 301 and usage["nested_tokens"] == 150
            assert usage["combined_tokens"] == 456
        stream = (tmp_path / "events").read_text(encoding="utf-8")
        first, *_, last = map(json.loads, stream.splitlines())
        record = read(isolated_home, first["invocation"])
        assert record["status"] == last["status"] == "done" and record["parent_session"] == parent.name
        assert record["parent_invocation"] == expected
        assert record["parent_operation"] == meta(session.find(first["id"]))["parent_operation"]
        assert "parent_operation" not in stream and "parent_invocation" not in stream
        assert record["parent_operation"] not in stream and (not expected or expected not in stream)
    finally:
        lead.close()
        child.close()


@pytest.mark.parametrize("accepted,as_json", [(False, True), (True, False)])
def test_refusal_holds_without_resubmitting_or_losing_effects(tmp_path, isolated_home, monkeypatch, capsys,
                                                            accepted, as_json):
    monkeypatch.chdir(tmp_path)
    msg = say("")
    msg["content"] = [{"type": "refusal", "refusal": "Private refusal details"}]
    server = (FakeResponses([[call("bash", 1, command="printf x >> ran")], [msg]]) if accepted else DeclineOnce())
    try:
        session.save_setting("api_base", server.url)
        session.save_setting("stream_max_retries", 0)  # no resend budget: the decline must stand at once
        assert cli.main(["-p", "private task"] + (["--json"] if as_json else [])) == 1
    finally:
        server.close()
    out = capsys.readouterr()
    rec = read(isolated_home)
    assert rec["decision"] == "hold" and rec["reason"] == "refusal" and rec["status"] == "stopped_refusal"
    assert rec["worker_exit"] == 0 and rec["cli_exit"] == 1
    assert rec["invocation"] in out.err and "Worker held" in out.err
    assert len(server.requests) == (2 if accepted else 1)
    assert "private" not in str(rec).lower() and "Invalid prompt" not in str(rec)
    if as_json:
        result = json.loads(out.out.splitlines()[-1])
        assert result["status"] == rec["status"] and result["run_usage"] == rec["run_usage"]
        assert result["invocation"] == rec["invocation"]
    else:
        assert not out.out
    if accepted:
        assert (tmp_path / "ran").read_text() == "x" and rec["run_usage"]["tool_calls"] == 1
    else:
        assert not transcript(session.find(rec["session_id"])) and rec["run_usage"]["model_calls"] == 0


def test_real_turn_limit_is_not_success(tmp_path, isolated_home, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    server = FakeResponses([[call("bash", 1, command="true")], [say("not reached")]])
    try:
        d = session.create(tmp_path, interactive=False, overrides={"api_base": server.url, "max_turns": 1})
        assert cli.main(["--json", "--resume", d.name, "-p", "one turn"]) == 1
    finally:
        server.close()
    last = events(capsys)[-1]
    rec = read(isolated_home)
    assert rec["reason"] == "limit" and rec["status"] == last["status"] == "stopped_max_turns"
    assert rec["worker_exit"] == 0 and rec["cli_exit"] == 1 and len(server.requests) == 1


@pytest.mark.parametrize("cause", ["missing credentials", "unknown role", "unknown resume", "bad config"])
def test_startup_failures_have_no_spurious_session_or_usage(tmp_path, isolated_home, monkeypatch, capsys, cause):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    args = ["--json", "-p", "private task"]
    if cause == "unknown role":
        args += ["--agent", "private-role"]
    elif cause == "unknown resume":
        args += ["--resume", "private-name"]
    elif cause == "bad config":
        isolated_home.mkdir(exist_ok=True)
        (isolated_home / "config.json").write_text("not valid JSON")
    assert cli.main(args) == 2
    rec = read(isolated_home)
    assert rec["session_id"] is rec["run_usage"] is None and "private" not in str(rec)
    assert rec["worker_exit"] == rec["cli_exit"] == 2
    assert rec["decision"] == "hold" and rec["reason"] == "startup_error"
    result, = events(capsys)
    assert result["status"] == rec["status"] == "error" and result["invocation"] == rec["invocation"]
    assert result["type"] == "result" and result["error_code"] and result["summary"]


@pytest.mark.parametrize("status,rc,reason", [(None, 0, "missing_result"), ("done", 1, "worker_exit"),
                                             ("stopped_usage_limit", 1, "limit"), ("stopped_max_cost", 0, "limit"),
                                             ("context_full", 0, "context_full"), ("error", 1, "error"),
                                             ("unrecognized private detail", 0, "unknown")])
def test_ambiguous_or_failed_outcomes_are_held(isolated_home, status, rc, reason):
    def run(invocation):
        invocation.session("20261021-093000-123abc", resumed=False)
        if status:
            invocation.result(status, {"input_tokens": "private detail"})
        return rc

    assert supervision.supervise(run) == 1
    record = read(isolated_home)
    assert record["decision"] == "hold" and record["reason"] == reason
    assert record["run_usage"] is None and "private" not in str(record)


def test_no_observer_means_no_spend(tmp_path, monkeypatch, isolated_home, capsys):
    monkeypatch.chdir(tmp_path)
    isolated_home.mkdir(exist_ok=True)
    (isolated_home / "supervision").write_text("occupied")
    monkeypatch.setattr(ui, "run_headless", lambda *a, **kw: pytest.fail("worker started"))
    assert cli.main(["--api-base", "http://127.0.0.1:1", "-p", "task"]) == 1
    assert "Worker held" in capsys.readouterr().err
    assert not session.sessions_dir().exists()


def test_non_workers_do_not_create_records(tmp_path, monkeypatch, isolated_home):
    monkeypatch.chdir(tmp_path)
    assert cli.main(["agent", "list"]) == 0
    assert cli.main(["sessions", "--all"]) == 0
    assert not (isolated_home / "supervision").exists()


@pytest.mark.parametrize("after_result", [False, True])
def test_abrupt_worker_death_is_held_by_launcher(tmp_path, isolated_home, monkeypatch, capsys, after_result):
    script = """
import os
from freehand import supervision, ui

def die(*a, invocation, **kw):
    if AFTER_RESULT:
        invocation.result('done', {k: 0 for k in (*supervision.COUNTERS, 'cost_usd')})
    os._exit(71)

ui.run_headless = die
supervision.worker()
""".replace("AFTER_RESULT", str(after_result))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(pylaunch, "module_command", lambda module: [sys.executable, "-c", script])
    assert supervision.launch(["--api-base", "http://127.0.0.1:1", "-p", "private"], False) == 71
    assert "Worker held" in capsys.readouterr().err
    rec = read(isolated_home)
    assert rec["ended_at"] and rec["decision"] == "hold"
    assert rec["worker_exit"] == rec["cli_exit"] == 71
    assert session.find(rec["session_id"])
    if after_result:
        assert rec["reason"] == "worker_exit" and rec["status"] == "done" and rec["run_usage"]
    else:
        assert rec["reason"] == "missing_result" and rec["status"] is rec["run_usage"] is None


def test_missing_exit_after_result_still_keeps_status_and_usage(isolated_home):
    usage = {key: 1 for key in (*supervision.COUNTERS, "cost_usd")}

    def work(invocation):
        invocation.session("20261021-093000-123abc", resumed=True)
        invocation.result("replied", {**usage, "extra": "private"})
        raise BrokenPipeError("private")

    assert supervision.supervise(work) != 0
    data = read(isolated_home)
    assert data["decision"] == "hold" and data["reason"] == "missing_exit"
    assert data["status"] == "replied" and data["run_usage"] == usage
    assert data["worker_exit"] is None and data["cli_exit"] == 1
    assert "private" not in str(data)


@pytest.mark.parametrize("bad", [b"not-json", b'{"status":"done"}', b'x' * 5000, None, "relinked", "missing_link"])
def test_launcher_rejects_missing_or_inconsistent_checkpoint(isolated_home, bad):
    def run(invocation):
        invocation.session("20261021-093000-123abc", resumed=True)
        invocation.result("done", {k: 0 for k in (*supervision.COUNTERS, "cost_usd")})
        if bad is None:
            invocation.path.unlink()
        elif bad in ("relinked", "missing_link"):
            changed = dict(invocation.record)
            if bad == "relinked":
                changed.update(parent_session="20261021-093000-123def", parent_operation="c" * 32)
            else:
                del changed["parent_operation"]
            invocation.path.write_text(json.dumps(changed))
        else:
            invocation.path.write_bytes(bad)
        return 0

    assert supervision.supervise(run) == 1
    data = read(isolated_home)
    assert data["decision"] == "hold" and data["reason"] == "invalid_record"


@pytest.mark.parametrize("change", [{"input_tokens": -1, "cost_usd": 0}, {"tool_calls": True, "cost_usd": 0},
                                    {"cost_usd": float("inf")}, {}, {"cost_usd": None}, {"cost_known": False},
                                    {"cost_known": False, "cost_usd": 0}, {"cost_known": 0, "cost_usd": None}])
def test_success_requires_valid_usage(isolated_home, change):
    def run(invocation):
        invocation.session("20261021-093000-123abc", resumed=False)
        usage = {k: 0 for k in supervision.COUNTERS}
        invocation.result("replied", {**usage, **change})
        return 0

    assert supervision.supervise(run) == 1
    data = read(isolated_home)
    assert data["decision"] == "hold" and data["reason"] == "invalid_usage" and data["run_usage"] is None


def test_real_cli_pipe_input_named_resume_and_stdout_encoding(tmp_path, isolated_home):
    server = FakeResponses([[say("one")], [say("two")]])
    try:
        (isolated_home / "agents").mkdir(parents=True)
        (isolated_home / "agents/reviewer.md").write_text("---\nname: reviewer\ndescription: Test\n---\nTest")
        session.save_setting("api_base", server.url)
        env = dict(pylaunch.child_env(), PYTHONIOENCODING="utf-8-sig")
        text = "unique π" * 20000
        first = subprocess.run(pylaunch.module_command("freehand", "agent", "run", "reviewer"),
                               input=text.encode(), capture_output=True, cwd=tmp_path, env=env, timeout=20)
        assert first.returncode == 0 and first.stdout.decode("utf-8-sig") == "one\n"
        record = read(isolated_home)
        assert record["decision"] == "review" and text in str(server.requests[0])
        sid = record["session_id"]
        second = subprocess.run(pylaunch.module_command("freehand", "--json", "--resume", sid, "-p", "-"),
                                input=b"private follow-up", capture_output=True, cwd=tmp_path, env=env, timeout=20)
        assert second.returncode == 0
        result = json.loads(second.stdout.splitlines()[-1])
        resumed = read(isolated_home, result["invocation"])
        assert resumed["session_id"] == sid and resumed["invocation"] != record["invocation"]
        assert resumed["resumed"] and resumed["status"] == "replied" and resumed["decision"] == "review"
        assert resumed["run_usage"] == result["run_usage"] != result["usage"]
        assert "private follow-up" in str(server.requests[-1])
    finally:
        server.close()


def test_refusal_does_not_stop_an_independent_worker(isolated_home, tmp_path):
    import threading

    ready, release = threading.Event(), threading.Event()

    def independent(body):
        ready.set()
        if not release.wait(20):
            return [say("timeout")]
        return [say("independent answer")]

    def cli_command(url):
        return pylaunch.module_command("freehand", "--json", "--api-base", url, "-p", "private")

    server = FakeResponses([independent])
    refusal = DeclineOnce()
    session.save_setting("stream_max_retries", 0)  # no resend budget: the held decline must stand at once
    try:
        env = pylaunch.child_env()
        with subprocess.Popen(cli_command(server.url), cwd=tmp_path, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, env=env) as other:
            try:
                assert ready.wait(15)
                held = subprocess.run(cli_command(refusal.url), cwd=tmp_path, capture_output=True, env=env, timeout=15)
                assert held.returncode == 1
                held_result = json.loads(held.stdout.splitlines()[-1])
                assert held_result["status"] == "stopped_refusal"
                run = read(isolated_home, held_result["invocation"])
                assert run["decision"] == "hold" and run["reason"] == "refusal"
                assert len(refusal.requests) == 1
            finally:
                release.set()
            stdout, _ = other.communicate(timeout=15)
            assert other.returncode == 0
            completed = json.loads(stdout.splitlines()[-1])
            assert completed["summary"] == "independent answer"
            peer = read(isolated_home, completed["invocation"])
            assert peer["decision"] == "review" and peer["session_id"] != run["session_id"]
            assert len(server.requests) == 1
    finally:
        release.set()
        refusal.close()
        server.close()


def test_resume_while_busy_returns_a_structured_hold(tmp_path, isolated_home):
    from freehand.runtime import osutil
    from freehand.runtime.agent import Agent

    if not osutil.can_lock():
        pytest.skip("requires session locks")
    server = FakeResponses([[say("should not run")]])
    try:
        d = session.create(tmp_path, interactive=False, overrides={"api_base": server.url})
        with Agent(d)._session_lock():
            cmd = pylaunch.module_command("freehand", "--json", "--resume", d.name, "-p", "private")
            proc = subprocess.run(cmd, cwd=tmp_path, capture_output=True, env=pylaunch.child_env(), timeout=15)
        assert not server.requests and proc.returncode == 2
        assert b"Traceback" not in proc.stderr
        start, result = map(json.loads, proc.stdout.splitlines())
        rec = read(isolated_home, start["invocation"])
        assert rec["invocation"] == result["invocation"] and rec["session_id"] == d.name
        assert result["status"] == rec["status"] == "error" and "already running" in result["summary"]
        assert result["error_code"] == "session_busy" and result["session"] == str(d)
        assert rec["decision"] == "hold" and rec["reason"] == "startup_error" and rec["run_usage"] is None
        assert rec["worker_exit"] == rec["cli_exit"] == 2
    finally:
        server.close()


def test_http_429_policy_decision_is_held_without_a_retry(tmp_path, isolated_home):
    from fake_providers import _Server
    from fakes import send_json

    def flagged(handler, index, body):
        error = {"code": "content_policy_violation", "message": "private provider explanation"}
        send_json(handler, 429, {"error": error}, {"Retry-After": "0"})

    server = _Server(flagged)
    try:
        cmd = pylaunch.module_command("freehand", "--json", "--api-base", server.url, "-p", "private")
        proc = subprocess.run(cmd, cwd=tmp_path, capture_output=True, env=pylaunch.child_env(), timeout=15)
        assert proc.returncode == 1 and len(server.requests) == 1
        stream = list(map(json.loads, proc.stdout.splitlines()))
        assert not any(event["type"] == "retry" for event in stream)
        rec = read(isolated_home, stream[0]["invocation"])
        assert rec["status"] == stream[-1]["status"] == "stopped_refusal"
        assert rec["decision"] == "hold" and rec["reason"] == "refusal" and "private" not in str(rec)
    finally:
        server.close()
