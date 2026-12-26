"""The Responses WebSocket kept open across the model calls of a session, against a scripted fake service."""
from __future__ import annotations

import base64
import hashlib
import json
import socket
import threading
import time

import pytest

from fake_ws import GUID, FakeResponsesWS, _frame, _read_frame
from fakes import call, load_runtime, make_session, say


def ws_agent(tmp_path, url, **config):
    h = make_session(tmp_path, url, mid_turn_steering=True, **config)
    mod = load_runtime(h)
    mod.RETRY_DELAY_S = 0.01
    agent = mod.Agent(h)
    agent.start()
    agent.steerable = True
    return mod, agent


def kept(agent):
    """The sockets each call handed back for the next one."""
    out = []
    keep = agent.provider._keep_ws
    agent.provider._keep_ws = lambda ws, *a: (out.append(ws), keep(ws, *a))
    return out


def opened(mod, monkeypatch):
    """Every WebSocket the runtime opens."""
    ws_mod, made = mod._providers._wsclient(), []

    class Recorded(ws_mod.WebSocket):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            made.append(self)
    monkeypatch.setattr(ws_mod, "WebSocket", Recorded)
    return made


def only_kept_open(agent, made):
    idle = agent.provider._idle[0] if agent.provider._idle else None
    return all(ws.closed for ws in made if ws is not idle)


def connections(agent):
    """"new" or "reused", per WebSocket each call used, from the call trace."""
    lines = agent.trace.requests.read_text(encoding="utf-8").splitlines()
    return [r["connection"] for r in map(json.loads, lines) if r.get("kind") == "websocket"]


def test_the_calls_of_a_session_share_one_connection_and_send_what_they_did(tmp_path):
    srv = FakeResponsesWS([[call("bash", 1, command="echo hi")], [say("Done.")], [say("Again.")]])
    try:
        mod, agent = ws_agent(tmp_path, srv.url)
        assert agent.submit("run it") == ("replied", "Done.")
        assert agent.submit("once more") == ("replied", "Again.")
    finally:
        srv.close()
    assert srv.handshakes == 1 and len(srv.creates) == 3 and not srv.http
    for before, after in zip(srv.creates, srv.creates[1:]):
        prefix = [item for item in before["input"] if not mod._progress.old_note(item)]
        after_items = [item for item in after["input"] if not mod._progress.old_note(item)]
        assert after_items[:len(prefix)] == prefix
        assert not any(item in after["input"] for item in before["input"] if mod._progress.old_note(item))
    assert all(c["store"] is False and "previous_response_id" not in c for c in srv.creates)
    trace = [json.loads(line) for line in agent.trace.requests.read_text(encoding="utf-8").splitlines()]
    notes = [r for r in trace if r.get("kind") == "websocket"]
    assert [r["connection"] for r in notes] == ["new", "reused", "reused"]
    assert notes[0]["handshake_s"] >= 0 and set(notes[0]) == {"n", "kind", "ts", "connection", "handshake_s"}


@pytest.mark.parametrize("limit", ["WS_MAX_IDLE_S", "WS_MAX_AGE_S"])
def test_a_connection_idle_or_open_too_long_is_replaced(tmp_path, monkeypatch, limit):
    srv = FakeResponsesWS([[say("One.")], [say("Two.")]])
    try:
        mod, agent = ws_agent(tmp_path, srv.url)
        monkeypatch.setattr(mod._providers, limit, 0)
        agent.submit("one")
        old = agent.provider._idle[0]
        assert agent.submit("two") == ("replied", "Two.")
    finally:
        srv.close()
    assert srv.handshakes == 2 and old.closed and connections(agent) == ["new", "new"]


def test_a_connection_the_server_closed_while_idle_is_replaced(tmp_path):
    srv = FakeResponsesWS([[say("One.")], [say("Two.")]])
    try:
        mod, agent = ws_agent(tmp_path, srv.url)
        agent.submit("one")
        srv.drop()
        idle = agent.provider._idle[0]
        end = time.monotonic() + 5
        while not mod._providers._ws_readable(idle) and time.monotonic() < end:
            time.sleep(0.01)
        assert agent.submit("two") == ("replied", "Two.")
    finally:
        srv.close()
    assert srv.handshakes == 2 and not srv.dropped and connections(agent) == ["new", "new"]


def test_a_new_token_opens_a_new_connection(tmp_path, monkeypatch):
    srv = FakeResponsesWS([[say("One.")], [say("Two.")], [say("Three.")]])
    monkeypatch.setenv("FH_WS_REUSE_KEY", "sk-one")
    try:
        mod, agent = ws_agent(tmp_path, srv.url, api_key_env="FH_WS_REUSE_KEY")
        agent.submit("one")
        monkeypatch.setenv("FH_WS_REUSE_KEY", "sk-two")
        agent.submit("two")
        agent.submit("three")
    finally:
        srv.close()
    assert srv.handshakes == 2 and connections(agent) == ["new", "new", "reused"]


def test_a_cancelled_call_does_not_keep_its_connection(tmp_path, monkeypatch):
    srv = FakeResponsesWS([{"output": [say("Half.")], "hold": True, "continue": [say("x")]}, [say("After.")]])
    try:
        mod, agent = ws_agent(tmp_path, srv.url)
        saved, made = kept(agent), opened(mod, monkeypatch)

        def cancel():
            srv.holding.wait(10)
            agent.cancel()
        threading.Thread(target=cancel, daemon=True).start()
        with pytest.raises(mod.Cancelled):
            agent.submit("write")
        assert saved == [] and agent.provider._idle is None and only_kept_open(agent, made)
        assert agent.submit("again") == ("replied", "After.")
    finally:
        srv.close()
    assert srv.handshakes == 2


def test_a_stalled_call_does_not_keep_its_connection(tmp_path, monkeypatch):
    srv = FakeResponsesWS([[say("Done.")]])
    handler = srv.httpd.RequestHandlerClass
    scripted = handler.do_GET

    def do_GET(self):
        if srv.handshakes:
            return scripted(self)
        srv.handshakes += 1
        accept = base64.b64encode(hashlib.sha1((self.headers["Sec-WebSocket-Key"] + GUID).encode()).digest())
        self.send_response(101)
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", accept.decode())
        self.end_headers()
        _read_frame(self.rfile)
        self.wfile.write(_frame({"type": "response.created", "response": {"id": "resp0"}}))
        try:
            for _ in range(250):                                  # pings only, until the client hangs up
                self.wfile.write(b"\x89\x00")
                self.wfile.flush()
                time.sleep(0.02)
        except OSError:
            pass

    handler.do_GET = do_GET
    try:
        mod, agent = ws_agent(tmp_path, srv.url, stream_idle_timeout_ms=300)
        mod._providers.KEEPALIVE_GRACE = 1
        saved, made = kept(agent), opened(mod, monkeypatch)
        assert agent.submit("hi") == ("replied", "Done.")
    finally:
        srv.close()
    assert srv.handshakes == 2 and len(saved) == 1 and saved[0] is agent.provider._idle[0]
    assert len(made) == 2 and only_kept_open(agent, made)


def test_an_error_event_does_not_keep_the_connection(tmp_path, monkeypatch):
    srv = FakeResponsesWS([{"error": "server_error"}, [say("Retried.")], [say("Next.")]])
    try:
        mod, agent = ws_agent(tmp_path, srv.url)
        made = opened(mod, monkeypatch)
        assert agent.submit("hi") == ("replied", "Retried.")
        assert len(made) == 2 and only_kept_open(agent, made)
        assert agent.submit("next") == ("replied", "Next.")
    finally:
        srv.close()
    assert srv.handshakes == 2 and connections(agent) == ["new", "new", "reused"]


def test_a_steer_left_unanswered_does_not_keep_the_connection(tmp_path, monkeypatch):
    srv = FakeResponsesWS([{"output": [call("bash", 1, command="echo hi")], "hold": True, "continue": None,
                            "accept": False}, [say("Done, and noted.")]])
    try:
        mod, agent = ws_agent(tmp_path, srv.url)
        saved, made = kept(agent), opened(mod, monkeypatch)

        def steer():
            srv.holding.wait(10)
            agent.queue_message("also note this")
        threading.Thread(target=steer, daemon=True).start()
        assert agent.submit("run it") == ("replied", "Done, and noted.")
    finally:
        srv.close()
    assert srv.handshakes == 2 and len(saved) == 1 and len(srv.steers) == 1 and only_kept_open(agent, made)
    assert "also note this" in json.dumps(srv.creates[1]["input"]) and agent.take_inbox() == []


@pytest.mark.parametrize("reuse", [True, False])
@pytest.mark.parametrize("config", [{}, {"stream_max_retries": 0, "retry_budget_s": 0}])
def test_no_replay_after_a_transmitted_create_loses_its_reply(tmp_path, monkeypatch, reuse, config):
    srv = FakeResponsesWS([[say("One.")], {"drop": True}, [say("Next.")]])
    try:
        mod, agent = ws_agent(tmp_path, srv.url, **config)
        made = opened(mod, monkeypatch)
        assert agent.submit("one") == ("replied", "One.")
        if not reuse:
            agent.close_transport()
        events = []
        agent.observer = lambda kind, data: events.append(kind)
        status, note = agent.submit("two")
        assert status == "error" and "charged" in note and "did not resend" in note
        assert len(srv.dropped) == 1 and len(srv.creates) == 1 and not srv.http
        assert "retry" not in events and "transport_fallback" not in events
        assert agent.provider._idle is None and all(ws.closed for ws in made)
        assert agent.meta["model_calls"] == 1 and not agent.meta["cost_known"]
        assert connections(agent) == ["new", "reused" if reuse else "new"]
        records = list(map(json.loads, agent.trace.requests.read_text().splitlines()))
        failed, = [r for r in records if r.get("kind") == "response" and not r["ok"]]
        assert failed["n"] == 2 and failed["error_type"] == "WebSocketUnconfirmed"
        assert agent.submit("different question") == ("replied", "Next.")
    finally:
        srv.close()


def test_an_unconfirmed_send_blocks_capped_spending_even_if_the_meta_save_failed(tmp_path, monkeypatch):
    srv = FakeResponsesWS([[say("One.")], {"drop": True}])
    try:
        mod, agent = ws_agent(tmp_path, srv.url, max_cost_usd=10)
        agent.submit("one")
        monkeypatch.setattr(agent, "save_meta", lambda: None)
        assert agent.submit("two")[0] == "error"
        reopened = mod.Agent(agent.h)
        reopened.start()
        assert reopened.submit("next")[0] == "stopped_max_cost"
        assert not reopened.meta["cost_known"] and len(srv.dropped) == 1 and not srv.http
    finally:
        srv.close()


def test_connection_limit_opens_a_new_connection_as_a_counted_retry(tmp_path, monkeypatch, capsys):
    srv = FakeResponsesWS([[say("One.")], {"error": "websocket_connection_limit_reached"}, [say("Two.")]])
    try:
        mod, agent = ws_agent(tmp_path, srv.url)
        made = opened(mod, monkeypatch)
        agent.submit("one")
        assert agent.submit("two") == ("replied", "Two.")
        assert len(made) == 2 and only_kept_open(agent, made)
    finally:
        srv.close()
    assert srv.handshakes == 2 and srv.creates[1] == srv.creates[2]
    assert not agent._ws_off and not srv.http and "stream retry 1" in capsys.readouterr().err


def test_close_closes_the_kept_connection(tmp_path):
    from freehand.runtime import providers
    providers.Responses().close()                                 # never opened
    srv = FakeResponsesWS([[say("One.")], [say("Two.")]])
    try:
        mod, agent = ws_agent(tmp_path, srv.url)
        agent.submit("one")
        idle = agent.provider._idle[0]
        agent.provider.close()
        agent.provider.close()
        assert idle.closed and agent.provider._idle is None
        agent.submit("two")
        idle = agent.provider._idle[0]
        agent.start()                                             # resuming replaces the provider: its socket goes
        assert idle.closed
    finally:
        srv.close()
    assert srv.handshakes == 2


def test_a_steer_accepted_but_not_continued_does_not_keep_the_connection(tmp_path, monkeypatch):
    srv = FakeResponsesWS([{"output": [call("bash", 1, command="echo hi")], "hold": True, "continue": None},
                           [say("Done, and noted.")]])
    try:
        mod, agent = ws_agent(tmp_path, srv.url)
        saved, made = kept(agent), opened(mod, monkeypatch)

        def steer():
            srv.holding.wait(10)
            agent.queue_message("also note this")
        threading.Thread(target=steer, daemon=True).start()
        assert agent.submit("run it") == ("replied", "Done, and noted.")
    finally:
        srv.close()
    assert srv.handshakes == 2 and len(saved) == 1 and only_kept_open(agent, made)


def test_a_steer_that_failed_to_send_does_not_keep_the_connection(tmp_path, monkeypatch):
    srv = FakeResponsesWS([{"output": [say("Half.")], "hold": True, "continue": None}])
    try:
        mod, agent = ws_agent(tmp_path, srv.url)
        ws_mod = mod._providers._wsclient()

        class Torn(ws_mod.WebSocket):
            def send_json(self, obj):
                super().send_json(obj)
                if obj.get("type") == "response.steer":           # out, but reported as failed partway
                    raise OSError("broken pipe")
        monkeypatch.setattr(ws_mod, "WebSocket", Torn)

        def steer():
            srv.holding.wait(10)
            agent.queue_message("stop")
        threading.Thread(target=steer, daemon=True).start()
        agent.submit("write")
        agent.submit("next")
    finally:
        srv.close()
    assert srv.handshakes == 2 and connections(agent) == ["new", "new"]


def test_a_failed_send_does_not_redial_or_fall_back_to_https(tmp_path, monkeypatch):
    srv = FakeResponsesWS([[say("One.")], [say("Two.")]])
    try:
        mod, agent = ws_agent(tmp_path, srv.url)
        monkeypatch.setattr(mod._providers, "_ws_readable", lambda ws: False)
        agent.submit("one")
        agent.provider._idle[0].sock.shutdown(socket.SHUT_WR)
        assert agent.submit("two")[0] == "error"
        assert agent.provider._idle is None
    finally:
        srv.close()
    assert srv.handshakes == 1 and len(srv.creates) == 1 and not srv.http
    assert connections(agent) == ["new", "reused"]


def test_a_call_over_https_closes_the_kept_connection(tmp_path):
    srv = FakeResponsesWS([[say("One.")], [say("Two.")]])
    try:
        mod, agent = ws_agent(tmp_path, srv.url)
        agent.submit("one")
        idle = agent.provider._idle[0]
        agent.steerable = False
        assert agent.submit("two") == ("replied", "Two.")
    finally:
        srv.close()
    assert len(srv.http) == 1 and idle.closed and agent.provider._idle is None


def test_a_stall_on_a_kept_connection_is_a_stall_not_a_dead_connection(tmp_path, monkeypatch, capsys):
    srv = FakeResponsesWS([[say("One.")], {"stall": True}, [say("Two.")]])
    try:
        mod, agent = ws_agent(tmp_path, srv.url, stream_idle_timeout_ms=300)
        mod._providers.KEEPALIVE_GRACE = 1
        agent.submit("one")
        reused = agent.provider._idle[0]
        assert agent.submit("two") == ("replied", "Two.")
    finally:
        srv.close()
    assert srv.handshakes == 2 and reused.closed and connections(agent) == ["new", "reused", "new"]
    assert "stream retry 1" in capsys.readouterr().err and not agent._ws_off


def test_a_cancel_just_after_the_reply_does_not_keep_the_connection(tmp_path):
    srv = FakeResponsesWS([[say("One.")]])
    try:
        mod, agent = ws_agent(tmp_path, srv.url)
        agent.stream_listener = lambda kind, data: agent.cancel() if kind == "response.completed" else None
        try:
            agent.submit("one")
        except mod.Cancelled:
            pass
    finally:
        srv.close()
    assert agent._cancel.is_set() and agent.provider._idle is None


@pytest.mark.parametrize("error", ["invalid_prompt", "Invalid prompt: your prompt was flagged as potentially "
                                   "violating our usage policy. Please try again with a different prompt: "
                                   "https://platform.openai.com/docs/guides/reasoning#advice-on-prompting"])
def test_declined_request_on_a_reused_socket_does_not_follow_the_next_message(tmp_path, error):
    srv = FakeResponsesWS([[say("ready")], {"error": error}, [say("finished")]])
    try:
        _, agent = ws_agent(tmp_path, srv.url, stream_max_retries=0)  # no resend budget: decline stands at once
        assert agent.submit("accepted") == ("replied", "ready")
        idle = agent.provider._idle[0]
        events = []
        agent.observer = lambda kind, data: events.append(kind)
        status, note = agent.submit("only in local history")
        assert status == "stopped_refusal" and "different request here" in note
        assert "could not be read" not in note and idle.closed
        assert "retry" not in events and "transport_fallback" not in events
        assert agent.submit("a different question") == ("replied", "finished")
        assert len(srv.creates) == 3 and not srv.http and connections(agent) == ["new", "reused", "new"]
        last = str(srv.creates[-1]["input"])
        assert "only in local history" not in last and "a different question" in last and "accepted" in last
    finally:
        srv.close()


def test_a_flagged_prompt_is_resent_and_can_succeed_on_the_socket(tmp_path):
    flagged = ("Invalid prompt: your prompt was flagged as potentially violating our usage policy. "
               "Please try again with a different prompt.")
    srv = FakeResponsesWS([[say("ready")], {"error": flagged}, [say("recovered")], [say("finished")]])
    try:
        _, agent = ws_agent(tmp_path, srv.url)
        assert agent.submit("accepted") == ("replied", "ready")
        events = []
        agent.observer = lambda kind, data: events.append((kind, data))
        assert agent.submit("resend me") == ("replied", "recovered")
        assert [e["reason"] for k, e in events if k == "retry"] == ["the provider rejected the prompt"]
        assert agent.last_stop is None and "conversation_stop" not in agent.meta
        assert agent.submit("a different question") == ("replied", "finished")
        assert len(srv.creates) == 4 and not srv.http
        assert "resend me" in str(srv.creates[1]["input"]) and "resend me" in str(srv.creates[2]["input"])
    finally:
        srv.close()


@pytest.mark.parametrize("status", [400, 404, 503])
def test_upgrade_policy_error_never_falls_back_to_http(tmp_path, status, monkeypatch):
    mod, agent = ws_agent(tmp_path, "http://127.0.0.1:1")
    ws = mod._providers._wsclient()
    attempts = []

    def declined(*args, **kwargs):
        attempts.append(1)
        raise ws.HandshakeError(status, '{"error":{"code":"invalid_prompt"}}', {})

    monkeypatch.setattr(ws, "WebSocket", declined)
    monkeypatch.setattr(mod._providers, "_post", lambda *args: pytest.fail("unexpected HTTP fallback"))
    assert agent.submit("declined")[0] == "stopped_refusal"
    assert attempts == [1] and not agent._ws_off


@pytest.mark.parametrize("config", [{"stream_max_retries": 0}, {"retry_budget_s": 0}])
def test_explicit_connection_limit_cannot_bypass_the_stream_or_wait_budget(tmp_path, config):
    srv = FakeResponsesWS([[say("ready")], {"error": "websocket_connection_limit_reached"}, [say("again")]])
    try:
        _, agent = ws_agent(tmp_path, srv.url, **config)
        assert agent.submit("first")[0] == "replied"
        assert agent.submit("second")[0] == "error"
        assert agent.provider._idle is None and not agent._ws_off
        assert srv.handshakes == 1 and len(srv.creates) == 2 and not srv.http
    finally:
        srv.close()
