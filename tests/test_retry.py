"""Recovery budgets and cancellation, using scripted sends rather than a model API."""
from __future__ import annotations

import json
import socket
import ssl
import urllib.error
from email.utils import formatdate

import pytest

from fakes import load_runtime, make_session


@pytest.fixture()
def runner(tmp_path, monkeypatch):
    mod = load_runtime(make_session(tmp_path, "https://example.invalid/v1", auth="none"))
    agent = mod.Agent(tmp_path / "session")
    agent.start()
    agent.log_to_stderr = False
    waits, events, sends = [], [], []
    monkeypatch.setattr(mod.random, "uniform", lambda a, b: 1.0)
    agent._sleep = waits.append
    agent.observer = lambda kind, data: events.append((kind, data))

    def script(outcomes):
        sequence = iter(outcomes)

        def send(agent, token, kind):
            sends.append(list(agent.items))
            out = next(sequence)
            if callable(out):
                out = out(agent)
            if isinstance(out, Exception):
                raise out
            return out
        monkeypatch.setattr(agent.provider, "send", send)

    return mod, agent, waits, events, sends, script


def test_http_retries_end_without_spending_the_stream_budget(runner):
    mod, agent, waits, events, sends, script = runner
    script([mod._providers.HTTPStatusError(503, '{"error":{"message":"busy"}}')] * 5)
    with pytest.raises(mod.ModelError):
        agent.call_model()
    assert len(sends) == 5
    assert waits == pytest.approx([.2, .4, .8, 1.6])
    assert [(e["layer"], e["attempt"], e["max_retries"]) for k, e in events if k == "retry"] == [
        ("request", n, 4) for n in range(1, 5)]


@pytest.mark.parametrize("edited", [False, True])
def test_interrupted_stream_has_five_reconnections_and_preserves_input(runner, edited):
    mod, agent, waits, events, sends, script = runner
    agent.edited_pending = edited
    script([mod.StreamInterrupted("cut")] * 6)
    with pytest.raises(mod.ModelError):
        agent.call_model()
    assert len(sends) == 6 and all(items == sends[0] for items in sends)
    assert waits == pytest.approx([.2, .4, .8, 1.6, 3.2])
    assert all(e["layer"] == "stream" and e["max_retries"] == 5 for k, e in events if k == "retry")


def test_unrelated_stream_validation_keeps_its_retry_budget(runner):
    mod, agent, waits, events, sends, script = runner
    agent.edited_pending = True
    error = {"code": "validation_error", "message": "Unsupported service tier"}
    script([mod.StreamFailure(error["code"], json.dumps({"error": error})), {"output": []}])
    assert agent.call_model()["output"] == []
    assert len(sends) == 2 and sends[0] == sends[1] and waits == [.2]
    assert agent.edited_pending is True


@pytest.mark.parametrize("code,status", [("insufficient_quota", 429), ("quota_exceeded", 503),
                                        ("invalid_request_error", 400), ("invalid_api_key", 401)])
def test_terminal_errors_do_not_retry_even_with_server_advice(runner, code, status):
    mod, agent, waits, events, sends, script = runner
    script([mod._providers.HTTPStatusError(status, json.dumps({"error": {"code": code}}), 10)])
    with pytest.raises(mod.ModelError):
        agent.call_model()
    assert len(sends) == 1 and waits == []


def test_empty_credit_balance_in_the_stream_is_not_retried(runner):
    mod, agent, waits, events, sends, script = runner
    error = {"message": "You have no credits remaining.", "type": "insufficient_quota", "code": "credit_balance_exhausted"}
    script([mod.StreamFailure(error["code"], json.dumps({"error": error}))])
    with pytest.raises(mod.ModelError) as failed:
        agent.call_model()
    assert len(sends) == 1 and waits == []
    text = agent.failure_text(failed.value)
    assert "billing limit" in text and "could not be read" not in text

@pytest.mark.parametrize("code", ["invalid_prompt", "insufficient_quota"])
def test_terminal_stream_error_codes_are_not_retried(runner, code):
    mod, agent, waits, events, sends, script = runner
    error = {"type": "invalid_request_error", "code": code, "message": "Invalid prompt"}
    script([mod.StreamFailure(code, json.dumps({"type": "error", "error": error}))])
    with pytest.raises(mod.ModelError):
        agent.call_model()
    assert len(sends) == 1 and waits == []


@pytest.mark.parametrize("error", [ConnectionError("offline"), urllib.error.URLError(socket.gaierror("DNS"))])
def test_remote_network_waits_past_stream_limit_and_eventually_recovers(runner, error):
    mod, agent, waits, events, sends, script = runner
    agent.cfg.update(request_max_retries=0, stream_max_retries=1)
    script([error] * 6 + [{"output": []}])
    assert agent.call_model()["output"] == []
    assert waits == [5, 10, 20, 40, 60, 60]
    assert all(e["waiting_for_network"] and e["max_retries"] is None for k, e in events if k == "retry")


def test_unbounded_recovery_can_be_disabled_and_timeouts_are_bounded(runner):
    mod, agent, waits, events, sends, script = runner
    agent.cfg.update(request_max_retries=0, stream_max_retries=1, unbounded_connection_retries=False)
    script([ConnectionError("offline")] * 2)
    with pytest.raises(mod.ModelError):
        agent.call_model()
    agent.cfg["unbounded_connection_retries"] = True
    script([TimeoutError("silent server")] * 2)
    with pytest.raises(mod.ModelError):
        agent.call_model()
    assert waits == [.2, .2]


def test_cancel_interrupts_the_network_wait(runner):
    mod, agent, waits, events, sends, script = runner
    agent.cfg["request_max_retries"] = 0
    script([ConnectionError("offline")])
    agent._sleep = lambda seconds: (agent.cancel(), mod.Agent._sleep(agent, seconds))
    with pytest.raises(mod.Cancelled):
        agent.call_model()
    assert len(sends) == 1


def test_certificate_errors_are_terminal(runner):
    mod, agent, waits, events, sends, script = runner
    script([urllib.error.URLError(ssl.SSLCertVerificationError("untrusted certificate"))])
    with pytest.raises(mod.ModelError):
        agent.call_model()
    assert len(sends) == 1 and waits == []


def test_cancellation_takes_precedence_over_a_concurrent_stream_failure(runner):
    mod, agent, waits, events, sends, script = runner

    def cancelled(agent):
        agent.cancel()
        return mod.StreamFailure("insufficient_quota", '{"error":{"code":"insufficient_quota"}}')

    script([cancelled])
    with pytest.raises(mod.Cancelled):
        agent.call_model()
    assert len(sends) == 1 and waits == []


def test_local_io_errors_are_not_retried_as_network_failures(runner):
    mod, agent, waits, events, sends, script = runner
    script([PermissionError("cannot write the call trace")])
    with pytest.raises(PermissionError):
        agent.call_model()
    assert len(sends) == 1 and waits == []


def test_server_advice_is_not_clamped_and_has_a_bounded_retry_count(runner):
    mod, agent, waits, events, sends, script = runner
    agent.cfg.update(request_max_retries=0, stream_max_retries=2)
    script([mod._providers.HTTPStatusError(429, '{"error":{"message":"busy"}}', 600)] * 3)
    with pytest.raises(mod.ModelError):
        agent.call_model()
    assert waits == [600, 600] and len(sends) == 3


def test_explicit_wait_cap_overrides_network_recovery(runner):
    mod, agent, waits, events, sends, script = runner
    agent.cfg.update(request_max_retries=0, retry_budget_s=6)
    script([ConnectionError("offline")] * 2)
    with pytest.raises(mod.ModelError) as failed:
        agent.call_model()
    assert waits == [5] and failed.value.retried_s == 5


@pytest.mark.parametrize("limit", [0, 1, 2])
def test_websocket_fallback_spends_the_last_stream_retry_without_resetting_the_budget(runner, limit):
    mod, agent, waits, events, sends, script = runner
    agent.cfg["stream_max_retries"] = limit

    def broken(agent):
        agent._last_transport = "http" if getattr(agent, "_ws_off", False) else "websocket"
        return mod.StreamInterrupted("dropped")
    script([broken] * 4)
    with pytest.raises(mod.ModelError):
        agent.call_model()
    assert agent._ws_off == bool(limit) and len(sends) == limit + 1
    assert len([e for k, e in events if k == "transport_fallback"]) == int(bool(limit))
    assert waits == [.2, .4][:limit]


@pytest.mark.parametrize("error", [ConnectionResetError("stream reset"), ssl.SSLEOFError("stream reset")])
def test_failure_after_http_headers_uses_stream_retries(runner, error):
    mod, agent, waits, events, sends, script = runner
    agent.cfg["stream_max_retries"] = 1

    def broken(agent):
        agent._response_started = True
        return error
    script([broken] * 2)
    with pytest.raises(mod.ModelError):
        agent.call_model()
    assert len(sends) == 2 and waits == [.2]
    assert [e["layer"] for k, e in events if k == "retry"] == ["stream"]


def test_retry_after_accepts_dates_and_rejects_nonfinite_values(runner, monkeypatch):
    mod, *_ = runner
    provider = mod._providers
    monkeypatch.setattr(provider.time, "time", lambda: 1000)
    assert provider._retry_after({"Retry-After": formatdate(1600, usegmt=True)}) == 600
    assert provider._retry_after({"retry-after": "0"}) == 0
    assert provider._retry_after({"Retry-After": formatdate(900, usegmt=True)}) == 0
    for value in ("nan", "inf", "invalid"):
        assert provider._retry_after({"Retry-After": value}) is None
    assert provider.StreamFailure("busy", '{"error":{"retry_after_ms":0}}').retry_after == 0
    assert provider.StreamFailure("busy", '{"error":{"retry_after_ms":650000}}').retry_after == 650


def test_backoff_jitter_and_retry_configuration_limits(runner, monkeypatch):
    mod, agent, *_ = runner
    monkeypatch.setattr(mod.random, "uniform", lambda a, b: 1.1)
    assert mod.retry_delay(1) == pytest.approx(.44)
    agent.cfg["stream_max_retries"] = 900
    assert agent._retry_limit("stream_max_retries") == 100
    agent.cfg["stream_max_retries"] = 0
    assert agent._retry_limit("stream_max_retries") == 0


def test_failed_reasoning_does_not_return_after_reloading_history(runner):
    mod, agent, waits, events, sends, script = runner

    def thinking(agent, text):
        agent._on_stream("response.reasoning_summary_text.delta", {"delta": text})
        agent._on_stream("response.reasoning_summary_part.done", {})

    def cut(agent):
        thinking(agent, "failed thought")
        return mod.StreamInterrupted("cut")

    def done(agent):
        thinking(agent, "accepted thought")
        return {"output": []}

    script([cut, done])
    agent.call_model()
    records = [json.loads(line) for line in (agent.log_dir / "journal.jsonl").read_text().splitlines()]
    assert [r["text"] for r in records if r["kind"] == "reasoning"] == ["accepted thought"]


def test_retry_settings_preserve_snapshots_and_inherit_missing_websocket_policy(tmp_path):
    from fake_ws import FakeResponsesWS
    from fakes import say
    from freehand import session
    from test_server import Client

    client = Client(tmp_path / "project")
    values = {"request_max_retries": 0, "stream_max_retries": 2, "unbounded_connection_retries": False,
              "stream_idle_timeout_ms": 60000, "retry_budget_s": None}
    srv = FakeResponsesWS([{"drop": True, "close_code": 1012}, [say("Recovered.")]])
    try:
        existing = session.create(client.hub.cwd, interactive=True, overrides={
            "provider": "openai-responses", "auth": "none", "api_base": srv.url, "mid_turn_steering": True})
        before = (existing / "config.json").read_bytes()
        assert client.request("/api/workbench/advanced", {"values": values})[0] == 200
        new = session.create(client.hub.cwd, interactive=True)
        config = json.loads((new / "config.json").read_text())
        assert {k: config[k] for k in values} == values
        assert (existing / "config.json").read_bytes() == before
        # retry_budget_s caps accumulated waits, so 0 and fractional seconds are valid (schema minimum 0),
        # unlike bash_timeout_s; a hand-written config with these values already works at runtime.
        for budget in (0, 0.5):
            assert client.request("/api/workbench/advanced", {"values": {"retry_budget_s": budget}})[0] == 200
            assert session.read_settings()["retry_budget_s"] == budget
        assert client.request("/api/workbench/advanced", {"values": {"retry_budget_s": None}})[0] == 200
        for key, value in [("request_max_retries", -1), ("stream_max_retries", 101),
                           ("request_max_retries", True), ("stream_idle_timeout_ms", 0),
                           ("retry_budget_s", -1), ("retry_budget_s", True),
                           ("unbounded_connection_retries", "false")]:
            assert client.request("/api/workbench/advanced", {"values": {key: value}})[0] == 400
        assert {k: session.read_settings().get(k) for k in values} == values

        # A managed session created before the option existed inherits it, not the other retry settings.
        key = "retry_unconfirmed_websocket"
        a = session.Agent(existing)
        a.start()
        assert not a.cfg[key]
        session.save_setting(key, True)
        a.steerable = True
        a._sleep = lambda seconds: None
        assert a.submit("hello") == ("replied", "Recovered.")
        a.close_transport()
        assert a.cfg[key] is True and a.cfg["stream_max_retries"] == 5
        assert srv.handshakes == 2 and srv.creates[0]["input"] == srv.dropped[0]["input"] and not srv.http
        assert not a.meta["cost_known"]
        trace = a.trace.requests.read_text(encoding="utf-8")
        failed, = [r for r in map(json.loads, trace.splitlines()) if r.get("error_type") == "WebSocketUnconfirmed"]
        assert (failed["ws_phase"], failed["ws_error_type"], failed["ws_close_code"]) == ("receive", "Closed", 1012)
        assert "private close detail" not in trace
        assert (existing / "config.json").read_bytes() == before
        for explicit in (False, True):
            h = session.create(client.hub.cwd, interactive=True, overrides={key: explicit})
            session.save_setting(key, not explicit)
            saved = session.Agent(h)
            saved.start()
            assert saved.cfg[key] is explicit
        a.start()
        assert not a.cfg[key] and (existing / "config.json").read_bytes() == before
        # A cached client must not acquire permission to replay but miss a newly saved cost cap.
        session.save_setting(key, True)
        (existing / "config.json").write_text(json.dumps({**json.loads(before), "max_cost_usd": 1}))
        assert a.submit("after adding a cap")[0] == "stopped_max_cost"
        assert srv.handshakes == 2 and not srv.http
    finally:
        srv.close()
        client.close()


@pytest.mark.parametrize("message", [
    "input_image image_url normalization error: must be a base64 data URL",
    "The image data you provided does not represent a valid image.",
    "invalid_image_url",
])
def test_image_validation_in_a_successful_stream_is_not_blindly_retried(runner, message):
    mod, agent, waits, events, sends, script = runner
    script([mod.StreamFailure("unknown_error", json.dumps({"error": {"message": message}}))])
    with pytest.raises(mod.ModelError) as failed:
        agent.call_model()
    assert failed.value.status == 200 and len(sends) == 1 and waits == []
    assert not [data for kind, data in events if kind == "retry"]


@pytest.mark.parametrize("message", ["image service temporarily unavailable", "Could not process image"])
def test_a_transient_image_service_failure_keeps_the_normal_stream_retry_budget(runner, message):
    mod, agent, waits, events, sends, script = runner
    script([mod.StreamFailure("unknown_error", json.dumps({"error": {"message": message}})),
            {"output": []}])
    assert agent.call_model()["output"] == []
    assert len(sends) == 2 and waits == [.2]
    assert len([data for kind, data in events if kind == "retry"]) == 1


def test_numeric_429_without_retry_after_retries_with_rate_limit_backoff(runner):
    mod, agent, waits, events, sends, script = runner
    body = json.dumps({
        "error": {
            "message": "Provider returned error",
            "code": 429,
            "metadata": {
                "raw": "temporarily rate-limited upstream. Please retry shortly.",
                "provider_name": "Google",
                "is_byok": False,
                "limit_source": "upstream_provider_shared_pool",
            },
        }
    })
    expected = {
        "output": [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "ok"}]}],
    }
    script([mod._providers.HTTPStatusError(429, body, None)] * 2 + [expected])
    assert agent.call_model() == expected
    assert len(sends) == 3
    assert waits == [5, 10]
    assert agent.meta["throttle_waits"] == 2 and agent.meta["throttle_wait_s"] == 15
    retry_events = [data for kind, data in events if kind == "retry"]
    assert [(e["layer"], e["status"], e["attempt"], e["max_retries"]) for e in retry_events] == [
        ("stream", 429, 1, 5), ("stream", 429, 2, 5)]


@pytest.mark.parametrize("body", ["", "Too Many Requests", "{}"])
def test_bare_429_without_retry_after_respects_retry_budget(runner, body):
    mod, agent, waits, events, sends, script = runner
    agent.cfg["retry_budget_s"] = 16
    script([mod._providers.HTTPStatusError(429, body, None)] * 5)
    with pytest.raises(mod.ModelError) as failed:
        agent.call_model()
    assert failed.value.status == 429
    assert len(sends) == 3 and waits == [5, 10] and failed.value.retried_s == 15


def test_bare_429_backoff_caps_and_stops_at_retry_limit(runner):
    mod, agent, waits, events, sends, script = runner
    agent.cfg["stream_max_retries"] = 6
    script([mod._providers.HTTPStatusError(429, "Too Many Requests", None)] * 7)
    with pytest.raises(mod.ModelError) as failed:
        agent.call_model()
    assert failed.value.status == 429
    assert len(sends) == 7 and waits == [5, 10, 20, 40, 60, 60] and failed.value.retried_s == 195


@pytest.mark.parametrize("payload", [
    {"error": {"code": "insufficient_quota", "message": "You exceeded your current quota"}},
    {"error": {"code": "quota_exceeded", "message": "Quota exceeded"}},
    {"error": {"code": "billing_hard_limit_reached", "message": "Billing hard limit reached"}},
    {"error": {"code": "subscription_sharing_usage_limit_exceeded", "message": "Usage limit reached"}},
    {"error": {"code": 429, "type": "insufficient_quota", "message": "You exceeded your current quota"}},
    {"error": {"message": "Provider returned error", "code": 429, "metadata": {
        "raw": json.dumps({"error": {"code": "insufficient_quota", "message": "You exceeded your current quota"}}),
        "provider_name": "OpenAI", "is_byok": True}}},
    {"error": {"code": 429, "message": 'litellm.RateLimitError: {"error":{"code":"quota_exceeded","message":"cap"}}'}},
])
def test_non_retryable_429_codes_are_not_retried(runner, payload):
    mod, agent, waits, events, sends, script = runner
    script([mod._providers.HTTPStatusError(429, json.dumps(payload), None)])
    with pytest.raises(mod.ModelError) as failed:
        agent.call_model()
    assert failed.value.status == 429 and len(sends) == 1 and waits == []


@pytest.mark.parametrize("retry_after", [0, 2])
def test_429_with_retry_after_honors_header_over_default_backoff(runner, retry_after):
    mod, agent, waits, events, sends, script = runner
    body = json.dumps({"error": {"message": "Provider returned error", "code": 429}})
    script([mod._providers.HTTPStatusError(429, body, retry_after), {"output": []}])
    assert agent.call_model()["output"] == []
    assert len(sends) == 2 and waits == [retry_after]


def test_cancel_interrupts_429_rate_limit_backoff(runner):
    mod, agent, waits, events, sends, script = runner
    body = json.dumps({"error": {"message": "Provider returned error", "code": 429}})
    script([mod._providers.HTTPStatusError(429, body, None)])
    agent._sleep = lambda seconds: (agent.cancel(), mod.Agent._sleep(agent, seconds))
    with pytest.raises(mod.Cancelled):
        agent.call_model()
    assert len(sends) == 1


@pytest.mark.parametrize("status", [408, 409])
def test_408_and_409_keep_short_backoff(runner, status):
    mod, agent, waits, events, sends, script = runner
    script([mod._providers.HTTPStatusError(status, '{"error":{"message":"retry"}}', None)] * 2 + [{"output": []}])
    assert agent.call_model()["output"] == []
    assert len(sends) == 3 and waits == pytest.approx([.2, .4])


def test_openrouter_numeric_429_over_http_chat_recovers(tmp_path, monkeypatch):
    from fake_providers import _Server
    from fakes import meta, send_json

    body = {"error": {"message": "Provider returned error", "code": 429,
                      "metadata": {"raw": "temporarily rate-limited upstream. Please retry shortly.",
                                   "provider_name": "Google", "is_byok": False,
                                   "limit_source": "upstream_provider_shared_pool"}}}
    done = {"model": "stub", "usage": {"prompt_tokens": 5, "completion_tokens": 3},
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": "recovered"}}]}

    def handle(handler, k, req):
        if k < 2:
            send_json(handler, 429, body)
        else:
            send_json(handler, 200, done)

    srv = _Server(handle)
    try:
        h = make_session(tmp_path, srv.url + "/v1", provider="openai-chat", model="stub-model",
                         auth="none", stream=False)
        mod = load_runtime(h)
        monkeypatch.setattr(mod.random, "uniform", lambda a, b: 1.0)
        waits = []
        agent = mod.Agent(h)
        agent.log_to_stderr = False
        agent._sleep = waits.append
        assert agent.run() == 0
    finally:
        srv.close()
    assert len(srv.requests) == 3 and waits == [5, 10]
    m = meta(h)
    assert m["status"] == "done" and m["finish_summary"] == "recovered" and m["throttle_waits"] == 2


@pytest.mark.parametrize("response", ["stream", "no_code", "http", "wrapped"])
def test_declined_input_is_local_only_and_next_message_works_after_reopen(runner, response):
    from fakes import say, transcript

    mod, a, waits, events, sends, script = runner
    message = "Invalid prompt: your prompt was flagged as potentially violating our usage policy."
    error = {"message": message}
    if response != "no_code":
        error["code"] = "invalid_prompt"
    body = json.dumps({"error": error})
    if response == "wrapped":
        body = json.dumps({"error": {"code": 429, "metadata": {"raw": body}}})
        failure = mod._providers.HTTPStatusError(429, body, 1)
    elif response == "http":
        failure = mod._providers.HTTPStatusError(400, body, 1)
    else:
        failure = mod.StreamFailure(error.get("code"), body)
    # A flagged prompt is resent within the stream budget before the refusal stands; six failures spend it.
    script([{"output": [say("accepted")]}, *([failure] * 6)])
    assert a.submit("same words") == ("replied", "accepted")
    original = transcript(a.h)
    status, text = a.submit("same words", [mod.image_part(b"\x89PNG\r\n\x1a\nimage")])
    assert status == "stopped_refusal" and "different request here" in text and "could not be read" not in text
    assert "/model" in text
    assert transcript(a.h) == original and len(sends) == 7
    expected = [1] * 5 if response in ("http", "wrapped") else [.2, .4, .8, 1.6, 3.2]
    assert waits == pytest.approx(expected)
    assert a.meta["model_calls"] == 1
    b = mod.Agent(a.h)
    assert b.start()
    b.provider.send = lambda agent, token, kind: {"output": [say("done")]}
    assert b.submit("another question") == ("replied", "done")
    assert str(b.items).count("same words") == 1 and "input_image" not in str(b.items)
    journal = [json.loads(line) for line in (a.log_dir / "journal.jsonl").read_text().splitlines()]
    assert [e["text"] for e in journal if e["kind"] == "user"] == ["same words", "same words", "another question"]


@pytest.mark.parametrize("wrapped", [False, True])
def test_structured_cyber_policy_holds_without_transport_retry(runner, wrapped):
    from fakes import say, transcript

    mod, a, waits, events, sends, script = runner
    body = json.dumps({"error": {"code": "cyber_policy", "message": "Provider flagged this request."}})
    if wrapped:
        error = mod._providers.HTTPStatusError(429, json.dumps({"error": {"metadata": {"raw": body}}}), 1)
    else:
        error = mod.StreamFailure("cyber_policy", body)
    script([error, {"output": [say("independent reply")]}])
    assert a.submit("declined")[0] == "stopped_refusal"
    assert not waits and len(sends) == 1 and not transcript(a.h)
    assert a.submit("different question") == ("replied", "independent reply")
    assert len(sends) == 2 and "declined" not in str(sends[1])


def test_policy_decision_after_a_tool_keeps_the_accepted_exchange_and_blocks_goal(runner):
    from fakes import call, say, transcript

    mod, a, waits, events, sends, script = runner
    failure = mod.StreamFailure("invalid_prompt", '{"error":{"code":"invalid_prompt","message":"Invalid prompt"}}')
    script([{"output": [call("bash", 1, command="printf once >> count")]}, failure, {"output": [say("ok")]}])
    assert a.submit("/goal test", goal="test")[0] == "stopped_refusal"
    assert a.read_goal()["status"] == "blocked" and len(sends) == 2 and not waits
    assert a.submit("a different request") == ("replied", "ok")
    assert [i["type"] for i in sends[-1] if i.get("call_id")] == ["function_call", "function_call_output"]
    assert (a.h.parent / "work" / "count").read_text() == "once" and not a.provider.open_calls(transcript(a.h))


def test_policy_error_does_not_repair_or_retry_a_provisional_edit(runner):
    from fakes import say, transcript

    mod, a, waits, events, sends, script = runner
    script([{"output": [say("ok")]}, mod._providers.HTTPStatusError(400, '{"error":{"code":"invalid_prompt"}}')])
    a.submit("original")
    edited = [*transcript(a.h), say("manual edit")]
    (a.h / "transcript.json").write_text(json.dumps({"items": edited}))
    assert a.submit("declined")[0] == "stopped_refusal"
    saved = transcript(a.h)
    assert a.edited_pending and not a._edit_tail and saved[:-1] == edited
    assert "loaded your edited transcript.json" in str(saved[-1]) and len(sends) == 2 and not waits


def test_rate_limit_local_delay_never_exceeds_cap_after_jitter(runner, monkeypatch):
    mod, *_ = runner
    monkeypatch.setattr(mod.random, "uniform", lambda low, high: high)
    assert mod.retry_delay(5, base=5, cap=60) == 60


@pytest.mark.parametrize("code", ["credit_balance_exhausted", "organization_spend_limit_exceeded"])
@pytest.mark.parametrize("source", [429, 503, "stream", "wrapped"])
def test_billing_stops_are_not_transient_or_refusals(runner, code, source):
    mod, agent, waits, events, sends, script = runner
    body = json.dumps({"error": {"code": code, "message": "Billing limit reached"}})
    if source == "wrapped":
        body = json.dumps({"error": {"code": 429, "metadata": {"raw": body}}})
        error = mod.StreamFailure("upstream", body, 3)
    elif source == "stream":
        error = mod.StreamFailure(code, "billing limit", 3)
    else:
        error = mod._providers.HTTPStatusError(source, body, 3)
    script([error])
    status, message = agent.submit("question")
    assert status == "error" and "billing" in message.lower() and "conversation_stop" not in agent.meta
    assert len(sends) == 1 and not waits


@pytest.mark.parametrize("message,expected", [
    ("Invalid prompt: missing required field 'image'", "error"),
    ("Invalid type for 'input': expected a string.", "error"),
    ("The required message content cannot be empty.", "error"),
    ("Invalid prompt", "stopped_refusal"),
])
def test_invalid_prompt_never_retries_or_claims_an_unreported_cause(runner, message, expected):
    mod, agent, waits, events, sends, script = runner
    body = json.dumps({"error": {"code": "invalid_prompt", "message": message}})
    script([mod._providers.HTTPStatusError(400, body)])
    status, text = agent.submit("request", [mod.image_part(b"\x89PNG\r\n\x1a\nimage")])
    assert status == expected and message in text
    assert not any(word in text.lower() for word in ("classifier", "misalignment", "could not be read"))
    assert "conversation_stop" not in agent.meta and len(sends) == 1 and not waits
    assert not agent.items  # A later correction must not include the unaccepted input or attachment.


def test_flagged_prompt_is_resent_then_declined_when_the_resends_are_spent(runner):
    mod, agent, waits, events, sends, script = runner
    message = "Your prompt was flagged as potentially violating our usage policy: invalid value"
    body = json.dumps({"error": {"code": "invalid_prompt", "message": message}})
    script([mod._providers.HTTPStatusError(400, body)] * 6)
    status, text = agent.submit("request", [mod.image_part(b"\x89PNG\r\n\x1a\nimage")])
    assert status == "stopped_refusal" and message in text and "/model" in text
    assert not any(word in text.lower() for word in ("classifier", "misalignment", "could not be read"))
    assert "conversation_stop" not in agent.meta and len(sends) == 6
    assert waits == pytest.approx([.2, .4, .8, 1.6, 3.2])
    assert sum(1 for k, e in events if k == "retry") == 5
    assert not agent.items  # A later correction must not include the unaccepted input or attachment.
    assert agent.last_stop and agent.last_stop["signal"] == "policy_flag"


@pytest.mark.parametrize("response", ["stream", "http"])
def test_a_flagged_prompt_resent_within_the_budget_can_succeed(runner, response):
    from fakes import say
    mod, agent, waits, events, sends, script = runner
    message = "Invalid prompt: your prompt was flagged as potentially violating our usage policy."
    body = json.dumps({"error": {"code": "invalid_prompt", "message": message}})
    failure = (mod.StreamFailure("invalid_prompt", body) if response == "stream"
               else mod._providers.HTTPStatusError(400, body))
    script([failure, {"output": [say("recovered")]}])
    assert agent.submit("request") == ("replied", "recovered")
    assert len(sends) == 2 and sends[0] == sends[1] and waits == pytest.approx([.2])
    assert [e["reason"] for k, e in events if k == "retry"] == ["the provider rejected the prompt"]
    assert agent.last_stop is None and "conversation_stop" not in agent.meta


def test_auxiliary_model_calls_do_not_resend_a_flagged_prompt(runner):
    mod, agent, waits, events, sends, script = runner
    body = json.dumps({"error": {"message": "Invalid prompt: your prompt was flagged as potentially "
                                           "violating our usage policy."}})
    script([mod.StreamFailure(None, body), {"output": []}])
    with pytest.raises(mod.ModelError):
        agent.call_model()  # the flag is clear outside the main turn: summaries and titles never resend
    assert len(sends) == 1 and not waits


@pytest.mark.parametrize("code,message", [
    ("invalid_prompt", "Invalid prompt: your prompt was flagged as potentially violating our usage policy: "
                       "invalid image data"),
    ("cyber_policy", "Invalid prompt: your prompt was flagged as potentially violating our usage policy."),
])
def test_rejections_that_are_not_false_positives_are_not_resent(runner, code, message):
    mod, agent, waits, events, sends, script = runner
    body = json.dumps({"error": {"code": code, "message": message}})
    script([mod.StreamFailure(code, body), {"output": []}])
    assert agent.submit("request", [mod.image_part(b"\x89PNG\r\n\x1a\nimage")])[0] == "stopped_refusal"
    assert len(sends) == 1 and not waits


FLAGGED = "Invalid prompt: your prompt was flagged as potentially violating our usage policy."


def chatgpt_send(runner, monkeypatch, outcomes, efforts):
    """Stub provider.send for a ChatGPT-kind call, recording the effort each attempt is sent with."""
    mod, agent, waits, events, sends, script = runner
    monkeypatch.setattr(agent, "credentials", lambda force_refresh=False: (None, "chatgpt"))
    sequence = iter(outcomes)

    def send(agent_, token, kind):
        efforts.append(agent_.cfg.get("reasoning_effort"))
        sends.append(list(agent_.items))
        out = next(sequence)
        if isinstance(out, Exception):
            raise out
        return out

    monkeypatch.setattr(agent.provider, "send", send)


def test_chatgpt_resend_lowers_effort_and_restores_it_after_the_call(runner, monkeypatch):
    from fakes import say
    mod, agent, waits, events, sends, script = runner
    body = json.dumps({"error": {"code": "invalid_prompt", "message": FLAGGED}})
    efforts = []
    chatgpt_send(runner, monkeypatch, [mod._providers.HTTPStatusError(400, body), {"output": [say("recovered")]}],
                 efforts)
    assert agent.submit("request") == ("replied", "recovered")
    assert efforts == ["high", "low"]
    assert agent.cfg["reasoning_effort"] == "high"      # the configured effort returns after the call
    assert [e["reason"] for k, e in events if k == "retry"] == [
        "the provider rejected the prompt at low reasoning effort"]


def test_chatgpt_easing_is_restored_when_the_resends_are_spent(runner, monkeypatch):
    mod, agent, waits, events, sends, script = runner
    body = json.dumps({"error": {"code": "invalid_prompt", "message": FLAGGED}})
    efforts = []
    chatgpt_send(runner, monkeypatch, [mod._providers.HTTPStatusError(400, body)] * 6, efforts)
    status, text = agent.submit("request")
    assert status == "stopped_refusal"
    assert efforts == ["high"] + ["low"] * 5
    assert agent.cfg["reasoning_effort"] == "high"
    reasons = [e["reason"] for k, e in events if k == "retry"]
    assert reasons == ["the provider rejected the prompt at low reasoning effort"] + \
           ["the provider rejected the prompt"] * 4


@pytest.mark.parametrize("effort,extra", [("low", None), ("none", None),
                                          ("high", {"reasoning": {"effort": "high"}}),
                                          ("high", {"reasoning_effort": "high"})])
def test_easing_skips_low_effort_and_an_effort_set_through_request_extra(runner, monkeypatch, effort, extra):
    from fakes import say
    mod, agent, waits, events, sends, script = runner
    agent.cfg["reasoning_effort"] = effort
    agent.cfg["request_extra"] = extra
    body = json.dumps({"error": {"code": "invalid_prompt", "message": FLAGGED}})
    efforts = []
    chatgpt_send(runner, monkeypatch, [mod._providers.HTTPStatusError(400, body), {"output": [say("recovered")]}],
                 efforts)
    assert agent.submit("request") == ("replied", "recovered")
    assert efforts == [effort, effort]
    assert agent.cfg["reasoning_effort"] == effort
    assert [e["reason"] for k, e in events if k == "retry"] == ["the provider rejected the prompt"]


def test_corrected_input_keeps_accepted_exchange_with_the_same_text(runner):
    from fakes import say, transcript

    mod, agent, waits, events, sends, script = runner
    failure = {"error": {"code": "invalid_prompt", "message": "Invalid type for 'input': expected a string."}}
    script([{"output": [say("previous")]}, mod.StreamFailure("invalid_prompt", json.dumps(failure)),
            {"output": [say("ok")]}])
    assert agent.submit("same question")[0] == "replied"
    accepted = transcript(agent.h)
    assert agent.submit("same question")[0] == "error"
    assert transcript(agent.h) == accepted
    assert agent.submit("corrected")[0] == "replied"
    assert len(sends) == 3 and not waits and sends[-1][:-1] == accepted


def test_policy_and_filter_words_in_model_prose_do_not_stop_the_turn(runner):
    from fakes import say

    mod, agent, waits, events, sends, script = runner
    text = 'I decline. {"error":{"code":"misalignment_policy_violation"}} content_filter'
    script([{"status": "completed", "output": [say(text)]}])
    assert agent.submit("request") == ("replied", text)
    assert "conversation_stop" not in agent.meta


def test_stream_event_code_alone_stops_after_accepted_work_without_losing_it(runner):
    from fakes import call, meta, transcript

    mod, agent, waits, events, sends, script = runner
    code = "misalignment_policy_violation"
    script([{"output": [call("bash", 1, command="echo once >> count")], "usage": {"input_tokens": 80}},
            mod.StreamFailure(code, "service stopped", 5)])
    assert agent.submit("question")[0] == "stopped_refusal"
    saved = meta(agent.h)
    assert saved["conversation_stop"] == code and saved["input_tokens"] == 80 and saved["model_calls"] == 1
    assert (agent.h.parent / "work" / "count").read_text() == "once\n"
    assert transcript(agent.h) == sends[-1] and not agent.provider.open_calls(agent.items)
    assert len(sends) == 2 and not waits


def test_http_5xx_context_overflow_is_not_retried_even_with_retry_after(runner):
    mod, agent, waits, events, sends, script = runner
    agent.cfg.update(request_max_retries=0, stream_max_retries=2)
    body = json.dumps({"error": {"message": "maximum context length exceeded"}})
    script([mod._providers.HTTPStatusError(500, body, 10)] * 3)
    with pytest.raises(mod.ModelError) as failed:
        agent.call_model()
    assert failed.value.status == 500
    assert len(sends) == 1 and waits == []
    assert not [data for kind, data in events if kind == "retry"]
