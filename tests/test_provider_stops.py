"""Terminal provider signals must win over recovery, even when partial output looks actionable."""
from __future__ import annotations

import json

import pytest

from fake_providers import _Server, _sse
from fakes import FakeResponses, call, load_runtime, make_session, meta, say, send_json, send_sse, transcript


STOP = "misalignment_policy_violation"


def agent_for(tmp_path, url, **config):
    h = make_session(tmp_path, url, auth="none", **config)
    mod = load_runtime(h)
    agent = mod.Agent(h)
    agent.start()
    agent._sleep = lambda _: pytest.fail("unexpected retry")
    agent.repair_rejected_input = lambda _: pytest.fail("unexpected repair")
    return mod, agent


@pytest.mark.parametrize("kind", [403, 401, 503, "chat", "chat-stream", "response.failed", "error", "json"])
def test_conversation_stop_is_persistent_and_not_a_retry_hint(tmp_path, kind):
    error = {"code": STOP, "message": "Invalid image; stream_options. Please try again."}

    def respond(handler, n, request):
        if kind == "chat":
            send_json(handler, 400, {"error": error})
        elif kind == "response.failed":
            send_sse(handler, [{"type": kind, "response": {"error": error}}])
        elif kind == "chat-stream":
            send_sse(handler, [{"type": "error", "code": STOP}])
        elif kind == "error":
            send_sse(handler, [{"type": kind, "code": STOP, "error": {"code": "server_error"}}])
        elif kind == "json":
            send_json(handler, 200, {"error": {"code": 429, "message": "gateway: " + json.dumps({"error": error})}})
        elif kind == 503:
            raw = {"response": {"error": {"type": STOP}}}
            send_json(handler, kind, {"error": {"code": 503, "metadata": {"raw": json.dumps(raw)}}},
                      {"Retry-After": "1"})
        else:
            send_json(handler, kind, {"error": error})

    srv = _Server(respond)
    try:
        provider = "openai-chat" if kind in ("chat", "chat-stream") else "openai-responses"
        _, agent = agent_for(tmp_path, srv.url, provider=provider)
        auth = []

        def credentials(refresh):
            auth.append(refresh)
            return None, "chatgpt"

        agent.credentials = credentials
        status, note = agent.submit("unaccepted")
    finally:
        srv.close()
    assert len(srv.requests) == 1 and auth == [False]
    assert status == "stopped_refusal" and STOP in note and "review" in note.lower()
    assert "different request" not in note and "try again" not in note.lower()
    saved = meta(agent.h)
    assert saved["conversation_stop"] == STOP and saved["status"] == status
    assert saved["model_calls"] == 0 and not transcript(agent.h)


@pytest.mark.parametrize("event", ["upgrade", "error", "response.failed", "response.steer.failed", "filter"])
def test_websocket_stops_do_not_fall_back_or_follow_a_steer(tmp_path, monkeypatch, event):
    mod, agent = agent_for(tmp_path, "http://127.0.0.1:1", mid_turn_steering=True)
    agent.steerable = True
    ws = mod._providers._wsclient()
    attempts, sent = [], []
    events = [{"type": "response.created", "response": {"id": "r"}}]
    if event == "filter":
        events += [{"type": "response.steer.accepted"}, {"type": "response.incomplete", "response": {
            "status": "incomplete", "incomplete_details": {"reason": "content_filter"},
            "usage": {"input_tokens": 53}, "output": [say("discard")]}}]
    else:
        error = {"error": {"code": STOP}}
        events.append({"type": event, **({"response": error} if event == "response.failed" else error)})

    class Socket:
        closed = False

        def __init__(self, *args, **kwargs):
            attempts.append(self)
            if event == "upgrade":
                raise ws.HandshakeError(404, json.dumps(error), {})

        def close(self):
            self.closed = True

        def send_json(self, data):
            sent.append(data["type"])

        def recv_json(self):
            return events.pop(0)

    def steer(kind, data):
        if kind == "response.created":
            agent.queue_message("new message")

    monkeypatch.setattr(ws, "WebSocket", Socket)
    monkeypatch.setattr(mod._providers, "_post", lambda *args: pytest.fail("unexpected HTTP fallback"))
    agent.stream_listener = steer
    assert agent.submit("original")[0] == "stopped_refusal"
    assert len(attempts) == 1 and not agent._ws_off
    if event != "upgrade":
        assert attempts[0].closed and sent == ["response.create", "response.steer"]
    if event == "filter":
        assert agent.meta["input_tokens"] == 53 and "conversation_stop" not in meta(agent.h)
    else:
        assert meta(agent.h)["conversation_stop"] == STOP


@pytest.mark.parametrize("signal", ["content_filter", "refusal"])
def test_filtered_response_counts_but_never_dispatches(tmp_path, signal):
    def respond(handler, n, request):
        final = {"usage": {"input_tokens": 10, "output_tokens": 4}}
        if signal == "content_filter":
            final.update(status="incomplete", incomplete_details={"reason": signal})
        else:
            final.update(status="completed", output=[{"type": "message", "content": [{"type": "refusal"}]}])
        send_sse(handler, [{"type": "response.output_item.done", "item": call("bash", 1, command="touch bad")},
                           {"type": "response.output_item.done", "item": say("discard")},
                           {"type": "response." + final["status"], "response": final}])

    srv = _Server(respond)
    try:
        _, agent = agent_for(tmp_path, srv.url, max_turns=2)
        status, note = agent.submit("accepted")
    finally:
        srv.close()
    assert status == "stopped_refusal" and len(srv.requests) == 1
    assert ("content_filter" in note) == (signal == "content_filter")
    saved = meta(agent.h)
    assert saved["model_calls"] == 1 and saved["input_tokens"] == 10 and saved["output_tokens"] == 4
    assert not saved["tool_calls"] and not (tmp_path / "work" / "bad").exists()
    assert "conversation_stop" not in saved
    journal = [json.loads(line) for line in (agent.log_dir / "journal.jsonl").read_text().splitlines()]
    assert [e["status"] for e in journal if e["kind"] == "turn_end"] == [status]
    assert transcript(agent.h) == [agent.provider.user([{"type": "input_text", "text": "accepted"}])]


@pytest.mark.parametrize("stream,usage", [(False, []), (False, {"prompt_tokens": 11}),
                                           (True, {"prompt_tokens_details": {"cached_tokens": False}})])
def test_filtered_chat_stops_even_without_a_message_or_valid_bill(tmp_path, stream, usage):
    def respond(handler, n, request):
        data = {"usage": usage, "choices": [{"finish_reason": "content_filter"}]}
        if stream:
            _sse(handler, [(None, data), (None, "[DONE]")])
        else:
            send_json(handler, 200, data)

    srv = _Server(respond)
    try:
        _, agent = agent_for(tmp_path, srv.url, provider="openai-chat")
        assert agent.submit("test")[0] == "stopped_refusal"
    finally:
        srv.close()
    saved = meta(agent.h)
    assert len(srv.requests) == 1 and saved["provider_stop"]
    assert saved["input_tokens"] == (11 if usage == {"prompt_tokens": 11} else 0)
    assert saved["cost_known"] is bool(saved["input_tokens"])


@pytest.mark.parametrize("finish,tail", [
    ("stop", {}), ("content_filter", []), ("stop", {"completion_tokens": 30}),
    ("stop", {"prompt_tokens_details": {}, "completion_tokens_details": {"reasoning_tokens": None}}),
])
def test_late_chat_chunk_cannot_erase_a_charge(tmp_path, finish, tail):
    def respond(handler, n, request):
        first = {"choices": [{"delta": {"content": "answer"}}],
                 "usage": {"prompt_tokens": 1000, "completion_tokens": 30,
                           "prompt_tokens_details": {"cache_write_tokens": 1000},
                           "completion_tokens_details": {"reasoning_tokens": 11}}}
        last = {"choices": [{"finish_reason": finish}], "usage": tail}
        _sse(handler, [(None, first), (None, last), (None, "[DONE]")])

    srv = _Server(respond)
    try:
        _, agent = agent_for(tmp_path, srv.url, provider="openai-chat", max_cost_usd=0.005,
                             pricing_per_token={"input": 1e-6, "cache_write": 1e-5, "output": 2e-5})
        assert agent.submit("test")[0] == ("stopped_refusal" if finish == "content_filter" else "replied")
        saved = meta(agent.h)
        assert (saved["input_tokens"], saved["output_tokens"]) == (1000, 30)
        assert saved["cost_known"] and saved["cost_usd"] == 0.0106
        assert saved["cache_write_tokens"] == 1000 and saved["reasoning_tokens"] == 11
        if finish == "stop":
            assert agent.submit("follow-up")[0] == "stopped_max_cost"
    finally:
        srv.close()
    assert len(srv.requests) == 1


@pytest.mark.parametrize("price", [{"input": None}, {"output": "bad"}, {"cached_input": -1},
                                    {"long_above": "bad", "long": {"input": 1}}, "bad"])
def test_bad_pricing_cannot_make_an_accepted_refusal_retryable(tmp_path, price):
    refusal = {**say(""), "content": [{"type": "refusal", "refusal": "declined"}]}
    srv = FakeResponses([[call("bash", 1, command="echo discarded"), refusal]])
    try:
        mod, agent = agent_for(tmp_path, srv.url, pricing_per_token=price)
        assert agent.submit("original")[0] == "stopped_refusal"
        saved = meta(agent.h)
        assert saved["status"] == "stopped_refusal" and saved["provider_stop"]["signal"] == "refusal"
        assert not saved["cost_known"] and not agent.run_cost_known and not saved["tool_calls"]
        assert (saved["model_calls"], saved["input_tokens"], saved["output_tokens"]) == (1, 1000, 50)
        assert not agent.can_resume(saved["turn"]) and mod.Agent(agent.h).run() == 1
        assert len(srv.requests) == 1 and "discarded" not in str(transcript(agent.h))
    finally:
        srv.close()


def test_unexpected_accounting_failure_keeps_the_refusal_guard(tmp_path, monkeypatch):
    refusal = {**say(""), "content": [{"type": "refusal", "refusal": "declined"}]}
    srv = FakeResponses([[refusal]])
    try:
        mod, agent = agent_for(tmp_path, srv.url)

        def fail(*args, **kwargs):
            raise RuntimeError("accounting interrupted")

        monkeypatch.setattr(agent, "account", fail)
        with pytest.raises(RuntimeError, match="accounting interrupted"):
            agent.submit("original")
        saved = meta(agent.h)
        assert saved["status"] == "stopped_refusal" and not saved["cost_known"]
        assert not agent.can_resume(saved["turn"]) and mod.Agent(agent.h).run() == 1
        assert len(srv.requests) == 1
    finally:
        srv.close()


def test_malformed_native_counters_do_not_preempt_stop_detection(tmp_path):
    mod, agent = agent_for(tmp_path, "http://127.0.0.1:1")
    providers = mod._providers
    chat = providers.Chat().from_json({"choices": [{"message": {}, "finish_reason": "content_filter"}],
                                       "usage": {"prompt_tokens_details": "bad", "completion_tokens": 5}})
    claude = {"stop_reason": "refusal", "usage": {"input_tokens": "bad", "output_tokens": 7}}
    claude["usage"] = providers.Anthropic.usage(claude)
    for resp in (chat, claude):
        assert agent._account_response(resp) and not agent.meta["cost_known"]
    assert agent.meta["output_tokens"] == 12 and agent.meta["model_calls"] == 2
