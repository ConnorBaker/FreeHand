"""Local-only stop diagnostics, receipt reconciliation and reopening without model replay."""
from __future__ import annotations

import json

import pytest

from fake_providers import _Server, DeclineOnce
from fakes import FakeResponses, meta, say, send_json, send_sse, stream_events, transcript
from freehand import cli, export, session, stops, supervision
from freehand.runtime import agent, providers
from repl_driver import Driver


def client(tmp_path, server, **cfg):
    d = session.create(tmp_path, interactive=True,
                       overrides={"api_base": server.url, "auth": "none", "model": "gpt-6.3-astra", **cfg})
    a = agent.Agent(d)
    a.start()
    a.log_to_stderr = False
    a._sleep = lambda seconds: pytest.fail("unexpected backoff")
    return a


def receipts(d):
    return [e for e in export.journal(d) if e.get("kind") == "turn_end" and e.get("status") == "stopped_refusal"]


@pytest.mark.parametrize("ids,expected", [
    (["req_test42"], "req_test42"), ([], None), (["req_first", "req_second"], None),
    (["req_bad?BODY_SENTINEL"], None), (["req_" + "a" * 125], None), (["resp_not_a_request"], None),
])
def test_http_stop_is_private_and_reports_never_invoke_the_model(tmp_path, ids, expected, monkeypatch, capsys):
    def respond(h, index, body):
        h.send_response(401)
        for value in ids:
            h.send_header("X-request-ID", value)
        h.send_header("X-Diagnostic", "HEADER_SENTINEL")
        h.end_headers()
        h.wfile.write(json.dumps({"error": {"code": "invalid_prompt", "message": "BODY_SENTINEL",
                                           "request_id": "req_body"}}).encode())

    srv = _Server(respond)
    try:
        a = client(tmp_path, srv)
        auth = []
        a.credentials = lambda force=False: (auth.append(force), "chatgpt")
        real_hash = a.meta["src_hash"]
        a.meta.update(src_hash="0" * 64, version="old")
        assert a.submit("PROMPT_SENTINEL")[0] == "stopped_refusal"
        rec, = receipts(a.h)
        e = rec["provider_stop"]
        assert e["request_id"] == expected and e["response_id"] is None
        assert e["src_hash"] == real_hash and e["version"] == agent.VERSION and e["model"] == "gpt-6.3-astra"
        assert e["http_status"] == 401 and e["source"] == "http_error" and e["transport"] == "http"
        assert e["signal"] == "prompt_rejection" and e["code"] == "invalid_prompt" and e["scope"] == "request"
        assert rec["local_only"] == 1 and "declined" in rec["summary"] and not transcript(a.h)
        assert a.meta["model_calls"] == a.meta["tool_calls"] == 0
        old = meta(a.h)
        monkeypatch.setattr("freehand.runtime.calltrace.Reader", lambda *args: pytest.fail("read call trace"))
        capsys.readouterr()
        assert cli.main(["trace", a.h.name, "--stops"]) == 0
        local = capsys.readouterr().out
        assert real_hash in local and "turn 1" in local
        monkeypatch.setattr(stops, "_workers", lambda *args: pytest.fail("read worker records for Support"))
        assert cli.main(["trace", a.h.name, "--support"]) == 0
        draft = capsys.readouterr().out
        assert "possible false positive" in draft and "UTC" in draft and "HTTP status: 401" in draft
        assert f"Provider request ID: {expected or 'unknown'}" in draft
        for hidden in ("SENTINEL", "req_body", srv.url, str(tmp_path), a.h.name):
            assert hidden not in json.dumps(e) + draft + local
        assert real_hash not in draft and "turn 1" not in draft
        assert a.support_path.read_text(encoding="utf-8") == draft
        assert meta(a.h) == old and receipts(a.h) == [rec]
        assert len(srv.requests) == 1 and auth == [False]
    finally:
        srv.close()


@pytest.mark.parametrize("stream", [False, True])
def test_retry_and_subsequent_requests_cannot_supply_each_others_ids(tmp_path, stream):
    def respond(h, index, body):
        if index == 0:
            return send_json(h, 503, {"error": {"message": "busy"}}, {"X-Request-ID": "req_retry"})
        if index == 1:
            h.send_response(200)
            h.send_header("Content-Type", "text/event-stream" if stream else "application/json")
            h.send_header("X-Request-Id", "req_current")
            h.end_headers()
            failure = {"type": "response.failed", "response": {"error": {"code": "cyber_policy"}, "id": "resp_x"}}
            text = json.dumps(failure)
            h.wfile.write((f"data: {text}\n\n" if stream else text).encode())
        elif index == 2:
            send_sse(h, [{"type": "error", "code": "invalid_prompt", "event_id": "resp_not_a_response"}])
        else:
            send_sse(h, stream_events({"id": "resp_ok", "status": "completed", "output": [say("ok")]}))

    srv = _Server(respond)
    try:
        a = client(tmp_path, srv)
        waits = []
        a._sleep = waits.append
        for text in ("one", "two"):
            assert a.submit(text)[0] == "stopped_refusal"
        assert a.submit("independent")[0] == "replied"
        assert len(srv.requests) == 4 and len(waits) == 1
        first, second = [r["provider_stop"] for r in receipts(a.h)]
        assert first["source"] == ("sse" if stream else "json") and first["http_status"] == 200
        assert first["request_id"] == "req_current" and first["response_id"] == "resp_x"
        assert first["code"] == "cyber_policy" and first["signal"] == "policy_flag"
        assert not second["request_id"] and not second["response_id"] and second["source"] == "sse"
        assert a.last_stop is None
        assert "req_current" not in json.dumps(srv.requests) + json.dumps(transcript(a.h))
        assert "resp_x" not in stops.report(a.h, support=True)
        assert "req_current" in stops.report(a.h, support=True, turn=1)
        assert "req_retry" not in stops.report(a.h, turn=1)
        assert "Earlier stops" in stops.report(a.h)
        assert sorted(p.name for p in (a.h / "support").iterdir()) == ["turn-1.txt", "turn-2.txt"]
        for turn in (1, 2):
            expected = stops.report(a.h, support=True, turn=turn)
            assert (a.h / f"support/turn-{turn}.txt").read_text(encoding="utf-8") == expected + "\n"
        assert a.support_path is None and not stops.preview(meta(a.h))
    finally:
        srv.close()


@pytest.mark.parametrize("status", [None, 403, 404])
def test_ws_failure_identifies_upgrade_or_response_not_both(tmp_path, monkeypatch, status):
    srv = FakeResponses([])
    attempts = []
    error = {"code": agent.CONVERSATION_STOP}
    ws = providers._wsclient()

    class Socket:
        closed = False

        def __init__(self, *args, **kwargs):
            attempts.append(self)
            if status:
                raise ws.HandshakeError(status, json.dumps(error), {"x-request-id": "req_upgrade"})

        def send_json(self, value):
            assert value["type"] == "response.create"

        def recv_json(self):
            return {"type": "response.failed", "response": {"id": "resp_stream", "error": error}}

        def close(self):
            self.closed = True

    monkeypatch.setattr(ws, "WebSocket", Socket)
    try:
        a = client(tmp_path, srv, mid_turn_steering=True)
        a.steerable = True
        a._http_evidence = (200, "req_stale", True)
        assert a.submit("one")[0] == "stopped_refusal"
        assert agent.Agent(a.h).run() == 1
        assert a.submit("blocked")[0] == "stopped_refusal"
        rec, = receipts(a.h)
        e = rec["provider_stop"]
        assert e["scope"] == "conversation" and e["transport"] == "websocket"
        assert e["http_status"] == status and e["source"] == ("upgrade" if status else "stream")
        assert e["request_id"] == ("req_upgrade" if status else None)
        assert e["response_id"] == (None if status else "resp_stream")
        assert len(attempts) == 1 and not srv.requests
    finally:
        srv.close()


@pytest.mark.parametrize("status,code", [(400, "invalid_prompt"), (429, "insufficient_quota"), (403, "denied")])
def test_nonrefusals_do_not_create_false_positive_drafts(tmp_path, status, code):
    def respond(h, index, body):
        send_json(h, status, {"error": {"code": code, "message": "Invalid type for input"}},
                  {"x-request-id": "req_not_a_stop"})

    srv = _Server(respond)
    try:
        a = client(tmp_path, srv)
        assert a.submit("test")[0] == "error" and len(srv.requests) == 1
        assert not receipts(a.h) and stops.report(a.h, support=True) is None
        assert not (a.h / "support").exists() and not (a.h / "log/stops").exists()
    finally:
        srv.close()


def test_first_decline_visible_on_reopen_without_adding_to_the_next_request(tmp_path):
    srv = DeclineOnce()
    try:
        a = client(tmp_path, srv, stream_max_retries=0)  # no resend budget: the decline must stand at once
        drv = Driver(a.h, tmp_path)
        try:
            drv.turn("unaccepted")
            assert "Support draft (local · not sent)" in drv.out and not transcript(a.h)
            draft = a.h / "support/turn-1.txt"
            private = a.h / "log/stops/turn-1.txt"
            text = draft.read_text(encoding="utf-8").rstrip()
            assert text == stops.report(a.h, support=True) and text in drv.out
            assert str(draft) in drv.out and str(private) in drv.out
            assert private.read_text(encoding="utf-8").rstrip() == stops.report(a.h)
            event, = receipts(a.h)
            assert event["provider_stop"]["surface"] == "terminal"
            assert event["provider_stop"]["code"] is None and event["provider_stop"]["signal"] == "policy_flag"
        finally:
            drv.quit()
        again = Driver(a.h, tmp_path)
        try:
            assert "Previous request stopped" in again.out and len(srv.requests) == 1
            assert text in again.out and str(draft) in again.out and str(private) in again.out
            again.turn("another task")
            assert "New answer." in again.out and len(srv.requests) == 2
            hidden = ("unaccepted", "--stops", "provider_stop", "Support draft", "Subject:")
            assert all(x not in str(srv.requests[1]) for x in hidden)
        finally:
            again.quit()
    finally:
        srv.close()


def test_crash_recording_turn_end_does_not_resend_or_double_count(tmp_path, monkeypatch):
    refusal = {**say(""), "content": [{"type": "refusal", "refusal": "no"}]}
    srv = FakeResponses([[refusal]])
    try:
        a = client(tmp_path, srv)
        write = a.journal

        def fail(kind, **fields):
            if kind == "turn_end":
                raise OSError("simulated full disk")
            write(kind, **fields)

        monkeypatch.setattr(a, "journal", fail)
        with pytest.raises(OSError, match="full disk"):
            a.submit("test")
        assert agent.Agent(a.h).run() == 1 and len(srv.requests) == 1
        assert meta(a.h)["status"] == "stopped_refusal" and meta(a.h)["model_calls"] == 1
        draft = stops.preview(meta(a.h))["support_draft"]
        assert a.support_path.read_text(encoding="utf-8") == draft + "\n"
    finally:
        srv.close()


def append(d, *events):
    (d / "log").mkdir(parents=True, exist_ok=True)
    with (d / "log" / "journal.jsonl").open("a", encoding="utf-8") as f:
        for event in events:
            print(json.dumps(event), file=f)


def test_no_trace_legacy_unsafe_fields_and_missing_ids(tmp_path, capsys):
    d = session.create(tmp_path, interactive=True)
    marker = "PRIVATE_SENTINEL\nhttps://example.invalid/?body=secret"
    raw = {k: marker for k in ("surface", "request_id", "code", "signal", "provider", "model", "transport",
                               "source", "http_status", "scope", "response_id", "src_hash", "version")}
    raw["phase"] = [marker]
    append(d, {"turn": 97, "kind": "turn_end", "status": "stopped_refusal", "summary": marker, "ts": 2.25},
           {"turn": 98, "kind": "refusal", "details": marker},
           {"turn": 98, "kind": "turn_end", "status": "stopped_refusal", "summary": marker, "provider_stop": raw},
           {"turn": 98, "kind": "finish", "status": "stopped_refusal", "summary": marker})
    assert cli.main(["trace", d.name, "--support", "--turn", "97"]) == 0
    text = capsys.readouterr().out
    assert "1970-01-01T00:00:02.250Z" in text and "Provider request ID: unknown" in text
    assert "HTTP status: unknown" in text and "scope=request" not in text
    assert "SENTINEL" not in text + stops.report(d) + stops.report(d, support=True)
    assert len(stops._stops(d, local=True)) == 2
    assert cli.main(["trace", d.name, "--support", "--turn", "99"]) == 1
    assert cli.main(["trace", d.name, "--support", "--request", "1"]) == 2
    assert not capsys.readouterr().out


def test_reconciliation_only_follows_exact_receipts(tmp_path, isolated_home):
    d = session.create(tmp_path, interactive=True)
    parent, one, two, three, other = [letter * 32 for letter in "abcde"]
    sid = "20260101-010101-aaaaaa"

    def bash(op, job, **extra):
        return dict(turn=1, tool="bash", kind="tool_call", operation=op, background_id=job, **extra)

    def worker(num, op, status, decision, rc, caller=parent):
        inv = f"{num:032x}"
        info = dict(schema=1, invocation=inv, parent_session=d.name, parent_operation=op, parent_invocation=caller,
                    session_id=sid, status=status, worker_exit=rc, cli_exit=rc, decision=decision, resumed=False,
                    started_at="2026-01-01T01:01:01+00:00", ended_at="2026-01-01T01:01:02+00:00",
                    run_usage={k: num for k in (*supervision.COUNTERS, "cost_usd")})
        info["reason"] = supervision._reason(info, rc)
        path = isolated_home / "supervision" / f"{inv}.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(info))
        return inv

    done = worker(1, one, "done", "review", 0)
    interrupted = worker(2, two, "interrupted", "hold", 143)
    refused = worker(3, two, "stopped_refusal", "hold", 1)
    append(d.parent / sid, dict(turn=1, kind="turn_end", invocation=refused, status="stopped_refusal",
                                provider_stop={"scope": "request"}))
    pending = worker(4, three, "done", "pending", None)
    resumed = worker(5, other, "done", "review", 0)
    unrelated = worker(6, three, "done", "review", 0, other)
    blocked = worker(7, two, "stopped_refusal", "hold", 1)
    append(d, bash(one, "t001_c1"), bash(two, "t001_c2"), bash(three, "t001_c3"),
           dict(bash(one, "t001_c1"), kind="tool_result", exit_code=0),
           dict(turn=2, kind="turn_end", invocation=parent, status="stopped_refusal", after_turn=0))
    before = stops.report(d)
    assert "pending/unknown" in before and "receipt after stop" not in before
    append(d, dict(bash(two, "t001_c2"), kind="tool_result", exit_code=-15, stop_requested=True),
           dict(turn=2, kind="finish", status="stopped_refusal"), bash(other, "t003_c1"))
    text = stops.report(d)
    assert text.startswith("Lead stop") and text == stops.report(d)
    assert "completed (exit 0)" in text and "interrupted (exit -15); receipt after stop" in text
    assert "worker refusal" in text and "completed; review required" in text and text.count("pending/unknown") == 2
    assert all(text.count(inv) == 1 for inv in (done, interrupted, refused, pending, blocked))
    assert text.count("independent worker refusal") == 1 and "new provider decision unconfirmed" in text
    assert resumed not in text and unrelated not in text and other not in text
    draft = stops.report(d, support=True)
    assert all(v not in draft for v in (parent, one, two, three, done, interrupted, refused, sid, "t001_c1"))


def test_classifier_guard_precedes_fallible_refusal_logging(tmp_path, monkeypatch):
    refusal = {**say(""), "content": [{"type": "refusal", "refusal": "declined"}]}
    srv = FakeResponses([[refusal]])
    try:
        a = client(tmp_path, srv)

        def fail(n, kind, **fields):
            if kind == "refusal":
                raise OSError("simulated trace failure")

        monkeypatch.setattr(a.trace, "note", fail)
        assert a.submit("first")[0] == "stopped_refusal"
        assert receipts(a.h)[0]["trace_incomplete"] is True
        assert meta(a.h)["status"] == "stopped_refusal"
        assert agent.Agent(a.h).run() == 1 and len(srv.requests) == 1 and meta(a.h)["model_calls"] == 1
    finally:
        srv.close()


def test_sdk_fallback_code_is_not_an_observed_http_status(tmp_path, monkeypatch):
    def sdk_failure(a, token, kind):
        a._last_transport = "copilot-sdk"
        raise providers.HTTPStatusError(400, '{"error":{"code":"invalid_prompt"}}')

    srv = FakeResponses([])
    try:
        a = client(tmp_path, srv)
        monkeypatch.setattr(a.provider, "send", sdk_failure)
        assert a.submit("question")[0] == "stopped_refusal"
        e = receipts(a.h)[0]["provider_stop"]
        assert e["source"] == "sdk" and e["http_status"] is None
        assert "HTTP status: unknown" in stops.report(a.h, support=True)
    finally:
        srv.close()


@pytest.mark.parametrize("damage", [None, "session_id", "ended_at", "reason", "run_usage", "worker_exit", "decision"])
def test_legacy_headless_operation_link_does_not_validate_incomplete_results(tmp_path, monkeypatch, damage):
    d = session.create(tmp_path, interactive=False)
    op = "a" * 32
    monkeypatch.setenv("FREEHAND_SESSION", str(d))
    monkeypatch.setenv("FREEHAND_PARENT_OPERATION", op)
    monkeypatch.setenv("FREEHAND_PARENT_INVOCATION", "c" * 32)
    worker = supervision.Invocation()
    worker.session("20260101-010101-aaaaaa", False)
    worker.result("done", {k: 1 for k in (*supervision.COUNTERS, "cost_usd")})
    assert worker.finish(0) == 0
    if damage:
        record = json.loads(worker.path.read_bytes())
        record[damage] = "hold" if damage == "decision" else None
        worker.path.write_text(json.dumps(record))
    append(d, dict(kind="tool_call", turn=1, tool="bash", operation=op),
           dict(kind="turn_end", turn=2, status="stopped_refusal"))
    text = stops.report(d)
    assert "legacy operation link" in text and worker.id in text
    assert ("pending/unknown; legacy" if damage else "completed; review required; legacy") in text
    assert ("completed; review required" in text) == (not damage)


@pytest.mark.parametrize("signal", ["invalid_prompt", agent.CONVERSATION_STOP, "content_filter"])
def test_response_trace_failure_cannot_mask_provider_stop(tmp_path, monkeypatch, signal):
    def respond(h, index, body):
        if signal == "content_filter":
            send_json(h, 200, {"status": "incomplete", "incomplete_details": {"reason": signal},
                               "output": [], "usage": {"input_tokens": 8}})
        else:
            send_json(h, 400, {"error": {"code": signal}}, {"X-Request-Id": "req_safe"})

    srv = _Server(respond)
    try:
        a = client(tmp_path, srv)

        def fail(*args, **kwargs):
            raise OSError("simulated trace failure")

        monkeypatch.setattr(a.trace, "response", fail)
        assert a.submit("test")[0] == "stopped_refusal"
        assert agent.Agent(a.h).run() == 1 and len(srv.requests) == 1
        receipt, = receipts(a.h)
        assert receipt["trace_incomplete"] is True
        assert "Call trace incomplete" in stops.report(a.h)
        assert "trace" not in stops.report(a.h, support=True)
        assert receipt["provider_stop"]["request_id"] == (None if signal == "content_filter" else "req_safe")
        assert meta(a.h)["model_calls"] == int(signal == "content_filter")
        assert bool(meta(a.h).get("conversation_stop")) == (signal == agent.CONVERSATION_STOP)
    finally:
        srv.close()


def test_trace_failure_on_an_ordinary_response_is_not_hidden(tmp_path, monkeypatch):
    srv = FakeResponses([[say("ok")]])
    try:
        a = client(tmp_path, srv)

        def fail(*args, **kwargs):
            raise OSError("trace offline")

        monkeypatch.setattr(a.trace, "response", fail)
        with pytest.raises(OSError, match="trace offline"):
            a.submit("ordinary request")
        assert len(srv.requests) == 1 and not receipts(a.h)
    finally:
        srv.close()


@pytest.mark.parametrize("broken", ["model_call", "refusal"])
def test_accepted_stop_survives_failed_auxiliary_journal_write(tmp_path, monkeypatch, broken):
    refusal = {**say(""), "content": [{"type": "refusal", "refusal": "declined"}]}
    srv = FakeResponses([[refusal], [say("a different answer")]])
    try:
        a = client(tmp_path, srv)
        write = a.journal

        def journal(kind, **fields):
            if kind == broken:
                raise OSError("synthetic journal failure")
            write(kind, **fields)

        monkeypatch.setattr(a, "journal", journal)
        assert a.submit("question")[0] == "stopped_refusal"
        receipt, = receipts(a.h)
        assert receipt["provider_stop"]["signal"] == "refusal" and receipt["journal_incomplete"] is True
        assert "Journal incomplete" in stops.report(a.h)
        again = agent.Agent(a.h)
        assert again.run() == 1 and len(srv.requests) == 1
        assert again.meta["model_calls"] == 1 and again.meta["input_tokens"] == 1000
        assert again.submit("different question")[0] == "replied" and len(srv.requests) == 2
        assert again.meta["model_calls"] == 2 and again.meta["input_tokens"] == 2001
        assert len(receipts(a.h)) == 1
    finally:
        srv.close()
