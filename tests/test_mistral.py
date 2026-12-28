"""Mistral 5 on the direct Chat Completions route. Real requests go only to a local fake."""
from __future__ import annotations

import io
import json

import pytest

from fake_providers import FakeChat
from fakes import completed_worker, make_session, meta, transcript
from freehand import cli, session
from freehand.runtime import agent as runtime, auth, providers
from test_provider_conformance import _dummy_agent

BASE = "https://api.mistral.ai/v1"
FLASH = ("mistral-5-flash", "mistral-5-0-flash")
NANO = ("mistral-5-nano", "mistral-5-0-nano")


@pytest.mark.parametrize("model,effort", [(FLASH[0], "low"), (FLASH[1], "high"), (NANO[0], "max"), (NANO[1], "low")])
def test_mistral_5_offline_choices_and_request_match(tmp_path, monkeypatch, model, effort):
    monkeypatch.chdir(tmp_path)
    bodies = []

    def run(task, cwd, overrides, *args, **kwargs):
        cfg = session.new_config(cwd, interactive=False, overrides=overrides)
        assert session.model_efforts(cfg) == ["low", "high", "max"]
        assert cfg["context_window"] == 1_048_576
        a = _dummy_agent(model, BASE)
        a.cfg = cfg
        bodies.append(providers.Chat().body(a))
        return completed_worker(kwargs["invocation"])

    monkeypatch.setattr(cli, "run_print", run)
    assert cli.main(["--provider", "openai-chat", "--api-base", BASE, "--api-key-env", "MISTRAL_API_KEY",
                     "--model", model, "--effort", effort, "-p", "hi"]) == 0
    body, = bodies
    assert body["model"] == model and body["reasoning_effort"] == effort
    assert "thinking" not in body and "max_tokens" not in body
    limits = session.model_metadata(model)
    assert limits["max_output_tokens"] == 256_000 and limits["reasoning"]
    assert "image" in limits["input_modalities"]


@pytest.mark.parametrize("model,effort", [(FLASH[0], "none"), (NANO[0], "medium"), (FLASH[1], "xhigh")])
def test_mistral_5_invalid_cli_effort_never_starts_a_session(tmp_path, monkeypatch, capsys, model, effort):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "run_print", lambda *a, **kw: pytest.fail("must not send"))
    assert cli.main(["--provider", "openai-chat", "--api-base", BASE, "--model", model,
                     "--effort", effort, "-p", "hi"]) == 2
    assert "takes the reasoning effort low, high, max" in capsys.readouterr().err


def test_mistral_model_switch_and_discovery_respect_explicit_settings(tmp_path, monkeypatch):
    cfg = session.new_config(tmp_path, interactive=True, overrides={**session.SERVICES["mistral"], "model": FLASH[0]})
    assert cfg["reasoning_effort"] == "high" and cfg["context_window"] == 1_048_576
    assert session.model_changes({**cfg, "reasoning_effort": "medium"}, NANO[0])["reasoning_effort"] == "high"
    monkeypatch.setattr(auth, "get_json", lambda *a, **kw: {"data": [{"id": NANO[0], "max_context_length": 500000}]})
    session.refresh_models("", BASE, providers.CHAT)
    assert session.model_changes(cfg, NANO[0])["context_window"] == 500000
    assert session.model_metadata(NANO[0])["max_output_tokens"] == 256_000
    cfg["model_options"] = {NANO[0]: {"context_window": 384000, "max_output_tokens": 8192}}
    cfg.update(session.model_changes(cfg, NANO[0]), model=NANO[0])
    assert cfg["context_window"] == 384000 and cfg["max_output_tokens"] == 8192
    assert session.model_efforts(cfg) == ["low", "high", "max"]


def test_mistral_5_cache_hint_is_direct_only_optional_and_overridable():
    agent = _dummy_agent(FLASH[0], BASE, effort="low")
    chat = providers.Chat()
    key = chat.body(agent)["prompt_cache_key"]
    assert key and key == chat.body(agent)["prompt_cache_key"]
    agent.cfg["prompt_cache_key"] = False
    assert "prompt_cache_key" not in chat.body(agent)
    agent.cfg.update(prompt_cache_key=True, request_extra={"reasoning_effort": "max"})
    assert chat.body(agent)["reasoning_effort"] == "max"
    agent.cfg.update(request_extra={}, api_base="https://openrouter.ai/api/v1", model="mistralai/" + FLASH[0])
    body = chat.body(agent)
    assert "prompt_cache_key" not in body and "reasoning_effort" not in body
    assert body["reasoning"] == {"effort": "low"}
    agent.cfg.update(api_base=BASE, model="mistral-other")
    assert "reasoning_effort" not in chat.body(agent) and "prompt_cache_key" not in chat.body(agent)


@pytest.mark.parametrize("model,inp", [
    (FLASH[0], 272_000), (FLASH[0], 272_001), (FLASH[1], 1_000_000),
    (NANO[0], 100_000), (NANO[0], 1_000_000), (NANO[1], 512_000),
])
def test_mistral_5_standard_prices_do_not_jump_at_long_context(tmp_path, model, inp):
    a = runtime.Agent(tmp_path / "session")
    a.cfg.update(model=model, api_base=BASE, provider=providers.CHAT, pricing_per_token=None)
    usage = providers.Chat.usage({"prompt_tokens": inp, "prompt_tokens_details": {"cached_tokens": 64_000},
                                  "completion_tokens": 10_000, "completion_tokens_details": {"reasoning_tokens": 8000}})
    a.account({"usage": usage})
    expected = ((inp - 64_000) * .21 + 64_000 * .025 + 10_000 * .6) / 1_000_000
    assert a.meta["cost_known"] and a.meta["cost_usd"] == round(expected if model in FLASH else expected / 2, 6)
    assert a.meta["reasoning_tokens"] == 8000 and a.meta["last_context_tokens"] == inp


def test_mistral_5_uses_an_explicit_session_rate_before_list_prices(tmp_path):
    a = runtime.Agent(tmp_path / "session")
    a.cfg.update(model=FLASH[0], api_base=BASE, pricing_per_token={"input": 1e-6, "output": 2e-6, "cached_input": 0})
    a.account({"usage": {"input_tokens": 900000, "output_tokens": 20000}})
    assert a.meta["cost_usd"] == 0.94


def route_to(monkeypatch, srv):
    post = providers._post

    def local_post(agent, url, *args, **kwargs):
        assert url == BASE + "/chat/completions"
        return post(agent, srv.url + "/v1/chat/completions", *args, **kwargs)

    monkeypatch.setattr(providers, "_post", local_post)


def thinking(text):
    return {"type": "thinking", "thinking": [{"type": "text", "text": text}]}


def test_mistral_mixed_stream_is_replayable_but_only_the_answer_is_text():
    close = {"closed": True, "signature": "example"}
    deltas = [[{**thinking("first "), "closed": False}],
              [{**thinking("second"), **close}, {"type": "text", "text": "An"}], "swer"]
    lines = [json.dumps({"choices": [{"delta": {"content": delta}}]}) for delta in deltas] + ["[DONE]"]
    chat, agent = providers.Chat(), _dummy_agent(FLASH[0], BASE)
    wire = "".join(f"data: {line}\n\n" for line in lines).encode()
    response = chat.read_stream(io.BytesIO(wire), agent)
    kept, calls, text = chat.digest(response)
    assert text == "Answer" and not calls
    assert kept[0]["content"] == [{**thinking("first second"), **close}, {"type": "text", "text": "Answer"}]
    assert "".join(d["delta"] for e, d in agent._events if e == "response.output_text.delta") == "Answer"
    pieces = [d["delta"] for e, d in agent._events if e == "response.reasoning_summary_text.delta"]
    assert "".join(pieces) == "first second"
    agent.items = kept
    assert chat.body(agent)["messages"][-1] == kept[0]
    agent.cfg["send_reasoning"] = False
    assert "first second" not in str(chat.body(agent))
    assert "first second" not in str(chat.digest(response, keep_reasoning=False))
    assert "first second" in str(kept) and chat.strip_reasoning(kept) == 1
    assert "first second" not in str(kept) and "Answer" in str(kept)


@pytest.mark.parametrize("model,stream", [(FLASH[0], False), (NANO[0], True)])
def test_mistral_5_tool_round_trip_and_restart(tmp_path, monkeypatch, model, stream):
    script = [{"content": [thinking("inspect")], "tool_calls": [("bash", {"command": "printf once >> count"})]},
              {"content": [thinking("finished"), {"type": "text", "text": "Done"}]}, {"content": "Next"}]
    srv = FakeChat(script if stream else [("json", step) for step in script],
                   usage={"prompt_tokens": 500000, "prompt_tokens_details": {"cached_tokens": 400000},
                          "completion_tokens": 10000})
    route_to(monkeypatch, srv)
    try:
        h = make_session(tmp_path, BASE, provider=providers.CHAT, model=model, reasoning_effort="max", stream=stream,
                         pricing_per_token=None, context_window=1_048_576, max_output_tokens=16384)
        agent = runtime.Agent(h)
        agent.start()
        assert agent.submit("one") == ("replied", "Done")
        assert meta(h)["cost_usd"] == (0.074 if model in FLASH else 0.037)
        assert "finished" in str(transcript(h))
        reopened = runtime.Agent(h)
        assert reopened.start() and reopened.submit("two") == ("replied", "Next")
    finally:
        srv.close()
    assert len(srv.requests) == 3 and (tmp_path / "work/count").read_text() == "once"
    assert all(req["reasoning_effort"] == "max" and req["max_tokens"] == 16384 for req in srv.requests)
    assert len({req["prompt_cache_key"] for req in srv.requests}) == 1
    messages = srv.requests[1]["messages"]
    assistant = next(m for m in messages if m.get("tool_calls"))
    assert assistant["content"] == [thinking("inspect")]
    tool = next(m for m in messages if m["role"] == "tool")
    assert tool["tool_call_id"] == assistant["tool_calls"][0]["id"] and len(tool["tool_call_id"]) == 9
    assert "finished" in str(srv.requests[2]["messages"])


def test_mistral_5_saved_invalid_effort_fails_before_transmission(tmp_path, monkeypatch):
    h = make_session(tmp_path, BASE, provider=providers.CHAT, model=NANO[0], reasoning_effort="xhigh")
    monkeypatch.setattr(providers, "_post", lambda *a, **kw: pytest.fail("invalid effort sent"))
    agent = runtime.Agent(h)
    agent.start()
    status, detail = agent.submit("question")
    assert status == "error" and "low, high, max" in detail
    assert agent.meta["model_calls"] == 0


@pytest.mark.parametrize("tier,expected", [("standard", .037), ("priority", .06475)])
def test_mistral_bills_the_served_tier_after_cache_discounts(tmp_path, tier, expected):
    a = runtime.Agent(tmp_path / "session")
    a.cfg.update(model=FLASH[0], api_base=BASE, provider=providers.CHAT, request_extra={"service_tier": "auto"})
    usage = providers.Chat.usage({"prompt_tokens": 500000, "prompt_tokens_details": {"cached_tokens": 400000},
                                  "completion_tokens": 10000, "service_tier": tier})
    a.account({"usage": usage})
    assert a.meta["cost_usd"] == expected


def test_mistral_5_does_not_replace_a_gateway_charge_with_direct_pricing(tmp_path):
    a = runtime.Agent(tmp_path / "session")
    a.cfg.update(model="mistralai/" + FLASH[0], provider=providers.CHAT, api_base="https://openrouter.ai/api/v1")
    usage = providers.Chat.usage({"prompt_tokens": 500000, "completion_tokens": 1000, "cost": .045})
    a.account({"usage": usage})
    assert a.meta["cost_known"] and a.meta["cost_usd"] == .045


def test_mistral_5_usage_missing_is_not_free_even_after_restart(tmp_path):
    h = make_session(tmp_path, BASE, provider=providers.CHAT, model=FLASH[0], max_cost_usd=1, pricing_per_token=None)
    a = runtime.Agent(h)
    a.start()
    a.account({"usage": providers.Chat.usage({})})
    a.save_state()
    b = runtime.Agent(h)
    b.start()
    assert not b.meta["cost_known"] and "unknown" in b._budget_stop()


def test_chat_keeps_distinct_signed_blocks_and_their_order():
    first = {**thinking("first"), "signature": "first"}
    second = {**thinking("second"), "signature": "second"}
    ref = {"type": "tool_reference", "name": "file"}
    second["thinking"].append(ref)
    blocks = [{"type": "text", "text": "start"}, first, second, {"type": "text", "text": "end"}]
    assert providers._chat_chunks(blocks) == blocks


def test_check_mistral_uses_the_selected_model_and_effort_without_changing_astra(monkeypatch):
    astra = {"reasoning_effort": "max", "context_window": 272000}
    original = {"model": "gpt-6.3-astra", "model_options": {"gpt-6.3-astra": astra}}
    session.write_settings(original)
    monkeypatch.setenv("MISTRAL_API_KEY", "test-key")
    monkeypatch.setattr(auth, "get_json", lambda *a, **kw: {"data": [{"id": FLASH[0]}]})
    srv = FakeChat([{"content": [thinking("check")], "tool_calls": [("bash", {"command": "echo freehand-check"})]},
                    {"content": [thinking("ok"), {"type": "text", "text": "ok"}]}])
    route_to(monkeypatch, srv)
    try:
        assert cli.main(["check", "mistral", "--model", FLASH[0], "--effort", "max"]) == 0
    finally:
        srv.close()
    assert [(b["model"], b["reasoning_effort"]) for b in srv.requests] == [(FLASH[0], "max")] * 2
    assert session.read_settings() == original
