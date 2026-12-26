"""A request-only hold stops dispatch, not jobs already running on their original clocks."""
import json
import os
import signal
import subprocess
import threading
import time

import pytest

from fake_providers import _Server
from fakes import FakeResponses, call, make_session, meta, say, send_sse, stream_events, transcript
from freehand import export, session, stops
from freehand.runtime import pylaunch
from freehand.runtime.agent import Agent, SessionBusy
from repl_driver import wait_until


def gate(name):
    return (f"touch {name}.started; until test -f {name}.release; do sleep .03; done; "
            f"printf x >> {name}.done; echo result-{name}")


@pytest.fixture
def launch(tmp_path):
    work = tmp_path / "work"
    decline = threading.Event()
    server = thread = agent = None
    names = []
    results, notices = [], []

    def start(*jobs, code="invalid_prompt", goal=None, timeout=15, **config):
        nonlocal server, thread, agent
        names.extend(jobs)

        def respond(handler, index, body):
            if index == 1:
                decline.wait(10)
                if code == "refusal":
                    output = [{**say(""), "content": [{"type": "refusal", "refusal": "declined"}]}]
                else:
                    error = {"code": code, "message": "test decision"}
                    return send_sse(handler, [{"type": "response.failed", "response": {"error": error}}])
            elif not index:
                output = []
                for n, name in enumerate(jobs, 1):
                    limit = timeout[name] if isinstance(timeout, dict) else timeout
                    args = {} if limit is None else {"timeout_s": limit}
                    output.append(call("bash", n, command=gate(name), background=True, **args))
            else:
                output = [say("independent answer")]
            send_sse(handler, stream_events({"id": str(index), "status": "completed", "output": output,
                                             "usage": {"input_tokens": 10, "output_tokens": 1}}))

        server = _Server(respond)
        agent = Agent(make_session(tmp_path, server.url, **config))
        agent.log_to_stderr = False
        agent.start()
        agent.observer = lambda kind, data: notices.append(data) if kind == "job_hold" else None
        thread = threading.Thread(target=lambda: results.append(agent.submit("start", goal=goal)))
        thread.start()
        wait_until(lambda: len(server.requests) == 2 and all((work / f"{name}.started").exists() for name in jobs),
                   what="live jobs before the decision")
        return agent, server, thread, decline, results, notices

    try:
        yield start
    finally:
        decline.set()
        if agent:
            agent.cancel()
        for name in names:
            (work / f"{name}.release").touch()
        if thread:
            thread.join(6)
        if server:
            server.close()


def exits(agent):
    return {e["background_id"]: e for e in export.journal(agent.h)
            if e.get("background_id") and e["kind"] == "tool_result"}


def test_hold_preserves_running_jobs_without_setup_and_delivers_receipts_once(tmp_path, launch):
    a, server, thread, decline, results, notices = launch("a", "b", "c", timeout={"a": 1350, "b": 1750, "c": 1570})
    decline.set()
    wait_until(lambda: notices or results, timeout=4, what="request-only hold")
    assert notices and not results and len(server.requests) == 2
    assert meta(a.h)["status"] == "stopped_refusal"
    assert set(notices[0]["jobs"]) == {"t001_c1", "t001_c2", "t001_c3"}
    assert stops.report(a.h).count("pending/unknown") == 3
    assert all(key in a.job_command("/ps", "") for key in notices[0]["jobs"])
    assert a.job_command("/stop", "t001_c2").startswith("Stopping")
    (tmp_path / "work/c.release").touch()
    wait_until(lambda: len(exits(a)) == 2, timeout=4, what="two receipts")
    assert thread.is_alive() and len(server.requests) == 2
    with pytest.raises(SessionBusy):
        Agent(a.h).run()
    (tmp_path / "work/a.release").touch()
    thread.join(5)
    assert results[0][0] == "stopped_refusal" and len(server.requests) == 2
    assert (tmp_path / "work/a.done").read_text() == "x" and not (tmp_path / "work/b.done").exists()
    receipts = exits(a)
    assert receipts["t001_c1"]["exit_code"] == 0 and receipts["t001_c2"]["stop_requested"]
    assert receipts["t001_c3"]["exit_code"] == 0 and (tmp_path / "work/c.done").read_text() == "x"
    assert len(receipts) == 3 and not a.background_jobs() and not a._finished
    local = stops.report(a.h)
    assert local.count("receipt after stop") == 3 and local.count("completed (exit 0)") == 2
    assert "interrupted" in local and "pending/unknown" not in local
    assert all(e["operation"] in local for e in receipts.values())
    assert Agent(a.h).run() == 1 and len(server.requests) == 2
    other = Agent(a.h)
    other.start()
    assert "t001_c1: exit 0" in other.job_command("/ps", "")
    assert other.submit("different question")[0] == "replied"
    sent = json.dumps(server.requests[2])
    # Windows job objects report an exit code instead of a POSIX signal.
    code = receipts["t001_c2"]["exit_code"]
    status = f"signal {-code}" if code < 0 else f"exit {code}"
    assert sent.count("t001_c1: exit 0") == 1 and sent.count(f"t001_c2: {status}") == 1
    assert "stop requested" in sent and sent.count("t001_c3: exit 0") == 1
    assert other.submit("one more")[0] == "replied"
    assert "t001_c1: exit 0" not in json.dumps(server.requests[3])
    assert (tmp_path / "work/a.done").read_text() == "x" and not other.recovery.path.exists()


@pytest.mark.parametrize("action", ["stop", "cancel", "handoff", "timeout"])
def test_held_jobs_stay_bounded_and_stoppable(launch, action):
    a, server, thread, decline, results, notices = launch("a", timeout=2 if action == "timeout" else 15,
                                                        code="refusal")
    decline.set()
    wait_until(lambda: notices or results, what="held jobs")
    assert notices and not results
    if action == "stop":
        assert a.job_command("/stop", "t001_c1").startswith("Stopping")
    elif action == "cancel":
        a.cancel()
    elif action == "handoff":
        a.cancel(drain_until=time.monotonic() + .05)
        a.cancel(drain_until=time.monotonic() + 8)
    thread.join(5)
    assert results[0][0] == "stopped_refusal" and len(server.requests) == 2
    receipt = exits(a)["t001_c1"]
    assert receipt["stop_requested"] and bool(receipt["killed"]) == (action == "timeout")


@pytest.mark.parametrize("code", ["misalignment_policy_violation", "insufficient_quota"])
def test_never_extend_conversation_or_quota_stops(launch, code):
    a, server, thread, decline, results, notices = launch("a", code=code)
    decline.set()
    thread.join(4)
    assert not notices and len(server.requests) == 2
    assert results[0][0] == ("error" if code == "insufficient_quota" else "stopped_refusal")
    assert exits(a)["t001_c1"]["stop_requested"]


def test_untimed_job_uses_bounded_handoff_wait(launch, monkeypatch):
    from freehand.runtime import agent

    assert agent.HANDOFF_GRACE_S == 30
    monkeypatch.setattr(agent, "HANDOFF_GRACE_S", 1)
    a, server, thread, decline, results, notices = launch("a", timeout=None)
    start = time.monotonic()
    decline.set()
    thread.join(5)
    assert notices[0]["jobs"] == {"t001_c1": 1} and time.monotonic() - start >= .9
    assert results[0][0] == "stopped_refusal" and len(server.requests) == 2
    receipt = exits(a)["t001_c1"]
    assert receipt["stop_requested"] and not receipt["killed"]


def test_held_goal_is_blocked_before_wait_and_keeps_its_receipt(tmp_path, launch):
    a, server, thread, decline, results, notices = launch("a", goal="test objective")
    decline.set()
    wait_until(lambda: notices or results, what="wait starts")
    assert notices and a.read_goal()["status"] == "blocked"
    (tmp_path / "work/a.release").touch()
    thread.join(5)
    assert len(server.requests) == 2 and results[0][0] == "stopped_refusal"
    assert a.read_goal()["status"] == "blocked" and "t001_c1: exit 0" in a.goal_status()
    assert a.submit("independent question")[0] == "replied"
    assert "t001_c1: exit 0" not in json.dumps(server.requests[-1]) and a.recovery.path.exists()
    assert "t001_c1: exit 0" in a.goal_status()


@pytest.mark.parametrize("limit", [dict(max_turns=2), dict(goal="--steps 2 demo"), dict(goal="--tokens 20 demo")])
def test_accepted_refusal_at_budget_limit_does_not_gain_time(launch, limit):
    a, server, thread, decline, results, notices = launch("a", code="refusal", **limit)
    decline.set()
    thread.join(4)
    assert not notices and len(server.requests) == 2 and results[0][0] == "stopped_refusal"
    assert exits(a)["t001_c1"]["stop_requested"]


def test_each_timeout_still_runs_from_launch_not_the_hold(launch, tmp_path):
    a, server, thread, decline, results, notices = launch("a", "b", timeout={"a": 15, "b": 3})
    # Allow one second of the second command's budget to pass before returning the provider decision.
    deadline = a._background["t001_c2"].deadline
    wait_until(lambda: time.monotonic() >= deadline - 1.9, timeout=3, what="partially spent job budget")
    decline.set()
    wait_until(lambda: "t001_c2" in exits(a), timeout=5, what="short deadline")
    assert a._background["t001_c2"].deadline == deadline and thread.is_alive()
    assert 0 < notices[0]["jobs"]["t001_c2"] <= 2 < notices[0]["jobs"]["t001_c1"]
    assert exits(a)["t001_c2"]["killed"] and exits(a)["t001_c2"]["duration_s"] == pytest.approx(3, abs=.9)
    assert [key for key, _, _ in a.background_jobs()] == ["t001_c1"]
    (tmp_path / "work/a.release").touch()
    thread.join(5)
    assert len(server.requests) == 2 and results[0][0] == "stopped_refusal"
    assert exits(a)["t001_c1"]["exit_code"] == 0 and exits(a)["t001_c2"]["stop_requested"]


@pytest.mark.parametrize("cancel", [False, pytest.param(True, marks=pytest.mark.skipif(
    os.name == "nt", reason="POSIX signal to launcher"))])
def test_real_headless_automatic_and_signal_hold(tmp_path, isolated_home, cancel):
    command = gate("a")
    refusal = {**say(""), "content": [{"type": "refusal", "refusal": "declined"}]}
    server = FakeResponses([[call("bash", 1, command=command, background=True, timeout_s=20)], [refusal]])
    try:
        args = pylaunch.module_command("freehand", "--api-base", server.url, "--json", "-p", "test")
        with subprocess.Popen(args, cwd=tmp_path, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              env=pylaunch.child_env()) as proc:
            try:
                def waiting():
                    for path in (isolated_home / "sessions").glob("*/log/journal.jsonl"):
                        if any(e["kind"] == "job_hold" for e in export.journal(path.parent.parent)):
                            return True
                    return False

                wait_until(lambda: waiting() or proc.poll() is not None, timeout=10, what="private hold receipt")
                assert proc.poll() is None
                draft, = (isolated_home / "sessions").glob("*/support/turn-2.txt")
                prepared = draft.read_bytes()
                assert b"possible false positive" in prepared and b"t001_c1" not in prepared
                assert not (draft.parent.parent / "log/stops/turn-2.txt").exists()
                if cancel:
                    proc.send_signal(signal.SIGTERM)
                else:
                    (tmp_path / "a.release").touch()
                stdout, _ = proc.communicate(timeout=7)
            finally:
                (tmp_path / "a.release").touch()
                if proc.poll() is None:
                    proc.terminate()
        events = [json.loads(line) for line in stdout.splitlines()]
        record = json.loads((isolated_home / "supervision" / (events[0]["invocation"] + ".json")).read_bytes())
        assert proc.returncode == record["cli_exit"] == (143 if cancel else 1)
        assert record["decision"] == "hold" and record["reason"] == "refusal"
        jobs, = [e["jobs"] for e in events if e["type"] == "job_hold"]
        assert 0 < jobs["t001_c1"] <= 20
        assert events[-1]["status"] == record["status"] == "stopped_refusal"
        assert record["run_usage"] == events[-1]["run_usage"] and len(server.requests) == 2
        assert record["run_usage"]["model_calls"] == 2 and record["run_usage"]["tool_calls"] == 1
        directory = session.find(record["session_id"])
        assert draft.read_bytes() == prepared and draft.parent.parent == directory
        private = (directory / "log/stops/turn-2.txt").read_text(encoding="utf-8")
        assert "receipt after stop" in private and record["invocation"] in private
        assert "t001_c1" in private and "result-a" not in private
        assert b"Support draft" not in stdout and b"support_draft" not in stdout
        receipt = exits(Agent(directory))["t001_c1"]
        if cancel:
            assert receipt["stop_requested"] and not (tmp_path / "a.done").exists()
        else:
            assert receipt["exit_code"] == 0 and (tmp_path / "a.done").read_text() == "x"
    finally:
        server.close()


def test_blocked_display_cannot_extend_deadlines_or_delay_sibling_cleanup(launch):
    a, server, thread, decline, results, _ = launch("a", "b", timeout=2)
    entered, release = threading.Event(), threading.Event()

    def blocked_display(kind, data):
        if kind == "job_hold":
            entered.set()
            release.wait(10)

    a.observer = blocked_display
    decline.set()
    try:
        assert entered.wait(4)
        wait_until(lambda: len(exits(a)) == 2, timeout=4, what="both exits despite a blocked display")
        assert all(e["stop_requested"] for e in exits(a).values())
        assert len(server.requests) == 2 and not a.background_jobs()
    finally:
        release.set()
        thread.join(5)
    assert results[0][0] == "stopped_refusal"


def test_unknown_receipt_is_not_assumed_successful_or_replayed(tmp_path, launch, monkeypatch):
    a, server, thread, decline, results, notices = launch("a")
    decline.set()
    wait_until(lambda: notices, what="held job")

    def fail(*args):
        raise OSError("cannot record exit")

    monkeypatch.setattr(a, "_record_exit", fail)
    (tmp_path / "work/a.release").touch()
    thread.join(5)
    assert results[0][0] == "stopped_refusal" and not exits(a)
    other = Agent(a.h)
    other.start()
    assert "t001_c1: outcome unknown" in other.job_command("/ps", "")
    assert "pending/unknown" in stops.report(a.h)
    assert len(server.requests) == 2 and other.submit("independent question")[0] == "replied"
    assert "t001_c1: outcome unknown" in json.dumps(server.requests[2])
    assert (tmp_path / "work/a.done").read_text() == "x"


@pytest.fixture
def headless_hold(tmp_path):
    command = gate("a")
    refusal = {**say(""), "content": [{"type": "refusal", "refusal": "declined"}]}
    server = FakeResponses([[call("bash", 1, command=command, background=True, timeout_s=12)], [refusal]])
    a = Agent(make_session(tmp_path, server.url))
    a.log_to_stderr = False
    try:
        yield a, server
    finally:
        (tmp_path / "work/a.release").touch()
        server.close()


def test_failed_hold_journal_does_not_remove_durable_refusal(headless_hold, monkeypatch):
    a, server = headless_hold
    record = a.journal

    def fail_hold(kind, **fields):
        if kind == "job_hold":
            raise OSError("cannot journal hold")
        record(kind, **fields)

    monkeypatch.setattr(a, "journal", fail_hold)
    with pytest.raises(OSError, match="cannot journal hold"):
        a.run()
    assert not a.background_jobs() and exits(a)["t001_c1"]["stop_requested"]
    assert meta(a.h)["status"] == "stopped_refusal"
    assert Agent(a.h).run() == 1 and len(server.requests) == 2


def test_headless_hold_keeps_a_late_provisional_edit(tmp_path, headless_hold):
    a, server = headless_hold
    work = tmp_path / "work"
    before = []

    def edit(kind, data):
        if kind == "job_hold":
            before.extend(transcript(a.h))
            (a.h / "transcript.json").write_text(json.dumps({"items": before + [say("edit during wait")]}))
            (work / "a.release").touch()

    a.observer = edit
    a.run()
    assert (work / "a.done").read_text() == "x" and len(server.requests) == 2
    reopened = Agent(a.h)
    reopened.start()
    assert reopened.edited_pending and reopened.items == before + [say("edit during wait")]
    assert "edit during wait" not in (a.state_dir / "transcript.last_good.json").read_text()
    assert reopened.run() == 1 and len(server.requests) == 2


def test_slow_sibling_termination_cannot_extend_another_deadline(launch, monkeypatch):
    from freehand.runtime import osutil, processes

    a, server, thread, decline, results, _ = launch("a", "b", timeout={"a": 2, "b": 1})
    blocked, release = threading.Event(), threading.Event()
    owner, method = (osutil, "kill_tree") if osutil.WINDOWS else (processes, "terminate")
    terminate = getattr(owner, method)
    sibling = a._background["t001_c2"].process

    def slow(proc):
        if proc is sibling:
            blocked.set()
            release.wait(9)
        return terminate(proc)

    monkeypatch.setattr(owner, method, slow)
    decline.set()
    try:
        assert blocked.wait(4)
        wait_until(lambda: "t001_c1" in exits(a), timeout=4, what="job stopped despite slow sibling")
        assert exits(a)["t001_c1"]["stop_requested"] and sibling.poll() is None
    finally:
        release.set()
        thread.join(5)
    assert results[0][0] == "stopped_refusal" and len(server.requests) == 2
    assert exits(a)["t001_c2"]["stop_requested"]
