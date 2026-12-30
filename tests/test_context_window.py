"""Context window: from the model list (cached) or the built-in table, in the status line and bar; overflow."""
from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler

import pytest

from fakes import FakeAuth, FakeResponses, call, developer_texts, say, load_runtime, make_session, send_json, transcript
from freehand import session, ui
from freehand.runtime.compaction import estimate
from test_runtime import serve


def test_status_line_counts_tool_output_once_and_reflects_a_mid_turn_edit(tmp_path):
    edit = """echo '{"items":[{"role":"user","content":"short"}]}' > "$FREEHAND_SESSION"/transcript.json"""
    srv = FakeResponses([[call("bash", 1, command="printf '%032000d' 0")],
                         [call("bash", 2, command=edit)], [say("ok")]])
    try:
        h = make_session(tmp_path, srv.url, context_window=500000)
        agent = load_runtime(h).Agent(h)
        assert agent.run() == 0
    finally:
        srv.close()
    first, grown, shrunk = [r["input"] for r in srv.requests]
    large = 1000 + estimate(grown[len(first):-1])
    small = estimate(agent.prompt) + estimate(agent.tools) + estimate(shrunk[:-1])
    assert large > 9000 and small < 2000
    assert f"context {large:,} / 500,000 tokens | total in 1,000" in developer_texts(grown)[-1]
    assert f"context {small:,} / 500,000 tokens | total in 2,001" in developer_texts(shrunk)[-1]
    assert agent.meta["last_context_tokens"] == 1002 and agent.meta["input_tokens"] == 3003


def test_benchmark_sessions_without_a_window_keep_the_old_status_line(tmp_path):
    srv = FakeResponses([[call("bash", 1, command="true")], [say("ok")]])
    try:
        h = make_session(tmp_path, srv.url)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    status = [t for t in developer_texts(srv.requests[1]["input"]) if "[harness] turn 1" in t][0]
    assert "context 1,000 tokens |" in status


def test_new_sessions_take_the_window_from_the_cache_then_the_table(tmp_path, monkeypatch):
    d = session.create(tmp_path, interactive=True, overrides={"model": "gpt-6-astra"})
    assert json.loads((d / "config.json").read_text())["context_window"] == 272000
    fake = FakeAuth()
    try:
        session.refresh_models("t", fake.url + "/v1")           # the fake lists gpt-6.1-sol without a window
    finally:
        fake.close()
    cache = json.loads((session.auth.home() / "models.json").read_text())
    assert "gpt-6.1-sol" in cache["models"] and cache["fetched"] > 0
    cache["models"]["gpt-6.1-sol"]["context_window"] = 123456
    (session.auth.home() / "models.json").write_text(json.dumps(cache))
    d2 = session.create(tmp_path, interactive=True, overrides={"model": "gpt-6.1-sol"})
    assert json.loads((d2 / "config.json").read_text())["context_window"] == 123456
    assert session.context_window("unknown-model") is None


@pytest.mark.parametrize("settings, expected", [
    ({}, 272000),
    ({"context_window": 400000}, 400000),
    ({"context_window": 400000, "model_options": {"example": {"context_window": 128000}}}, 128000),
])
def test_model_refresh_respects_configured_windows(tmp_path, monkeypatch, settings, expected):
    session.write_settings({"model": "example", **settings})
    d = session.create(tmp_path, interactive=True)
    app = ui.Interactive(d, tmp_path)
    monkeypatch.setattr(ui.auth.Store, "has_login", lambda self: True)
    monkeypatch.setattr(ui.auth.Store, "access_token", lambda self: "test")
    models = [{"slug": "example", "context_window": 272000}]
    monkeypatch.setattr(ui.auth, "get_json", lambda *a, **kw: {"models": models})
    monkeypatch.setattr(ui.threading.Thread, "start", ui.threading.Thread.run)  # finish the refresh before checking
    app.refresh_models_later()
    assert session.context_window("example") == 272000
    assert app.agent.cfg["context_window"] == expected
    assert json.loads((d / "config.json").read_text())["context_window"] == expected


def test_an_overflow_ends_the_turn_as_context_full(tmp_path):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            send_json(self, 400, {"error": {"code": "context_length_exceeded", "type": "invalid_request_error",
                                            "message": "Your input exceeds the context window of this model."}})

    server, url = serve(Handler)
    try:
        h = make_session(tmp_path, url, context_window=272000)
        agent = load_runtime(h).Agent(h)
        agent.start()
        status, summary = agent.submit("hello")
    finally:
        server.shutdown()
        server.server_close()
    assert status == "context_full" and "272,000" in summary


FM_OVERFLOW = {"error": {"message": "The session's transcript exceeded the model's context size.",
                         "type": "server_error", "code": "500"}}


@pytest.mark.parametrize("stream", [True, False])
def test_apple_fm_overflow_is_context_full_and_not_retried(tmp_path, stream):
    # `fm serve` reports overflow as a server error: in-stream after HTTP 200, or HTTP 500 without streaming.
    # Each retry would resend the whole conversation against Apple's daily PCC quota.
    posts = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            posts.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            if not stream:
                return send_json(self, 500, FM_OVERFLOW)
            data = (b'data: {"choices":[{"index":0,"delta":{"role":"assistant"}}]}\n\n'
                    b"event: error\ndata: " + json.dumps(FM_OVERFLOW).encode() + b"\n\n")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server, url = serve(Handler)
    try:
        h = make_session(tmp_path, url, provider="openai-chat", model="pcc", auth="none", stream=stream,
                         context_window=32768)
        agent = load_runtime(h).Agent(h)
        agent.start()
        status, summary = agent.submit("hello")
    finally:
        server.shutdown()
        server.server_close()
    assert status == "context_full" and "32,768" in summary
    assert len(posts) == 1


def test_status_bar_shows_used_over_window(tmp_path):
    h = make_session(tmp_path, "http://127.0.0.1:1", context_window=500000, model="gpt-6.1-sol")
    agent = load_runtime(h).Agent(h)
    agent.start()
    agent.meta["last_context_tokens"] = 450000
    assert "context 450.0K/500.0K (90%)" in ui.status_text(agent)


def test_every_current_claude_model_through_a_gateway_has_its_window():
    # a model without a window has no context meter, and the model is never told how full its context is
    for name in ("claude-sonnet-4-6", "claude-opus-4-7", "claude-opus-4-6", "claude-opus-4-8", "claude-haiku-5-5"):
        assert session.context_window(f"gw-anthropic-{name}") == 1000000, name
    assert session.context_window("gw-anthropic-claude-haiku-4-5") == 200000


def test_every_claude_or_gpt_model_with_a_window_has_a_price():
    # The two tables are kept by hand; a model in one and not the other showed no cost (sonnet-4-6 did)
    from freehand.runtime import agent
    missing = [m for m in session.CONTEXT_WINDOWS if m.startswith(("claude-", "gpt-")) and m not in agent.PRICING]
    assert not missing, missing


def test_refresh_cannot_write_temporary_model_window_over_saved_session(tmp_path, monkeypatch):
    d = session.create(tmp_path, interactive=True, overrides={"model": "gpt-6.1-sol"})
    app = ui.Interactive(d, tmp_path)
    saved = (d / "config.json").read_bytes()
    session.apply_run_overrides(app.agent.cfg, {"model": "example"})
    monkeypatch.setattr(ui, "plan_signs", lambda cfg: True)
    monkeypatch.setattr(ui.auth.Store, "access_token", lambda self: None)
    monkeypatch.setattr(ui.threading.Thread, "start", ui.threading.Thread.run)
    models = [{"slug": "example", "context_window": 72000}]
    monkeypatch.setattr(ui.auth, "get_json", lambda *a, **kw: {"models": models})
    app.refresh_models_later()
    assert app.agent.cfg["context_window"] == 72000
    assert (d / "config.json").read_bytes() == saved


def test_background_discovery_only_uses_the_plan_service(tmp_path, monkeypatch):
    d = session.create(tmp_path, interactive=True, overrides={"api_base": "http://127.0.0.1:1", "auth": "chatgpt"})
    app = ui.Interactive(d, tmp_path)
    monkeypatch.setattr(ui.threading.Thread, "start", ui.threading.Thread.run)
    monkeypatch.setattr(ui.auth.Store, "has_login", lambda self: True)
    monkeypatch.setattr(ui.auth.Store, "access_token", lambda self: pytest.fail("unrelated service"))
    app.refresh_models_later()


@pytest.mark.parametrize("reason", ["context_window_exceeded", "context_length_exceeded",
                                    "model_context_window_exceeded"])
def test_gateway_context_stop_retains_mid_turn_user_input(tmp_path, reason):
    h = make_session(tmp_path, "http://127.0.0.1:1", max_turns=2)
    agent = load_runtime(h).Agent(h)
    agent.start()
    follow = agent.provider.user([{"type": "input_text", "text": "also this"}])
    agent.call_model = lambda: {"status": "incomplete", "incomplete_details": {"reason": reason},
                                "output": [follow, say("unfinished")], "_steered": ["also this"]}
    assert agent.submit("first")[0] == "context_full"
    assert agent.meta["model_calls"] == 1
    assert transcript(h) == [agent.provider.user([{"type": "input_text", "text": "first"}]), follow]

    # A background edit made during the next request is not part of the accepted prefix. Even a restart
    # and a subsequent validation error must keep the steer, not the partial output or the rejected edit.
    edit = {"role": "user", "content": "concurrent edit"}
    before = transcript(h)
    later = agent.provider.user([{"type": "input_text", "text": "later"}])

    def exhausted():
        (h / "transcript.json").write_text(json.dumps({"items": [edit]}))
        return {"status": "incomplete", "incomplete_details": {"reason": reason},
                "output": [later, say("unfinished")], "_steered": ["later"]}

    agent.call_model = exhausted
    assert agent.submit("second")[0] == "context_full" and transcript(h) == [edit, later]
    mod = load_runtime(h)
    resumed = mod.Agent(h)
    resumed.start()
    assert resumed.edited_pending

    def reject_edit():
        if edit in resumed.items:
            raise mod.ModelError(400, "Invalid input history")
        return {"status": "completed", "output": [say("ok")]}

    resumed.call_model = reject_edit
    assert resumed.submit("third") == ("replied", "ok")
    restored = transcript(h)
    assert restored[:len(before)] == before and edit not in restored and restored.count(later) == 1
