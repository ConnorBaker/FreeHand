"""Explicit Responses tiers survive configuration and both transports without changing authentication or effort."""
from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler

import pytest

from fake_ws import FakeResponsesWS
from fakes import FakeResponses, completed_worker, load_runtime, make_session, meta, say, send_json
from freehand import cli, session
from freehand.runtime import providers
from test_connections import add, post, state
from test_provider_conformance import _dummy_agent
from test_runtime import serve
import test_workbench as wb

client = wb.client


@pytest.mark.parametrize("plan", [False, True])
@pytest.mark.parametrize("tier", [None, "auto", "default", "priority", "flex", "fast", "scale",
                                 "ultrafast", "future-tier"])
def test_responses_tier_is_explicit_and_independent(plan, tier):
    agent = _dummy_agent("custom-model", effort="high")
    agent.cfg.update(stream=False, max_output_tokens=123, request_extra={"service_tier": "ignored"})
    original = providers.Responses().body(agent, plan)
    assert "service_tier" not in original
    agent.cfg["service_tier"] = tier
    body = providers.Responses().body(agent, plan)
    assert body == (original if tier is None else {**original, "service_tier": tier})
    assert body["model"] == "custom-model" and body["reasoning"] == {"effort": "high"}
    assert body["store"] is False and body["stream"] is plan
    assert ("max_output_tokens" in body) is not plan


def test_other_providers_do_not_take_the_responses_tier():
    agent = _dummy_agent("claude-opus-5-5")
    chat, anthropic = providers.Chat().body(agent), providers.Anthropic().params(agent)
    agent.cfg["service_tier"] = "priority"
    assert providers.Chat().body(agent) == chat
    assert providers.Anthropic().params(agent) == anthropic


@pytest.mark.parametrize("auth", ["api_key", "chatgpt"])
@pytest.mark.parametrize("transport", ["http", "websocket", "fallback"])
@pytest.mark.parametrize("tier", [None, "priority"])
def test_tier_reaches_the_wire_with_either_credential(tmp_path, monkeypatch, auth, transport, tier):
    if transport == "http":
        srv = FakeResponses([[say("ok")]])
    else:
        srv = FakeResponsesWS([[say("ok")]], refuse=404 if transport == "fallback" else None)
    try:
        h = make_session(tmp_path, srv.url, auth=auth, service_tier=tier, reasoning_effort="high",
                         stream=False, mid_turn_steering=transport != "http", max_output_tokens=123,
                         api_key_env="OPENAI_API_KEY")
        mod = load_runtime(h)
        monkeypatch.setenv("OPENAI_API_KEY", "fixture-api-key")
        monkeypatch.setattr(mod._auth.Store, "access_token", lambda self, force=False: "fixture-plan-token")
        agent = mod.Agent(h)
        agent.start()
        agent.steerable = transport != "http"
        assert agent.submit("hello") == ("replied", "ok")
    finally:
        srv.close()
    requests = srv.requests if transport == "http" else srv.http if transport == "fallback" else srv.creates
    assert len(requests) == 1
    body = requests[0]
    assert ("service_tier" in body) is (tier is not None)
    if tier is not None:
        assert body["service_tier"] == tier
    assert body["reasoning"] == {"effort": "high"} and body["model"] == "fake"
    assert ("max_output_tokens" in body) is (auth == "api_key")
    assert body["store"] is False and agent.meta["auth"] == auth
    if transport != "websocket":
        assert body["stream"] is (auth == "chatgpt")
    else:
        assert "stream" not in body


@pytest.mark.parametrize("auth", ["api_key", "chatgpt"])
def test_rejected_tier_does_not_retry_downgrade_or_switch_credentials(tmp_path, monkeypatch, auth):
    requests, headers = [], []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            headers.append(self.headers["Authorization"])
            send_json(self, 400, {"error": {"type": "invalid_request_error", "param": "service_tier",
                                           "message": "service_tier priority is not supported"}})

    srv, url = serve(Handler)
    try:
        h = make_session(tmp_path, url, auth=auth, service_tier="priority", api_key_env="OPENAI_API_KEY")
        mod = load_runtime(h)
        monkeypatch.setenv("OPENAI_API_KEY", "fixture-api-key")
        monkeypatch.setattr(mod._auth.Store, "access_token", lambda self, force=False: "fixture-plan-token")
        assert mod.Agent(h).run() != 0
    finally:
        srv.shutdown()
        srv.server_close()
    assert len(requests) == 1 and requests[0]["service_tier"] == "priority"
    assert headers == ["Bearer " + ("fixture-plan-token" if auth == "chatgpt" else "fixture-api-key")]
    assert json.loads((h / "config.json").read_text())["service_tier"] == "priority"
    assert "service_tier priority is not supported" in meta(h)["finish_summary"]


@pytest.mark.parametrize("default", [None, "priority"])
def test_tier_model_overrides_restore_connection_default(client, default):
    cfg = {"provider": "openai-responses", "model": "custom-a", "service_tier": default,
           "model_options": {"custom-a": {"service_tier": "default"}, "custom-b": {"service_tier": "flex"},
                             "custom-c": {"service_tier": None}}}
    add(client, config=cfg, default=True)
    c = client.hub.controller(wb.create(client))
    assert c.agent.cfg["service_tier"] == "default"
    for model, tier in [("custom-b", "flex"), ("other", default), ("custom-c", default), ("custom-a", "default")]:
        c.configure("model", model)
        assert c.agent.cfg["service_tier"] == tier
    assert c.agent.cfg["model_defaults"]["service_tier"] == default


def test_tier_profiles_and_advanced_clear_do_not_change_existing_session(client):
    cfg = {"provider": "openai-responses", "model": "custom", "service_tier": "priority"}
    a = add(client, "A", cfg, default=True)
    c = client.hub.controller(wb.create(client))
    before = dict(c.agent.cfg)
    b = add(client, "B", {"provider": "openai-responses", "model": "custom"})
    for cid, tier in [(b, None), (a, "priority"), (b, None), (a, "priority")]:
        assert post(client, operation="activate", id=cid)[0] == 200
        assert session.new_config(client.hub.cwd, interactive=True).get("service_tier") == tier
    assert wb.get(client, "advanced")[1]["values"]["service_tier"] == "priority"
    assert wb.post(client, "advanced", values={"service_tier": None})[0] == 200
    assert "service_tier" not in session.read_settings()
    assert "service_tier" not in next(p for p in state(client)["items"] if p["id"] == a)["config"]
    assert c.agent.cfg == before
    for provider in ("anthropic", "openai-chat"):
        session.save_setting("service_tier", "priority")
        assert "service_tier" not in session.new_config(client.hub.cwd, interactive=True,
                                                       overrides={"provider": provider})


@pytest.mark.parametrize("tier", [True, 123, [], {}, "", " priority", "priority\n", "a" * 101])
@pytest.mark.parametrize("override", [False, True])
def test_invalid_tiers_fail_before_saving(client, tier, override):
    setting = {"service_tier": tier}
    values = {"model_options": {"custom": setting}} if override else setting
    before = session.read_settings()
    assert wb.post(client, "advanced", values={"model": "not-saved", **values})[0] == 400
    assert post(client, name="Not saved", config={"provider": "openai-responses", **values})[0] == 400
    assert session.read_settings() == before


def test_future_tier_name_is_not_rewritten(client):
    assert wb.post(client, "advanced", values={"service_tier": "future-tier"})[0] == 200
    assert session.new_config(client.hub.cwd, interactive=False)["service_tier"] == "future-tier"


def test_fast_cli_and_resume_reach_the_wire_without_changing_defaults(tmp_path, monkeypatch):
    import fakes

    astra = "gpt-6.3-astra"
    stream = fakes.stream_events
    monkeypatch.setattr(fakes, "stream_events", lambda r: stream({**r, "service_tier": "default"}))
    monkeypatch.chdir(tmp_path)
    srv = FakeResponses([[say("ok")]] * 4)
    try:
        session.write_settings({"api_base": srv.url, "model": astra,
                                "model_options": {astra: {"reasoning_effort": "max", "service_tier": "flex"}}})
        before = session.settings_path().read_bytes()
        assert cli.main(["--fast", "-p", "first"]) == 0
        d = session.for_cwd(tmp_path, interactive_only=False)[0]["path"]
        saved = (d / "config.json").read_bytes()
        assert cli.main(["--resume", d.name, "--no-fast", "-p", "second"]) == 0
        assert cli.main(["--resume", d.name, "--model", "other", "-p", "third"]) == 0
        assert cli.main(["--resume", d.name, "-p", "fourth"]) == 0
    finally:
        srv.close()
    assert [r.get("service_tier") for r in srv.requests] == ["priority", "default", None, "priority"]
    assert all(r["reasoning"]["effort"] == "max" for r in srv.requests if r["model"] == astra)
    assert session.settings_path().read_bytes() == before and (d / "config.json").read_bytes() == saved
    records = map(json.loads, (d / "log/journal.jsonl").read_text().splitlines())
    calls = [r for r in records if r["kind"] == "model_call"]
    assert [r.get("requested_service_tier") for r in calls] == ["priority", "default", None, "priority"]
    assert [r["service_tier"] for r in calls] == ["default"] * 4


def test_fast_is_not_a_connection_default_or_a_chat_option(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    cfg = session.new_config(tmp_path, interactive=True, overrides={"service_tier": "priority"})
    assert cfg["service_tier"] == "priority"
    assert session.model_changes(cfg, "other")["service_tier"] is None
    session.write_settings({"provider": providers.CHAT, "model": "other", "api_base": "https://example.invalid"})
    assert cli.main(["--fast", "-p", "test"]) == 2
    assert "requires an OpenAI Responses connection" in capsys.readouterr().err
    assert not session.for_cwd(tmp_path, interactive_only=False)
    d = session.create(tmp_path, interactive=False)
    assert cli.main(["--resume", d.name, "--fast", "--json", "-p", "test"]) == 2
    error = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert error["status"] == "error" and "OpenAI Responses" in error["summary"]
    assert cli.main(["check", "--fast"]) == 2


@pytest.mark.parametrize("flag,tier", [("--fast", "priority"), ("--no-fast", "default")])
def test_named_agent_speed_flags(monkeypatch, flag, tier):
    seen = []

    def run(task, cwd, options, *args, **kwargs):
        seen.append(options)
        return completed_worker(kwargs["invocation"])

    monkeypatch.setattr(cli, "run_print", run)
    assert cli.main(["agent", "run", flag, "tester", "test"]) == 0
    assert cli.main([flag, "agent", "run", "tester", "test"]) == 0
    assert seen == [{"service_tier": tier}] * 2


@pytest.mark.parametrize("flags", [["--no-fast", "check", "--fast"], ["--fast", "agent", "run", "--no-fast"],
                                   ["--provider", "anthropic", "--fast", "agent", "run", "tester", "task"]])
def test_speed_does_not_override_a_conflicting_flag_or_drop_a_named_agents_route(flags):
    with pytest.raises(SystemExit) as exc:
        cli.main(flags)
    assert exc.value.code == 2


def test_model_change_drops_stale_saved_speed_after_temporary_switch(tmp_path):
    from freehand.runtime.agent import Agent

    d = session.create(tmp_path, interactive=True, overrides={"model": "a", "service_tier": "priority"})
    agent = Agent(d)
    agent.start()
    session.apply_run_overrides(agent.cfg, {"model": "b"})
    assert agent.cfg["service_tier"] is None
    session.change_setting(agent, "model", "c")
    reloaded = Agent(d)
    reloaded.start()
    assert reloaded.cfg["model"] == "c" and reloaded.cfg["service_tier"] is None


def test_same_model_keeps_standard_without_persisting_a_run_override(tmp_path):
    from freehand.runtime.agent import Agent

    session.save_setting("model_options", {"a": {"service_tier": "priority"}})
    d = session.create(tmp_path, interactive=True, overrides={"model": "a"})
    agent = Agent(d)
    agent.start()
    session.apply_run_overrides(agent.cfg, {"service_tier": "default"})
    session.change_setting(agent, "model", "a")
    assert agent.cfg["service_tier"] == "default"
    assert json.loads((d / "config.json").read_text())["service_tier"] == "priority"


@pytest.mark.parametrize("served,plan", [("default", False), ("fast", True)])
def test_check_fast_distinguishes_delivery_from_success(monkeypatch, capsys, served, plan):
    import fakes

    events = fakes.stream_events
    monkeypatch.setattr(fakes, "stream_events", lambda r: events({**r, "service_tier": served}))
    srv = FakeResponses([[fakes.call("bash", 1, command="echo freehand-check")], [say("ok")]])
    try:
        model = "gpt-6.3-astra"
        session.write_settings({"api_base": srv.url, "model": model})
        if plan:
            # The two additional encrypted-reasoning requests must use the same local endpoint and options.
            monkeypatch.setitem(cli.runtime.DEFAULT_CONFIG, "api_base", srv.url)
            monkeypatch.setattr(cli.auth.Store, "active", lambda self: {"subject": "test", "refresh_token": True})
            monkeypatch.setattr(cli.auth.Store, "access_token", lambda *a, **kw: "test")
            monkeypatch.setattr(cli.auth, "list_models", lambda *a: [{"slug": model}])
        assert cli.main(["check", "--fast", "--effort", "max"]) == 0
    finally:
        srv.close()
    out = capsys.readouterr().out
    assert f"processing tier requested: priority; agent responses: {served} × 2" in out
    assert ("Fast not confirmed" in out) == (served == "default")
    if plan:
        assert "developer-role status messages accepted" in out and "encrypted reasoning round trip" in out
    options = [(req["service_tier"], req["reasoning"]["effort"]) for req in srv.requests]
    assert options == [("priority", "max")] * (4 if plan else 2)
