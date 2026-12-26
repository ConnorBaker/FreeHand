"""Terminal provider signals must win over recovery, even when partial output looks actionable."""
from __future__ import annotations

import json

import pytest

from fake_providers import _Server
from fakes import call, load_runtime, make_session, meta, say, send_json, send_sse, transcript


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
