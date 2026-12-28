"""Refusal accounting measures outcomes of provider calls, not task completion or ordinary retries."""
from __future__ import annotations

import json

import pytest

import test_retry
from fakes import call, say

scripted = test_retry.runner
FLAGGED = test_retry.FLAGGED


@pytest.fixture
def runner(scripted, monkeypatch):
    # These tests need the real dispatch boundary, after admission but before the simulated response.
    mod, a, waits, seen, sends, stub = scripted

    def script(outcomes):
        stub(outcomes)
        send = a.provider.send

        def dispatch(agent, token, kind):
            agent.sending({"input": agent.items}, "input")
            return send(agent, token, kind)

        monkeypatch.setattr(a.provider, "send", dispatch)
    return mod, a, waits, seen, sends, script


def events(a):
    return [event for event in map(json.loads, a.recovery.journal.read_bytes().splitlines())
            if event.get("kind") == "provider_refusal"]


def test_count_rejections_by_call_not_backoff_or_submission(runner):
    mod, a, waits, seen, sends, script = runner
    flag = mod.StreamFailure("invalid_prompt", json.dumps({"message": FLAGGED + " PRIVATE"}))
    busy = mod._providers.HTTPStatusError(503, "busy", 0)
    stop = mod._providers.HTTPStatusError(403, '{"error":{"code":"content_policy_violation"}}')
    a.cfg["stream_max_retries"] = 2
    script([flag, busy, flag, {"output": [say("accepted")]}, flag, flag, flag, stop])
    assert a.submit("PROMPT")[0] == "replied"
    assert a.submit("test")[0] == "stopped_refusal"
    assert a.submit("test")[0] == "stopped_refusal"
    assert len(waits) == 5 and len(sends) == 8
    records = events(a)
    assert [(r["outcome"], r["flags"], r["retries"]) for r in records] == [
        ("pending", 1, 0), ("pending", 1, 1), ("pending", 2, 1), ("pending", 2, 2), ("recovered", 2, 2),
        ("pending", 1, 0), ("pending", 1, 1), ("pending", 2, 1), ("pending", 2, 2), ("exhausted", 3, 2),
        ("not_retried", 1, 0)]
    assert len({r["id"] for r in records}) == 3
    assert [r["id"] for r in records] == [e["id"] for k, e in seen if k == "provider_refusal"]
    assert not any(s in str(records) for s in ("PROMPT", "PRIVATE", "accepted", "https://", "req_"))
    assert "provider_refusal" not in str(sends)


@pytest.mark.parametrize("end,expected", [("accepted-refusal", "stopped"), ("other-error", "unknown"),
                                          ("cancel", "interrupted"), ("budget", "exhausted")])
def test_no_false_recovery_or_attempt_when_no_resend(runner, end, expected):
    mod, a, _, _, sends, script = runner
    flag = mod._providers.HTTPStatusError(400, json.dumps({"message": FLAGGED}), 1)
    after = {"output": [{"type": "refusal"}]} if end == "accepted-refusal" else mod._providers.HTTPStatusError(401, "")
    script([flag, after, {"output": [say("independent")]}])
    if end == "budget":
        a.cfg["retry_budget_s"] = 0
    if end == "cancel":
        a._sleep = lambda _: a.cancel()
        with pytest.raises(mod.Cancelled):
            a.submit("test")
    else:
        assert a.submit("test")[0] == ("error" if end == "other-error" else "stopped_refusal")
    last = events(a)[-1]
    assert last["outcome"] == expected
    assert last["retries"] == len(sends) - 1 == int(end in ("accepted-refusal", "other-error"))
    assert last["flags"] == (2 if end == "accepted-refusal" else 1)
    script([{"output": [say("independent")]}])
    assert a.submit("independent")[0] == "replied" and events(a)[-1] == last


@pytest.mark.parametrize("response,outcome", [([say("")], "unknown"), ([call("bash", 1, command="true")], "recovered")])
def test_recovery_is_about_this_call_not_the_following_answer(runner, response, outcome):
    mod, a, _, _, sends, script = runner
    flag = mod.StreamFailure(None, json.dumps({"message": FLAGGED}))
    script([flag, {"output": response}, {"output": [say("final answer")]}])
    assert a.submit("go") == ("replied", "final answer") and len(sends) == 3
    assert events(a)[-1]["outcome"] == outcome and events(a)[-1]["turn"] == 1


def test_receipt_logging_is_best_effort_and_never_causes_a_retry(runner, monkeypatch):
    mod, a, _, seen, sends, script = runner
    write = a.journal

    def fail(kind, **fields):
        if kind == "provider_refusal":
            raise OSError("storage unavailable")
        write(kind, **fields)

    monkeypatch.setattr(a, "journal", fail)
    failure = mod.StreamFailure(None, json.dumps({"message": FLAGGED}))
    script([failure, {"output": [say("ok")]}, {"output": [{"type": "refusal"}]}])
    assert a.submit("test") == ("replied", "ok")
    assert a.submit("next")[0] == "stopped_refusal" and len(sends) == 3
    assert not events(a)
    assert [e["outcome"] for k, e in seen if k == "provider_refusal"] == [
        "pending", "pending", "recovered", "not_retried"]


def test_report_excludes_copies_and_uses_the_first_flag_date_and_original_model(tmp_path, monkeypatch, capsys):
    from freehand import cli, refusals, session, stats
    from freehand.runtime.agent import Agent

    now = 1_800_000_000
    monkeypatch.setattr(refusals.time, "time", lambda: now)
    monkeypatch.setattr(stats, "collect", lambda *_: pytest.fail("read unrelated tools"))
    lead = Agent(session.create(tmp_path, interactive=True))
    lead.start()
    lead.add_user_context("PRIVATE")
    child = Agent(session.create(tmp_path / "second", interactive=False))
    # Parent metadata on a new worker comes from the actual caller, not the named role.
    monkeypatch.setenv("FREEHAND_SESSION", str(lead.h))
    cli._record_parent(child.h, "reviewer")
    lead.meta["turn"] = child.meta["turn"] = 1
    lead.save_meta()
    child.save_meta()

    def record(client, digit, outcome, flags, retries, ts=now - 1):
        client.journal("provider_refusal", ts=ts, turn=digit, id=str(digit) * 32, outcome=outcome,
                       flags=flags, retries=retries, model="gpt-6.3-astra", extra="PRIVATE")

    record(lead, 1, "pending", 1, 0)
    record(lead, 1, "recovered", 1, 1)
    record(lead, 1, "pending", 1, 0)  # duplicate echo, not a second call
    branch = session.fork(lead.h)
    assert not refusals.records(branch)
    record(lead, 2, "pending", 1, 0, now - 8 * 86400)
    record(lead, 2, "recovered", 1, 1)
    record(child, 3, "recovered", 2, 2)
    record(child, 4, "exhausted", 3, 2)
    child.journal("turn_end", turn=4, status="stopped_refusal")
    record(lead, 5, "not_retried", 1, 0)
    lead.journal("refusal", turn=5)
    lead.journal("turn_end", turn=5, status="stopped_refusal")
    rows = refusals.collect(7)
    assert len(rows) == 4 and sum(r["worker"] for r in rows) == 2
    assert all(r["model"] == "gpt-6.3-astra" for r in rows)
    assert cli.main(["stats", "--refusals", "--days", "7", "--by-model"]) == 0
    out = capsys.readouterr().out
    assert "4 affected calls · 7 flags/refusals · 5 retry attempts on 3 calls" in out
    assert "66.7% (2/3)" in out and "50.0% (2/4)" in out
    assert "Lead" in out and "Workers" in out and "Model: gpt-6.3-astra" in out and "PRIVATE" not in out
    assert len(refusals.collect(10)) == 5
    assert cli.main(["stats", "--refusals", "--days", "0"]) == 0
    assert "No provider" in capsys.readouterr().out


def test_old_damaged_and_interrupted_history_is_not_guessed_or_double_counted(tmp_path):
    from freehand import refusals
    from freehand.runtime.agent import Agent
    a = Agent(tmp_path)
    a.meta["turn"] = 1
    a.journal("provider_flag", number=1)
    assert "Retry attempts N/A" in " ".join(refusals.summary(refusals.records(tmp_path)))
    a.journal("refusal", details="PRIVATE")
    a.journal("turn_end", status="stopped_refusal")
    a.journal("finish", status="stopped_refusal")
    old, = refusals.records(tmp_path)
    assert old["flags"] == 2 and old["outcome"] == "legacy"
    assert "Retry attempts N/A" in " ".join(refusals.summary([old]))
    for flags in (0, True, [], 999):
        a.journal("provider_refusal", turn=2, flags=flags, id="b" * 32, outcome="recovered", retries=1)
    a.journal("provider_refusal", turn=2, flags=1, id="a" * 32, outcome="pending", retries=0, model="\033[1m")
    a.journal("provider_refusal", turn=2, flags=1, id="other", outcome="recovered", retries=1)
    with a.recovery.journal.open("ab") as f:
        f.write(b'{"kind":"provider_refusal",\n')
    rows = refusals.records(tmp_path, busy=True)
    assert len(rows) == 2 and {r["outcome"] for r in rows} == {"legacy", "pending"}
    assert all(r["model"] == "unknown" for r in rows)
    assert "PRIVATE" not in str(rows) and "recovery: N/A" in " ".join(refusals.summary(rows))
    assert {r["outcome"] for r in refusals.records(tmp_path, busy=False)} == {"legacy", "unknown"}
    a.journal("interrupt", turn=2)
    assert {r["outcome"] for r in refusals.records(tmp_path)} == {"legacy", "interrupted"}


def test_json_receipts_share_an_id_and_expose_counts_not_diagnostics(tmp_path, capsys, monkeypatch):
    from fake_providers import DeclineOnce
    from freehand import cli, control, refusals, session

    monkeypatch.chdir(tmp_path)
    srv = DeclineOnce()
    try:
        session.save_setting("api_base", srv.url)
        assert cli.main(["--json", "-p", "PRIVATE"]) == 0
        stream = [json.loads(s) for s in capsys.readouterr().out.splitlines()]
        assert stream[-1]["status"] == "done" and len(srv.requests) == 2
        snapshots = [e for e in stream if e["type"] == "provider_refusal"]
        assert [(s["flags"], s["retries"], s["outcome"]) for s in snapshots] == [
            (1, 0, "pending"), (1, 1, "pending"), (1, 1, "recovered")]
        assert len({s["id"] for s in snapshots}) == 1
        assert all(set(s) == {"type", "id", "turn", "flags", "retries", "outcome"} for s in snapshots)
        d = session.find(stream[0]["id"])
        record, = refusals.records(d)
        assert record["outcome"] == "recovered" and record["retries"] == 1
        notice, = [e for e in control.history(d) if e["type"].startswith("provider_")]
        assert notice["id"] == snapshots[-1]["id"] and notice["outcome"] == "recovered"
        assert set(notice) == {"type", "id", "at", "flags", "retries", "outcome"}
    finally:
        srv.close()


def test_usage_includes_local_retries_on_reopen_without_a_model_call(tmp_path):
    from fake_providers import DeclineOnce
    from freehand import session
    from repl_driver import Driver, wait_until

    server = DeclineOnce()
    try:
        session.save_setting("api_base", server.url)
        d = session.create(tmp_path, interactive=True)
        for reopen in (False, True):
            drv = Driver(d, tmp_path)
            try:
                if not reopen:
                    drv.turn("test")
                drv.send("/usage\r")
                wait_until(lambda: "Retry recovery:" in drv.out, what="local provider metrics")
                assert "1 affected call · 1 flag/refusal · 1 retry attempt on 1 call" in drv.out
                assert "100.0% (1/1)" in drv.out and drv.out.count("1 retry · recovered") == 1
            finally:
                drv.quit()
        assert len(server.requests) == 2
    finally:
        server.close()


def test_closed_admission_before_dispatch_is_not_a_retry(tmp_path, monkeypatch):
    from fake_providers import DeclineOnce
    from freehand import session
    from freehand.runtime.agent import Agent, Cancelled
    server = DeclineOnce()
    try:
        a = Agent(session.create(tmp_path, interactive=True, overrides={"api_base": server.url}))
        a.start()
        a._sleep = lambda _: monkeypatch.setattr(a._admission, "closed", lambda: True)
        with pytest.raises(Cancelled):
            a.submit("test")
        assert len(server.requests) == 1 and events(a)[-1]["outcome"] == "interrupted"
        assert events(a)[-1]["retries"] == 0
    finally:
        server.close()


def test_plain_worker_does_not_add_receipts_to_parent_output(tmp_path, monkeypatch, capsys):
    from fake_providers import DeclineOnce
    from freehand import cli, session
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FREEHAND_SESSION", str(session.create(tmp_path, interactive=True)))
    server = DeclineOnce()
    try:
        assert cli.main(["--api-base", server.url, "-p", "example"]) == 0
        captured = capsys.readouterr()
        assert captured.out.strip() == "New answer." and "Request flagged by" not in captured.err
    finally:
        server.close()


def test_private_legacy_labels_and_old_fork_are_not_counted_twice(tmp_path, monkeypatch):
    from freehand import refusals, session
    from freehand.runtime.agent import Agent
    a = Agent(session.create(tmp_path, interactive=True))
    a.start()
    a.meta["turn"] = 1
    a.journal("turn_end", ts=100, status="stopped_refusal", provider_stop={"model": "PRIVATE_SENTINEL"})
    a.save_state()
    branch = session.fork(a.h)
    info = branch / "session.json"
    fields = json.loads(info.read_bytes())
    fields.pop("fork_journal_position", None)  # branch copied before this version
    info.write_text(json.dumps(fields))
    monkeypatch.setattr(refusals.time, "time", lambda: 200)
    rows = refusals.collect(1)
    assert "PRIVATE" not in str(rows)
    assert len(rows) == 1 and rows[0]["outcome"] == "legacy"


@pytest.mark.parametrize("kind,outcome", [("interrupt", "interrupted"), ("user", "unknown")])
def test_stale_pending_is_not_active_during_an_unrelated_turn(tmp_path, kind, outcome):
    from freehand import control, refusals
    from freehand.runtime.agent import Agent
    a = Agent(tmp_path)
    with a._session_lock():
        a.journal("provider_refusal", turn=1, id="1" * 32, flags=1, retries=0, outcome="pending")
        a.journal(kind, turn=1)
        a.journal("model_call", turn=2)
        row, = refusals.records(a.h, busy=True)
        notice, = (e for e in control.history(a.h) if e["type"] == "provider_refusal")
        assert row["outcome"] == notice["outcome"] == outcome


def test_usage_reads_only_new_complete_records_and_resets_on_replacement(tmp_path, monkeypatch):
    from pathlib import Path
    from freehand import refusals
    from freehand.runtime.agent import Agent

    a = Agent(tmp_path)
    a.meta["turn"] = 1
    a.journal("user", text="x" * 200000)
    a.journal("provider_refusal", id="a" * 32, outcome="pending", retries=0, flags=1)
    path = a.recovery.journal
    prefix = path.stat().st_size
    final = json.dumps(dict(ts=1, kind="provider_refusal", id="a" * 32, outcome="recovered",
                            turn=1, retries=1, flags=1)).encode()
    with path.open("ab") as f:
        f.write(final[:50])
    pending, = refusals.records(a.h, busy=True)
    assert pending["outcome"] == "pending"
    with path.open("ab") as f:
        f.write(final[50:] + b"\n")
    original = Path.open
    reads = []

    def opened(p, *args, **kwargs):
        f = original(p, *args, **kwargs)
        if p == path:
            read = f.readline

            def bounded(size):
                reads.append(f.tell())
                return read(size)

            f.readline = bounded
        return f

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", opened)
        for _ in range(2):
            recovered, = refusals.records(a.h)
            assert recovered["outcome"] == "recovered"
        assert reads == [prefix]
    path.write_bytes(b'{"kind":"turn_end","status":"stopped_refusal","turn":4,"ts":4}\n')
    stop, = refusals.records(a.h)
    assert stop["outcome"] == "legacy" and stop["retries"] is None
