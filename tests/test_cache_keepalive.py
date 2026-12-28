"""While a command runs longer than the prompt cache lives, the cache is read again so the next call does not have to
write the whole context a second time."""
from __future__ import annotations

import io
import json
import signal
import threading
import time

import pytest

from fake_providers import FakeAnthropic, text, tool_use
from fakes import FakeResponses, call, load_runtime, make_session, meta, say, transcript

PRICES = {"input": 1e-5, "cached_input": 1e-6, "cache_write": 1.25e-5, "output": 5e-5}


def claude(tmp_path, url, monkeypatch, **cfg):
    monkeypatch.setenv("FH_ANTHROPIC_KEY", "sk-ant-test")
    cfg = {"model": "claude-opus-5-5", "pricing_per_token": PRICES, "cache_keepalive_s": 0.3, **cfg}
    return make_session(tmp_path, url, provider="anthropic", api_key_env="FH_ANTHROPIC_KEY", **cfg)


def journal(h, kind):
    lines = (h / "log" / "journal.jsonl").read_text().splitlines()
    return [e for e in map(json.loads, lines) if e.get("kind") == kind]


def run(tmp_path, monkeypatch, script, **cfg):
    srv = FakeAnthropic(script)
    try:
        h = claude(tmp_path, srv.url, monkeypatch, **cfg)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    return srv, h


def same_but_for_the_reply(body):
    return {k: v for k, v in body.items() if k not in ("max_tokens", "stream")}


def test_a_long_command_keeps_the_cache_warm_with_the_last_request_and_no_reply(tmp_path, monkeypatch):
    srv, h = run(tmp_path, monkeypatch, [[tool_use("bash", 1, command="sleep 1.4; echo ready")], [text("done")]])
    assert len(srv.requests) == 2 and len(srv.keepalives) >= 2            # the script was not consumed by keep-alives
    for ping in srv.keepalives:
        # tools, thinking, effort and messages exactly as cached: any difference would write the context again
        assert same_but_for_the_reply(ping) == same_but_for_the_reply(srv.requests[0])
        assert ping["max_tokens"] == 0 and not ping.get("stream")
    m, sent = meta(h), journal(h, "cache_keepalive")
    assert m["model_calls"] == 2 and m["cache_keepalives"] == len(srv.keepalives) == len(sent)
    assert all(e["ok"] and e["hit"] and e["cached_tokens"] == 995 and e["output_tokens"] == 0 for e in sent)
    each = 5 * 1e-5 + 995 * 1e-6
    assert m["cache_keepalive_cost_usd"] == pytest.approx(len(sent) * each, rel=1e-6)
    calls = 2 * (100 * 1e-5 + 850 * 1e-6 + 50 * 1.25e-5 + 40 * 5e-5)
    assert m["cost_usd"] == pytest.approx(calls + len(sent) * each, rel=1e-6)   # the model sees what it really costs
    assert m["cached_tokens"] == 2 * 850 + len(sent) * 995
    assert "ready" in json.dumps(transcript(h))


def test_no_keepalive_for_a_short_command_or_when_turned_off(tmp_path, monkeypatch):
    srv, h = run(tmp_path, monkeypatch, [[tool_use("bash", 1, command="echo quick")], [text("done")]])
    assert srv.keepalives == [] and "cache_keepalives" not in meta(h)
    srv, h = run(tmp_path / "off", monkeypatch, [[tool_use("bash", 1, command="sleep 0.8")], [text("done")]],
                 cache_keepalive_s=0)
    assert srv.keepalives == []


def test_a_prompt_too_short_to_be_cached_is_not_refreshed_and_not_counted_as_a_miss(tmp_path, monkeypatch):
    srv = FakeAnthropic([[tool_use("bash", 1, command="sleep 0.8")], [tool_use("bash", 2, command="sleep 0.8")],
                         [text("done")]],
                        usage={"input_tokens": 900, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0})

    srv.keepalive_usage["cache_read_input_tokens"] = 4000

    def grown(_body):                         # the second request is long enough: from here on there is a cache
        srv.usage = {"input_tokens": 100, "cache_creation_input_tokens": 4000, "cache_read_input_tokens": 0}
        return [tool_use("bash", 2, command="sleep 0.8")]
    srv.script[1] = grown
    try:
        h = claude(tmp_path, srv.url, monkeypatch)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    sent = journal(h, "cache_keepalive")
    assert len(srv.keepalives) == len(sent) >= 1 and all(e["hit"] for e in sent)
    assert all(len(ping["messages"]) == len(srv.requests[1]["messages"]) for ping in srv.keepalives)   # none earlier


def test_a_provider_without_explicit_cache_lifetimes_is_left_alone(tmp_path):
    srv = FakeResponses([[call("bash", 1, command="sleep 0.8")], [say("done")]])
    try:
        h = make_session(tmp_path, srv.url + "/v1", cache_keepalive_s=0.2)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert len(srv.requests) == 2 and not journal(h, "cache_keepalive")


def test_refusal_disables_refresh_without_generating_a_token(tmp_path, monkeypatch):
    srv = FakeAnthropic([[tool_use("bash", n, command="sleep 0.7")] for n in (1, 2)] + [[text("done")]])
    srv.refuse_empty = True
    try:
        h = claude(tmp_path, srv.url, monkeypatch)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert [ping["max_tokens"] for ping in srv.keepalives] == [0]
    assert len(srv.requests) == 3 and all(r["max_tokens"] > 1 for r in srv.requests)
    assert journal(h, "cache_keepalive")[0]["status"] == 400


@pytest.mark.parametrize("read", [0, 510])
def test_a_miss_or_partial_rewrite_stops_refreshing(tmp_path, monkeypatch, read):
    srv = FakeAnthropic([[tool_use("bash", 1, command="sleep 1.6")], [text("done")]])
    srv.keepalive_usage = {"input_tokens": 0, "cache_creation_input_tokens": 1000 - read,
                           "cache_read_input_tokens": read}
    try:
        h = claude(tmp_path, srv.url, monkeypatch)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert len(srv.keepalives) == 1
    assert not journal(h, "cache_keepalive")[0]["hit"]
    assert meta(h)["cache_keepalive_cost_usd"] == pytest.approx((1000 - read) * 1.25e-5 + read * 1e-6)


def test_stop_when_another_read_would_cost_more_than_the_savings(tmp_path, monkeypatch):
    # 900 cached tokens save $0.0018 on a write. One refresh costs $0.001045; a second would lose money.
    prices = {**PRICES, "cache_write": 3e-6}
    srv, h = run(tmp_path, monkeypatch, [[tool_use("bash", 1, command="sleep 1.1")], [text("done")]],
                 pricing_per_token=prices)
    assert len(srv.keepalives) == 1
    assert meta(h)["cache_keepalive_cost_usd"] == pytest.approx(0.001045)


def test_a_failed_keepalive_never_fails_the_command(tmp_path, monkeypatch):
    srv = FakeAnthropic([[tool_use("bash", 1, command="sleep 1.2; echo fine")], [text("done")]])
    srv.keepalive_error = (529, {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}})
    try:
        h = claude(tmp_path, srv.url, monkeypatch)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    failed = journal(h, "cache_keepalive")
    assert len(srv.keepalives) == len(failed) == 1
    assert failed[0]["ok"] is False and failed[0]["status"] == 529
    assert "fine" in json.dumps(transcript(h)) and "cache_keepalives" not in meta(h)


def decline_refresh(srv, signal):
    if signal == "refusal":
        srv.keepalive_error = (200, {"id": "msg_k", "type": "message", "model": "claude-opus-4-5",
                                     "role": "assistant", "content": [], "stop_reason": signal,
                                     "usage": {**srv.keepalive_usage, "output_tokens": 0}})
    else:
        srv.keepalive_error = (403, {"type": "error", "error": {"type": signal, "message": "stopped"}})


@pytest.mark.parametrize("signal, expected", [
    ("misalignment_policy_violation", "stopped_refusal"), ("insufficient_quota", "error"),
    ("refusal", "stopped_refusal"),
])
def test_terminal_refresh_preserves_the_running_receipt_but_stops_the_batch(tmp_path, monkeypatch, signal, expected):
    srv = FakeAnthropic([[tool_use("bash", 1, command="printf first; sleep 1"),
                          tool_use("bash", 2, command="touch unexpected")], [text("unexpected")]])
    decline_refresh(srv, signal)
    try:
        h = claude(tmp_path, srv.url, monkeypatch)
        a = load_runtime(h).Agent(h)
        a.run()
    finally:
        srv.close()
    assert len(srv.keepalives) == len(srv.requests) == 1
    assert meta(h)["status"] == expected and meta(h)["tool_calls"] == 1
    if expected == "stopped_refusal":
        event, = journal(h, "turn_end")
        stop = event["provider_stop"]
        assert stop["phase"] == "cache_refresh" and stop["request_id"] is None
        assert stop["http_status"] == (403 if signal != "refusal" else None)
    assert bool(meta(h).get("conversation_stop")) == (signal == "misalignment_policy_violation")
    assert meta(h).get("cache_keepalives", 0) == int(signal == "refusal")
    assert not (tmp_path / "work/unexpected").exists() and not a.provider.open_calls(transcript(h))
    assert "first" in str(transcript(h)) and "not started" in str(transcript(h))
    assert [e["exit_code"] for e in journal(h, "tool_result")] == [0]


@pytest.mark.parametrize("client", ["terminal", "goal", "headless", "ordinary"])
def test_cancel_after_cache_refresh(tmp_path, monkeypatch, client):
    from rich.console import Console
    from freehand import stops, supervision, ui

    calls = [tool_use("bash", 1, command="sleep 12", background=True, timeout_s=8),
             tool_use("bash", 2, command="sleep 12", timeout_s=8), tool_use("bash", 3, command="touch unexpected")]
    srv = FakeAnthropic([calls])
    h = claude(tmp_path, srv.url, monkeypatch).rename(tmp_path / "20260601-100000-abc123")
    if client != "ordinary":
        decline_refresh(srv, "refusal" if client == "goal" else "content_policy_violation")
    refresh, checkpoints = ui.Agent._refresh_cache, []

    def cancel_after_refresh(self, proc, deadline):
        refresh(self, proc, deadline)
        checkpoints.append((meta(h)["status"], proc.poll()))
        if client == "terminal":
            self.cancel(keep_background=True)  # Esc normally allows the job to wake the model.
        elif client == "goal":
            raise KeyboardInterrupt
        else:
            signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)

    monkeypatch.setattr(ui.Agent, "_refresh_cache", cancel_after_refresh)
    try:
        if client in ("terminal", "goal"):
            agent = ui.Agent(h)
            agent.start()
            goal = "demo" if client == "goal" else None
            try:
                status, _ = agent.submit("test", goal=goal, on_cancel=lambda: ui.stop_reply(agent, "", 0))
            except KeyboardInterrupt:
                pytest.fail("Ctrl-C replaced the refusal")
            if goal:
                assert agent.read_goal()["status"] == "blocked"
        else:
            invocation = supervision.Invocation()
            invocation.session(h.name, resumed=False)
            out = io.StringIO()
            rc, _ = ui.run_headless(h, console=Console(file=io.StringIO()), json_out=out, invocation=invocation)
            assert invocation.finish(rc) == rc == 128 + signal.SIGTERM
            result, = [e for e in map(json.loads, out.getvalue().splitlines()) if e["type"] == "result"]
            status = result["status"]
            reason = "interrupted" if client == "ordinary" else "refusal"
            assert supervision.verified_reason(invocation.record) == reason
        if client == "ordinary":
            assert checkpoints == [("running", None)] and status == meta(h)["status"] == "interrupted"
            assert not journal(h, "turn_end") and not stops.report(h)
        else:
            assert checkpoints == [("stopped_refusal", None)]
            end, = journal(h, "turn_end")
            assert end["status"] == meta(h)["status"] == status == "stopped_refusal"
            assert end["provider_stop"] == meta(h)["provider_stop"] and "phase=cache_refresh" in stops.report(h)
            assert ui.Agent(h).run() == 1
        assert len(srv.requests) == len(srv.keepalives) == 1
    finally:
        srv.close()
    exits = journal(h, "tool_result")
    assert len(exits) == 2 and all(e["stop_requested"] and not e["killed"] for e in exits)
    foreground, = [e for e in exits if not e.get("background_id")]
    results = [b for m in transcript(h) for b in m["content"] if b["type"] == "tool_result"]
    assert [b["tool_use_id"] for b in results] == [c["id"] for c in calls]
    assert f"[exit {foreground['exit_code']}," in results[1]["content"] and "not started" in results[2]["content"]
    assert not (tmp_path / "work/unexpected").exists() and not journal(h, "job_hold")


def test_refresh_refusal_closes_child_admission_while_command_still_running(tmp_path, monkeypatch):
    from repl_driver import wait_until

    gate = "touch running; until test -e release; do sleep .03; done; touch finished"
    srv = FakeAnthropic([[tool_use("bash", 1, command=gate, timeout_s=10)]])
    srv.keepalive_error = (403, {"type": "error", "error": {"type": "content_policy_violation"}})
    h = claude(tmp_path / "sessions", srv.url, monkeypatch)
    work = h.parent / "work"
    mod = load_runtime(h)
    agent = mod.Agent(h)
    worker = threading.Thread(target=agent.run)
    worker.start()
    try:
        wait_until(lambda: agent._cache_stop and (work / "running").exists(), timeout=6, what="declined refresh")
        assert agent._admission.owner and not (work / "finished").exists()
        monkeypatch.setenv(mod._workers.ADMISSION_ENV, agent._admission.link)
        child = mod._workers.Admission(h.parent / "child", {"parent_operation": "a" * 32})
        assert child.closed() and worker.is_alive()
        wait_until(lambda: meta(h)["status"] == "stopped_refusal", timeout=2, what="durable stop before command exits")
        assert not (work / "finished").exists()
    finally:
        (work / "release").touch()
        worker.join(6)
        srv.close()
    assert not worker.is_alive() and (work / "finished").exists()
    assert meta(h)["status"] == "stopped_refusal" and len(srv.requests) == len(srv.keepalives) == 1
    assert [e["exit_code"] for e in journal(h, "tool_result")] == [0]


def test_the_timeout_still_kills_a_command_that_is_being_kept_warm(tmp_path, monkeypatch):
    srv, h = run(tmp_path, monkeypatch, [[tool_use("bash", 1, command="sleep 30", timeout_s=1)], [text("done")]],
                 cache_keepalive_max=1)
    assert "[killed after 1s timeout]" in json.dumps(transcript(h))
    assert len(srv.keepalives) == 1                              # cache_keepalive_max


@pytest.mark.parametrize("age, expected", [(239.9, 1), (301, 0)])
def test_default_interval_counts_generation_time(tmp_path, monkeypatch, age, expected):
    srv = FakeAnthropic([[tool_use("bash", 1, command="sleep 0.6")], [text("done")]])
    try:
        monkeypatch.setenv("FH_ANTHROPIC_KEY", "sk-ant-test")
        h = make_session(tmp_path, srv.url, provider="anthropic", api_key_env="FH_ANTHROPIC_KEY",
                         model="claude-fable-5-2", pricing_per_token=None)
        a = load_runtime(h).Agent(h)

        def age_request(kind, data):
            if kind == "tool_start":
                a._cache_t0 -= age

        a.observer = age_request
        assert a.run() == 0
        assert a.cfg["cache_keepalive_s"] == 240
        assert len(srv.keepalives) == expected
    finally:
        srv.close()


@pytest.mark.parametrize("cfg", [{"model": "unknown-model", "pricing_per_token": None},
                                 {"max_cost_usd": 0.004}, {"max_cost_usd": 0.005}, {"cache_keepalive_max": 0}])
def test_no_refresh_when_price_unknown_or_limit_reached(tmp_path, monkeypatch, cfg):
    srv, h = run(tmp_path, monkeypatch, [[tool_use("bash", 1, command="sleep 0.7")], [text("done")]], **cfg)
    assert not srv.keepalives


@pytest.mark.filterwarnings("ignore:Pydantic serializer warnings.*:UserWarning:pydantic.main")
def test_incomplete_original_charge_disables_refresh_even_without_a_spending_cap(tmp_path, monkeypatch):
    bill = {"input_tokens": "bad", "cache_creation_input_tokens": 50, "cache_read_input_tokens": 850}
    srv = FakeAnthropic([[tool_use("bash", 1, command="sleep 0.7")], [text("done")]], usage=bill)
    try:
        h = claude(tmp_path, srv.url, monkeypatch, cache_keepalive_s=0.15, cache_keepalive_max=1)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert not meta(h)["cost_known"] and not srv.keepalives


@pytest.mark.filterwarnings("ignore:Pydantic serializer warnings.*:UserWarning:pydantic.main")
def test_incomplete_usage_does_not_buy_another_refresh(tmp_path, monkeypatch):
    srv = FakeAnthropic([[tool_use("bash", 1, command="sleep 1")]])
    srv.keepalive_usage["input_tokens"] = "bad"
    try:
        h = claude(tmp_path, srv.url, monkeypatch, max_cost_usd=1, cache_keepalive_s=0.15)
        load_runtime(h).Agent(h).run()
    finally:
        srv.close()
    assert len(srv.keepalives) == 1 and not journal(h, "cache_keepalive")[0]["hit"]
    assert not meta(h)["cost_known"] and meta(h)["status"] == "stopped_max_cost"


def test_stop_refreshing_as_soon_as_cost_limit_reached(tmp_path, monkeypatch):
    srv, h = run(tmp_path, monkeypatch, [[tool_use("bash", 1, command="sleep 1.2")]], max_cost_usd=0.00552)
    assert len(srv.keepalives) == 1
    assert meta(h)["status"] == "stopped_max_cost"


@pytest.mark.parametrize("end", ["timeout", "cancel", "exit"])
def test_stalled_refresh_does_not_hold_up_command(tmp_path, monkeypatch, end):
    cmd = "sleep 0.7" if end == "exit" else "sleep 1.5; echo late"
    # Allow for cold Git Bash startup in the normal-exit case; a stuck refresh still fails the 3s bound.
    timeout = 3 if end == "exit" else 1
    srv = FakeAnthropic([[tool_use("bash", 1, command=cmd, timeout_s=timeout)], [text("done")]])
    h = claude(tmp_path, srv.url, monkeypatch, cache_keepalive_s=0.15)
    mod = load_runtime(h)
    agent = mod.Agent(h)
    disconnected = threading.Event()

    def stall(handler, body):
        if end == "cancel":
            agent.cancel()
        handler.connection.settimeout(5)
        try:
            if not handler.connection.recv(1):
                disconnected.set()
        except ConnectionResetError:
            disconnected.set()
        except TimeoutError:
            pass

    srv.answer_keepalive = stall
    try:
        start = time.monotonic()
        if end == "cancel":
            with pytest.raises(mod.Cancelled):
                agent.run()
        else:
            assert agent.run() == 0
            expected = "killed after 1s timeout" if end == "timeout" else "exit 0"
            assert expected in json.dumps(transcript(h))
        assert time.monotonic() - start < 3
        assert len(srv.keepalives) == 1 and disconnected.wait(1)
    finally:
        srv.close()


def test_user_can_disable_keepalives_for_new_sessions(tmp_path, monkeypatch):
    from freehand import session

    monkeypatch.setenv("FREEHAND_HOME", str(tmp_path))
    settings = {"provider": "anthropic", "cache_keepalive_s": 0, "cache_keepalive_max": 3}
    (tmp_path / "config.json").write_text(json.dumps(settings))
    config = session.new_config(tmp_path, interactive=True)
    assert config["cache_keepalive_s"] == 0 and config["cache_keepalive_max"] == 3
