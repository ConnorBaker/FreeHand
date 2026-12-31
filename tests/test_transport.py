"""Streaming, prompt caching, plan-usage errors and credentials, against fake servers."""
from __future__ import annotations

import io
import json
import uuid
from http.server import BaseHTTPRequestHandler

import pytest

import fake_ws
import fakes
from freehand.runtime import providers
from fakes import (FakeAuth, FakeResponses, call, say, load_runtime, make_session, meta, send_json, send_sse,
                   signed_in_store, stream_events)
from test_runtime import serve


def finish_response(k=0):
    return {"id": f"r{k}", "status": "completed", "model": "fake",
            "output": [say("ok")], "usage": {"input_tokens": 10, "output_tokens": 1}}


def test_requests_stream_and_share_one_prompt_cache_key(tmp_path):
    srv = FakeResponses([[call("bash", 1, command="true")], [say("ok")]])
    try:
        h = make_session(tmp_path, srv.url)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    keys = {r["prompt_cache_key"] for r in srv.requests}
    assert len(meta(h)["session_id"]) == 32
    expected_id = str(uuid.UUID(meta(h)["session_id"]))
    assert all(r["stream"] is True for r in srv.requests)
    assert keys == {expected_id} and meta(h)["auth"] == "none"
    affinity = {{k.lower(): v for k, v in hd.items()}.get("session_id") for hd in srv.headers}
    assert affinity == {expected_id}
    # The relay derives its upstream session and conversation identity from these two fields: they must be one value.
    assert keys == affinity


def test_session_uuid_formats_hex_and_keeps_custom_strings():
    assert providers._session_uuid("00000000000040008000000000000001") == "00000000-0000-4000-8000-000000000001"
    for custom in ("non-uuid-key", "00000000-000040008000000000000001", "a" * 31):
        assert providers._session_uuid(custom) == custom
    assert providers._session_uuid("AAAAAAAA-0000-4000-8000-000000000001") == "aaaaaaaa-0000-4000-8000-000000000001"
    assert len(providers._session_uuid("a" * 32)) == 36
    for invalid in ("line\nbreak", " padded ", "\x00", "non-ascii-ä"):
        assert not providers._session_uuid(invalid)


@pytest.mark.parametrize("custom", ["custom-key", "line\nbreak"])
def test_custom_affinity_values_must_be_safe_for_both_fields(tmp_path, custom):
    srv = FakeResponses([[say("ok")]])
    try:
        h = make_session(tmp_path, srv.url)
        agent = load_runtime(h).Agent(h)
        agent.start()
        agent.meta["session_id"] = custom
        assert agent.submit("go") == ("replied", "ok")
    finally:
        srv.close()
    expected = custom if custom == "custom-key" else None
    assert srv.requests[0].get("prompt_cache_key") == expected
    assert {k.lower(): v for k, v in srv.headers[0].items()}.get("session_id") == expected
    assert meta(h)["session_id"] == custom


@pytest.mark.parametrize("websocket", [False, True])
def test_replayed_done_executes_the_tool_once(tmp_path, monkeypatch, websocket):
    def replay(response):
        for event in stream_events(response):
            yield event
            if event["type"] == "response.output_item.done" and event["item"]["type"] == "function_call":
                yield event

    monkeypatch.setattr(fake_ws if websocket else fakes, "stream_events", replay)
    server = fake_ws.FakeResponsesWS if websocket else FakeResponses
    srv = server([[call("bash", 1, command="echo ran >> runs")], [say("ok")]])
    try:
        h = make_session(tmp_path, srv.url, mid_turn_steering=websocket)
        agent = load_runtime(h).Agent(h)
        agent.start()
        agent.steerable = websocket
        assert agent.submit("go") == ("replied", "ok")
    finally:
        srv.close()
    requests = srv.creates if websocket else srv.requests
    results = [it for it in requests[1]["input"] if it.get("type") == "function_call_output"]
    assert len(results) == 1
    assert (tmp_path / "work" / "runs").read_text().splitlines() == ["ran"]


@pytest.mark.parametrize("websocket", [False, True])
def test_oversized_arguments_compact_only_on_replay(tmp_path, isolated_home, websocket):
    from freehand.runtime import calltrace

    # A completed call can have megabytes of padding between its fields, even for a short command.
    item = call("bash", 1, command="echo 'two  words' >> runs", background=False)
    raw = item["arguments"].replace(",", " \n\t\r" * 262_144 + ",")
    item["arguments"] = raw
    if websocket:
        signed_in_store(isolated_home)
    srv = (fake_ws.FakeResponsesWS if websocket else FakeResponses)([[item], [say("ok")], [say("again")]])
    try:
        h = make_session(tmp_path, srv.url, mid_turn_steering=websocket, auth="chatgpt" if websocket else "api_key",
                         context_window=64_000)
        mod = load_runtime(h)
        for task, answer in (("go", "ok"), ("continue", "again")):
            agent = mod.Agent(h)
            agent.start()
            agent.steerable = websocket
            try:
                assert agent.submit(task) == ("replied", answer)
            finally:
                agent.close_transport()
    finally:
        srv.close()
    requests = srv.creates if websocket else srv.requests
    assert len(requests) == 3 and all(r["tools"] for r in requests)
    trace = calltrace.Reader(calltrace.trace_dir(h))
    assert all(trace.check(n) for n in (1, 2, 3))
    original, = [it for it in trace.output(1) if it["type"] == "function_call"]
    assert original["arguments"] == raw
    assert next(it for it in fakes.transcript(h) if it["type"] == "function_call")["arguments"] == raw
    for n, request in enumerate(requests[1:], 2):
        replay, result = [it for it in request["input"] if it.get("call_id") == item["call_id"]]
        assert len(replay["arguments"]) < 100
        assert json.loads(replay["arguments"]) == json.loads(raw)
        assert result["type"] == "function_call_output" and "[exit 0" in result["output"]
        assert trace.body(n)["input"] == request["input"]
    assert (tmp_path / "work" / "runs").read_text().splitlines() == ["two  words"]


def test_argument_compaction_preserves_json_literals_and_never_truncates(tmp_path):
    h = make_session(tmp_path, providers.Responses.api_base)
    agent = load_runtime(h).Agent(h)
    agent.start()
    limit = 1_048_576
    text = r'{"command":"a  b\t\"c\\","n":1.234567890123456789,"nested":[true,null,"雪"]}'
    exact = text.ljust(limit)
    over = text[:1] + " " * (limit + 1 - len(text)) + text[1:]
    duplicate = '{"a":0,"a":1}'
    untouched = ['{"command": "unterminated', '{"n":1 2}', '{"n":NaN}', json.dumps({"command": " " * limit})]
    untouched = [arg.ljust(limit + 1) for arg in untouched]
    originals = [exact, over, duplicate.ljust(limit + 1), *untouched]
    agent.items = [{"type": "function_call", "name": "example", "call_id": str(i), "arguments": raw}
                   for i, raw in enumerate(originals)]
    for plan in (True, False):
        sent = agent.provider.body(agent, plan)["input"]
        assert [it["arguments"] for it in sent] == [exact, text, duplicate, *untouched]
        assert [it["arguments"] for it in agent.items] == originals


def test_stream_replaces_indexed_items_but_preserves_unindexed_items():
    def done(text, **fields):
        return {"type": "response.output_item.done", "item": say(text), **fields}

    events = [done("old", output_index=1), done("unindexed"), done("first", output_index=0),
              done("updated", output_index=1), done("last"), {"type": "response.incomplete"}]
    result = providers.read_stream(io.BytesIO("".join(f"data: {json.dumps(e)}\n\n" for e in events).encode()))
    assert result["output"] == [say(t) for t in ("first", "updated", "unindexed", "last")]


def test_stream_off_and_cache_key_off_send_plain_requests(tmp_path):
    srv = FakeResponses([[say("ok")]])
    try:
        h = make_session(tmp_path, srv.url, stream=False, prompt_cache_key=False)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert srv.requests[0]["stream"] is False and "prompt_cache_key" not in srv.requests[0]
    assert "session_id" not in {k.lower() for k in srv.headers[0]}


def test_usage_limit_stops_without_retrying(tmp_path):
    hits = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            hits.append(1)
            send_json(self, 429, {"error": {"code": "subscription_sharing_usage_limit_exceeded",
                                            "message": "usage limit"}}, {"Retry-After": "0"})

    server, url = serve(Handler)
    try:
        h = make_session(tmp_path, url)
        assert load_runtime(h).Agent(h).run() == 1
    finally:
        server.shutdown()
        server.server_close()
    assert len(hits) == 1
    m = meta(h)
    assert m["status"] == "stopped_usage_limit" and "chatgpt.com/settings/usage" in m["finish_summary"]


@pytest.mark.parametrize("code, retried", [("subscription_sharing_usage_unavailable", True),
                                           ("subscription_sharing_usage_limit_exceeded", False)])
def test_failure_inside_the_stream(tmp_path, code, retried):
    hits = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            hits.append(1)
            if len(hits) == 1:
                send_sse(self, [{"type": "response.created", "response": {"id": "r0"}},
                                {"type": "response.failed", "response": {"error": {"code": code, "message": "x"}}}])
            else:
                send_sse(self, stream_events(finish_response(1)))

    server, url = serve(Handler)
    try:
        h = make_session(tmp_path, url)
        mod = load_runtime(h)
        mod.RETRY_DELAY_S = 0.01
        rc = mod.Agent(h).run()
    finally:
        server.shutdown()
        server.server_close()
    if retried:
        assert rc == 0 and len(hits) == 2 and meta(h)["status"] == "done"
    else:
        assert rc == 1 and len(hits) == 1 and meta(h)["status"] == "stopped_usage_limit"


def test_a_stream_that_ends_early_is_retried(tmp_path):
    hits = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            hits.append(1)
            events = list(stream_events(finish_response(len(hits))))
            send_sse(self, events[:-1] if len(hits) == 1 else events)       # first stream misses response.completed

    server, url = serve(Handler)
    try:
        h = make_session(tmp_path, url)
        mod = load_runtime(h)
        mod.RETRY_DELAY_S = 0.01
        assert mod.Agent(h).run() == 0
    finally:
        server.shutdown()
        server.server_close()
    assert len(hits) == 2 and meta(h)["model_calls"] == 1


def test_chatgpt_sign_in_forces_streaming_and_drops_rejected_fields(tmp_path, isolated_home, monkeypatch):
    signed_in_store(isolated_home, access="plan-token")
    monkeypatch.setenv("OPENAI_API_KEY", "should-not-be-used")
    srv = FakeResponses([[call("bash", 1, command="true")], [say("ok")]])
    try:
        # auth "chatgpt": in "auto" only OpenAI's own address gets the sign-in, and this fake is not it
        h = make_session(tmp_path, srv.url, auth="chatgpt", api_key_env="OPENAI_API_KEY", stream=False,
                         max_output_tokens=500)
        agent = load_runtime(h).Agent(h)
        assert agent.run() == 0
    finally:
        srv.close()
    req = srv.requests[0]
    assert srv.headers[0]["Authorization"] == "Bearer plan-token"
    assert req["stream"] is True and req["store"] is False and "max_output_tokens" not in req
    assert meta(h)["auth"] == "chatgpt"
    assert len(srv.requests) == 2 and all("include" not in body for body in srv.requests)
    assert not any(item.get("type") == "reasoning" for item in srv.requests[1]["input"])
    assert any(item.get("type") == "reasoning" for item in agent.items)
    # The very same saved transcript can replay reasoning on the API-key route.
    other = agent.provider.body(agent, False)
    assert other["include"] == ["reasoning.encrypted_content"]
    assert any(item.get("type") == "reasoning" for item in other["input"])


def test_api_key_is_used_when_auto_finds_no_sign_in(tmp_path, monkeypatch):
    monkeypatch.setenv("FREEHAND_TEST_KEY", "key-1")
    srv = FakeResponses([[say("ok")]])
    try:
        h = make_session(tmp_path, srv.url, auth="auto", api_key_env="FREEHAND_TEST_KEY", max_output_tokens=500)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert srv.headers[0]["Authorization"] == "Bearer key-1" and srv.requests[0]["max_output_tokens"] == 500
    assert meta(h)["auth"] == "api_key"


def test_401_refreshes_the_sign_in_once_and_retries(tmp_path, isolated_home, monkeypatch):
    fake_auth = FakeAuth()
    monkeypatch.setenv("FREEHAND_AUTH_BASE", fake_auth.url)
    signed_in_store(isolated_home, access="stale-token")
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            seen.append(self.headers["Authorization"])
            if self.headers["Authorization"] == "Bearer stale-token":
                send_json(self, 401, {"detail": "token revoked"})
            else:
                send_sse(self, stream_events(finish_response()))

    server, url = serve(Handler)
    try:
        h = make_session(tmp_path, url, auth="chatgpt")
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        server.shutdown()
        server.server_close()
        fake_auth.close()
    assert seen == ["Bearer stale-token", "Bearer access-1"]
    assert fake_auth.forms[0]["grant_type"] == "refresh_token"


def test_signed_out_run_stops_with_a_login_hint(tmp_path, isolated_home):
    srv = FakeResponses([[say("ok")]])
    try:
        h = make_session(tmp_path, srv.url, auth="chatgpt")
        assert load_runtime(h).Agent(h).run() == 1
    finally:
        srv.close()
    assert not srv.requests
    m = meta(h)
    assert m["status"] == "error" and "run `freehand login`" in m["finish_summary"]


def test_a_stream_without_content_type_is_read_as_a_stream(tmp_path):
    """Seen live on the ChatGPT sign-in route (2026-10-11): 200, no Content-Type header, an SSE body."""
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            send_sse(self, stream_events(finish_response()), content_type=None)

    server, url = serve(Handler)
    try:
        h = make_session(tmp_path, url)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        server.shutdown()
        server.server_close()
    assert meta(h)["status"] == "done" and meta(h)["model_calls"] == 1


def test_an_unreadable_response_is_retried_once_then_reported(tmp_path):
    hits = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            hits.append(1)
            data = b"<html>not json</html>"
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server, url = serve(Handler)
    try:
        h = make_session(tmp_path, url, stream=False)
        mod = load_runtime(h)
        mod.RETRY_DELAY_S = 0.01
        assert mod.Agent(h).run() == 1
    finally:
        server.shutdown()
        server.server_close()
    assert len(hits) == 2
    assert meta(h)["status"] == "error" and "could not be parsed" in meta(h)["finish_summary"]


def test_an_https_request_reaches_the_network_on_every_python(tmp_path):
    # Every request to a real service is HTTPS. A closed local port must give a connection error, not a failure of
    # the handler itself (Python 3.12 removed what it once passed on: every HTTPS call failed there).
    import socket
    import urllib.error
    from freehand.runtime import providers
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    opener = providers._abortable_opener(providers._SocketTracker(None))
    with pytest.raises(urllib.error.URLError) as failed:
        opener.open(f"https://127.0.0.1:{port}/v1/responses", timeout=5)
    assert isinstance(failed.value.reason, ConnectionRefusedError)

    # Once the server reads a POST, a disconnect before headers is not a connection failure. The
    # last fallback attempt must not turn into more POSTs, even with unbounded connection retries.
    from fake_ws import FakeResponsesWS
    srv = FakeResponsesWS([{"drop": True}, [say("unexpected duplicate")]])
    handler = srv.httpd.RequestHandlerClass
    original = handler.do_POST

    def lost_reply(self):
        if srv.http:
            return original(self)
        srv.http.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        self.connection.shutdown(socket.SHUT_RDWR)
        self.close_connection = True

    handler.do_POST = lost_reply
    try:
        h = make_session(tmp_path, srv.url, mid_turn_steering=True, stream_max_retries=1,
                         retry_unconfirmed_websocket=True)
        agent = load_runtime(h).Agent(h)
        agent.start()
        agent.steerable = True
        agent._sleep = lambda seconds: None
        assert agent.submit("once")[0] == "error"
        assert len(srv.dropped) == len(srv.http) == 1 and not agent.meta["cost_known"]
    finally:
        srv.close()
