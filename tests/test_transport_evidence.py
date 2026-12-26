"""Only bounded provider identifiers, attributed to the exchange that supplied them."""
from __future__ import annotations

import io
import json
from http.server import BaseHTTPRequestHandler
from types import SimpleNamespace

import pytest

from fake_providers import _Server
from fake_ws import FakeResponsesWS
from freehand.runtime import providers


def test_request_id_accepts_only_one_recognized_header():
    for value in ("req_test123", "req-test-123", "req_" + "a" * 124, "1234abcd" * 4,
                  "12345678-90ab-cdef-ABCD-0123456789ab"):
        assert providers.request_id({"X-reQueSt-iD": value, "Request-ID": "req_other"}) == value
    for value in (None, 5, ["req_one"], "", "req_", "req_" + "a" * 125, "req_é", "req_a,b", "req_a\n",
                  "req_x/other", "req_x?query", "resp_abc", "HEADER_SENTINEL", "Bearer SENTINEL", "sk-SENTINEL"):
        assert providers.request_id({"x-request-id": value}) is None
    assert providers.request_id({"x-request-id": "req_a", "X-Request-Id": "req_a"}) is None
    assert providers.request_id({"X-Request-ID": "req_a", "X-Request-ID ": "req_b"}) is None
    assert providers.request_id({"Request-ID": "req_other"}) is None
    assert providers.request_id(None) is None
    assert providers.HTTPStatusError(400, "").request_id is None


def test_response_id_requires_unambiguous_response_not_event():
    assert providers.response_id({"type": "error", "id": "resp_event", "response_id": "resp_1"}) == "resp_1"
    assert providers.response_id({"response": {"id": "resp_2"}, "response_id": "resp_2"}) == "resp_2"
    assert providers.response_id({"status": "incomplete", "id": "resp_final"}) == "resp_final"
    assert providers.response_id({"object": "response", "id": "resp_3"}) == "resp_3"
    for data in (None, {}, {"type": "response.failed", "id": "resp_event"}, {"event_id": "resp_event"},
                 {"event_id": "event_1", "status": "failed", "id": "resp_event"},
                 {"response_id": "req_wrong"}, {"response_id": "resp_" + "a" * 124}, {"response_id": "resp_a\n"},
                 {"response": {"id": "resp_a"}, "response_id": "resp_b"},
                 {"response": {"id": ["resp_a"]}, "response_id": "resp_a"},
                 {"status": "failed", "id": "resp_a", "response_id": "resp_b"}):
        assert providers.response_id(data) is None
    assert providers.StreamFailure(None, "{}").response_id is None


def send(agent, url, websocket):
    agent.cfg.update(api_base=url, mid_turn_steering=websocket)
    agent.steerable = True
    agent.sending = agent._on_stream = agent._check_cancel = lambda *args: None
    provider = providers.Responses()
    provider.body = lambda *args: {}
    return provider.send(agent, None, "none")


@pytest.mark.parametrize("websocket", [False, True], ids=["post", "upgrade"])
@pytest.mark.parametrize("header, expected", [
    ("", None), ("X-Request-ID: req_wire\r\n", "req_wire"),
    ("X-Request-ID: req_one\r\nx-request-id: req_two\r\n", None),
    ("X-Request-ID: req_one\r\nX-Request-ID: req_one\r\n", None),
    ("X-Request-ID: req_one\r\nX-Request-ID : req_two\r\n", None),
    ("X-Request-ID: req_one, req_two\r\n", None), ("X-Request-ID: req_one\r\n folded\r\n", None),
    ("X-Request-ID: req_" + "a" * 125 + "\r\n", None),
])
def test_http_status_error_from_wire(monkeypatch, websocket, header, expected):
    def reject(handler, *args):
        handler.wfile.write(("HTTP/1.1 503 Busy\r\nRetry-After: 17\r\nX-Other: HEADER_SENTINEL\r\n" + header
                             + "Content-Length: 4\r\n\r\nbusy").encode())

    srv = _Server(reject)
    monkeypatch.setattr(srv.httpd.RequestHandlerClass, "do_GET", reject, raising=False)
    agent = SimpleNamespace(cfg={}, user_agent="Freehand", _http_evidence=None)
    try:
        with pytest.raises(providers.HTTPStatusError) as error:
            send(agent, srv.url, websocket)
    finally:
        srv.close()
    assert len(srv.requests) == (0 if websocket else 1)
    assert vars(error.value) == {"status": 503, "body": "busy", "retry_after": 17, "request_id": expected}
    assert str(error.value) == "HTTP 503" and agent._http_evidence is None


@pytest.mark.parametrize("ctype, stream, sse", [("application/json", True, False), ("text/event-stream", False, True),
                                                 (None, True, True)])
def test_http_evidence_available_before_stream_failure(ctype, stream, sse):
    nested = {"code": "validation_error"}
    payload = json.dumps({"type": "response.failed", "response": {"id": "resp_wire", "error": nested}})

    def respond(handler, n, request):
        handler.send_response(201)
        if ctype:
            handler.send_header("Content-Type", ctype)
        handler.send_header("X-Request-ID", "req_wire")
        handler.send_header("Retry-After", "7")
        handler.end_headers()
        handler.wfile.write((f"data: {payload}\n\n" if sse else payload).encode())

    agent = SimpleNamespace(cfg={}, user_agent="Freehand")

    def read(lines):
        assert agent._http_evidence == (201, "req_wire", True)
        return providers.read_stream(lines)

    srv = _Server(respond)
    try:
        with pytest.raises(providers.StreamFailure) as error:
            out = providers._post(agent, srv.url, {}, {"stream": stream}, read)
            providers.check_json_reply(out, lambda data: True)
    finally:
        srv.close()
    assert agent._http_evidence == (201, "req_wire", sse)
    assert error.value.response_id == "resp_wire" and error.value.code == nested["code"]
    assert error.value.body == json.dumps({"type": "response.failed", "error": nested})
    assert error.value.retry_after == (7 if sse else None)


def test_json_parse_failure_still_has_evidence_without_inventing_status(monkeypatch):
    response = io.BytesIO(b"{")
    response.headers = {"Content-Type": "application/json"}
    opener = SimpleNamespace(open=lambda *args, **kwargs: response)
    monkeypatch.setattr(providers, "_abortable_opener", lambda tracker: opener)
    agent = SimpleNamespace(cfg={}, user_agent="Freehand")
    with pytest.raises(json.JSONDecodeError):
        providers._post(agent, "https://example.invalid/", {}, {}, None)
    assert agent._http_evidence == (None, None, False)


def test_successful_upgrade_does_not_identify_stream_error(monkeypatch):
    def with_id(handler):
        handler.send_header("X-Request-ID", "req_handshake")
        BaseHTTPRequestHandler.end_headers(handler)

    srv = FakeResponsesWS([{"error": "invalid_prompt"}])
    monkeypatch.setattr(srv.httpd.RequestHandlerClass, "end_headers", with_id)
    agent = SimpleNamespace(cfg={}, _http_evidence=None)
    try:
        with pytest.raises(providers.StreamFailure) as error:
            send(agent, srv.url, True)
    finally:
        srv.close()
    assert srv.handshakes == len(srv.creates) == 1 and not srv.http
    assert agent._http_evidence is None and error.value.response_id is None
    assert "req_handshake" not in repr(vars(error.value))
