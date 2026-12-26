"""The launcher checks the worker exit and keeps one private outcome per invocation."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys

import pytest

from fake_providers import DeclineOnce
from fakes import FakeResponses, call, meta, say, transcript
from freehand import cli, session, supervision, ui
from freehand.runtime import pylaunch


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
        assert cli.main(["--resume", sid, "--json", "-p", "private follow-up"]) == 0
        second = events(capsys)
        assert second[0]["invocation"] == second[-1]["invocation"] != one["invocation"]
        two = read(isolated_home, second[-1]["invocation"])
        assert two["run_usage"] == second[-1]["run_usage"] != second[-1]["usage"]
        assert two["run_usage"]["model_calls"] == 1 and two["run_usage"]["tool_calls"] == 0
        assert two["status"] == "replied" and meta(session.find(sid))["status"] == "idle"
        assert two["resumed"] is True and two["session_id"] == sid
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


@pytest.mark.parametrize("as_json", [True, False])
@pytest.mark.parametrize("accepted", [True, False])
def test_refusal_holds_without_resubmitting_or_losing_effects(tmp_path, isolated_home, monkeypatch, capsys,
                                                            accepted, as_json):
    monkeypatch.chdir(tmp_path)
    msg = say("")
    msg["content"] = [{"type": "refusal", "refusal": "Private refusal details"}]
    server = (FakeResponses([[call("bash", 1, command="printf x >> ran")], [msg]]) if accepted else DeclineOnce())
    try:
        session.save_setting("api_base", server.url)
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
    if cause == "missing credentials":
        result, = events(capsys)
        assert result["status"] == rec["status"] == "error" and result["invocation"] == rec["invocation"]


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


@pytest.mark.parametrize("bad", [b"not-json", b'[:]', b'{"status":"done"}', b'x' * 5000, None])
def test_launcher_rejects_missing_or_inconsistent_checkpoint(isolated_home, bad):
    def run(invocation):
        invocation.session("20261021-093000-123abc", resumed=True)
        invocation.result("done", {k: 0 for k in (*supervision.COUNTERS, "cost_usd")})
        if bad is None:
            invocation.path.unlink()
        else:
            invocation.path.write_bytes(bad)
        return 0

    assert supervision.supervise(run) == 1
    data = read(isolated_home)
    assert data["decision"] == "hold" and data["reason"] == "invalid_record"


@pytest.mark.parametrize("change", [{"input_tokens": -1}, {"tool_calls": True}, {"cost_usd": float("inf")}])
def test_success_requires_valid_usage(isolated_home, change):
    def run(invocation):
        invocation.session("20261021-093000-123abc", resumed=False)
        usage = {k: 0 for k in (*supervision.COUNTERS, "cost_usd")}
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
        assert not server.requests and proc.returncode == 1
        assert b"Traceback" not in proc.stderr
        start, result = map(json.loads, proc.stdout.splitlines())
        rec = read(isolated_home, start["invocation"])
        assert rec["invocation"] == result["invocation"] and rec["session_id"] == d.name
        assert result["status"] == rec["status"] == "error" and "already running" in result["summary"]
        assert rec["decision"] == "hold" and rec["run_usage"] is None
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
