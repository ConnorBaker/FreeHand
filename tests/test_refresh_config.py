"""Explicit refresh updates the selected snapshot, not the user's defaults or other conversations."""
from __future__ import annotations

import json

import pytest

from fakes import FakeResponses, call, say
from freehand import cli, connections, session, ui
from freehand.runtime import compaction
from freehand.runtime.agent import Agent
from repl_driver import Driver, wait_until


MODEL = "gpt-6.3-astra"
KEY = "openai-responses/" + MODEL


def snapshot(d):
    return json.loads((d / "config.json").read_text())


def update():
    settings = session.read_settings()
    settings.update(model="another", model_options={
        MODEL: {"context_window": 872000, "reasoning_effort": "max", "service_tier": "priority"},
        "another": {"context_window": 500000, "reasoning_effort": "medium"},
    }, compaction={"enabled": True, "model_overrides": {KEY: {"threshold_tokens": 784800, "reserve_tokens": 87200}}})
    session.sync_connection(settings)
    session.write_settings(settings)


@pytest.fixture
def old(tmp_path):
    session.write_settings({"model": MODEL, "context_window": 272000, "reasoning_effort": "high",
                            "compaction": {"enabled": True, "threshold_tokens": 220000}})
    return session.create(tmp_path, interactive=True, overrides={"max_cost_usd": 23, "project_instructions": False})


def test_refresh_only_updates_selected_model_settings(old, tmp_path, isolated_home):
    other = session.create(tmp_path, interactive=True)
    before = (other / "config.json").read_bytes()
    original = snapshot(old)
    agent = Agent(old)
    agent.start()
    agent.items = [agent.provider.user([{"type": "input_text", "text": "previous question"}])]
    agent.meta.update(model_calls=7, last_context_tokens=200000, cost_usd=3.75)
    agent.save_transcript()
    agent.save_meta()
    files = {p: p.read_bytes() for p in old.rglob("*") if p.is_file() and p.name != "config.json"}
    update()
    session.save_setting("bash_timeout_s", 123)
    settings = session.settings_path().read_bytes()
    session.refresh_config(agent)
    saved = snapshot(old)
    assert saved["model"] == MODEL and saved["context_window"] == agent.cfg["context_window"] == 872000
    assert saved["reasoning_effort"] == "max" and saved["service_tier"] == "priority"
    assert compaction.threshold(saved, compaction.settings(saved)) == 784800
    assert saved["model_defaults"]["context_window"] == 272000
    assert session.model_changes(saved, "another")["context_window"] == 500000
    for key in original.keys() - {"context_window", "reasoning_effort", "service_tier", "compaction"}:
        assert saved[key] == original[key]
    assert "bash_timeout_s" not in saved and agent.meta["cost_usd"] == 3.75
    assert all(path.read_bytes() == contents for path, contents in files.items())
    assert (other / "config.json").read_bytes() == before and session.settings_path().read_bytes() == settings
    assert not (isolated_home / "auth.json").exists()


def test_slash_refresh_between_turns_keeps_history_and_explicit_standard(tmp_path):
    srv = FakeResponses([[say("old answer")], [say("new answer")]])
    try:
        session.write_settings({"api_base": srv.url, "model": MODEL, "context_window": 272000,
                                "service_tier": "default"})
        d = session.create(tmp_path, interactive=True)
        drv = Driver(d, tmp_path)
        try:
            drv.turn("first task")
            drv.send("/fast off\r")
            wait_until(lambda: "requested: default" in drv.out)
            update()
            drv.send("/refresh\r")
            wait_until(lambda: "compaction 784,800" in drv.out)
            assert "context 872,000" in drv.out and len(srv.requests) == 1
            assert drv.app.status_payload()["context_window"] == 872000
            assert snapshot(d)["service_tier"] == "priority"
            drv.turn("second task")
        finally:
            drv.quit()
    finally:
        srv.close()
    first, second = srv.requests
    assert first["reasoning"]["effort"] == "high" and second["reasoning"]["effort"] == "max"
    assert second["service_tier"] == "default" and "old answer" in str(second["input"])


def test_headless_refresh_continues_only_the_named_session(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    srv = FakeResponses([[say("first")], [say("other")], [say("unchanged")],
                         [call("bash", 1, command="true")], [say("updated")], [say("after reopening")]])
    try:
        session.write_settings({"api_base": srv.url, "model": MODEL, "context_window": 272000})
        assert cli.main(["-p", "one"]) == 0
        d = session.for_cwd(tmp_path, interactive_only=False)[0]["path"]
        assert cli.main(["-p", "two"]) == 0
        other, = set(session.sessions_dir().iterdir()) - {d}
        update()
        assert cli.main(["--resume", d.name, "-p", "three"]) == 0
        assert snapshot(d)["context_window"] == 272000
        capsys.readouterr()
        assert cli.main(["--resume", d.name, "--refresh-config", "--effort", "high", "--no-fast",
                         "--json", "-p", "four"]) == 0
        output = capsys.readouterr()
        events = [json.loads(line) for line in output.out.splitlines()]
        assert events[0]["id"] == d.name and events[-1]["status"] == "replied"
        assert "872,000" in output.err and snapshot(other)["context_window"] == 272000
        assert cli.main(["--resume", d.name, "-p", "five"]) == 0
    finally:
        srv.close()
    assert srv.requests[2].get("service_tier") is None
    assert "/ 872,000 tokens" in json.dumps(srv.requests[4])
    assert [(r["model"], r["service_tier"], r["reasoning"]["effort"]) for r in srv.requests[3:]] == [
        (MODEL, "default", "high"), (MODEL, "default", "high"), (MODEL, "priority", "max")]


def test_interactive_refresh_fork_keeps_model_override_local(old, monkeypatch):
    update()
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)

    def run(app):
        assert app.dir != old
        for _ in range(2):
            assert app.agent.cfg["model"] == "another" and app.agent.cfg["context_window"] == 500000
            assert app.agent.cfg["service_tier"] == "default"
            assert snapshot(app.dir)["model"] == MODEL and snapshot(app.dir)["context_window"] == 872000
            app.handle("/refresh")
        return 0

    monkeypatch.setattr(ui.Interactive, "run", run)
    assert cli.main(["--resume", old.name, "--refresh-config", "--fork", "--model", "another", "--no-fast"]) == 0
    assert snapshot(old)["context_window"] == 272000


def test_refresh_follows_inactive_profile_and_removes_obsolete_settings(tmp_path):
    settings = connections.materialize({"model": MODEL, "service_tier": "priority",
                                        "model_options": {MODEL: {"max_output_tokens": 999}}})
    session.write_settings(settings)
    d = session.create(tmp_path, interactive=True)
    settings["connections"]["other"] = {"name": "Other", "config": {"context_window": 1234, "model": MODEL}}
    connections.activate(settings, "other")
    settings["connections"]["current"]["config"] = {"model": MODEL, "context_window": 4321}
    session.write_settings(settings)
    agent = Agent(d)
    agent.start()
    session.refresh_config(agent)
    for cfg in (agent.cfg, snapshot(d)):
        assert cfg["context_window"] == 4321 and cfg["connection_id"] == "current"
        assert not cfg.get("service_tier") and not cfg.get("model_options") and not cfg.get("max_output_tokens")
    assert session.read_settings() == settings


@pytest.mark.parametrize("changes", [{"auth": "chatgpt"}, {"api_base": "https://other.invalid/v1"},
                                     {"api_key_env": "OTHER"}, {"provider": "anthropic"},
                                     {"active_connection": "other"}, {"model_options": {MODEL: {"workdir": "/"}}},
                                     {"model_options": {MODEL: {"context_window": -1}}}])
def test_refresh_rejects_unrelated_or_invalid_profile(old, changes):
    session.write_settings({**session.read_settings(), **changes})
    agent = Agent(old)
    agent.start()
    before, live = (old / "config.json").read_bytes(), agent.cfg.copy()
    with pytest.raises(session.SettingsError):
        session.refresh_config(agent)
    assert (old / "config.json").read_bytes() == before and agent.cfg == live


def test_refresh_refuses_busy_and_failed_writes(old, monkeypatch, capsys):
    update()
    agent = Agent(old)
    agent.start()
    before = (old / "config.json").read_bytes()
    with agent._session_lock():
        args = ["--resume", old.name, "--refresh-config"]
        assert cli.main([*args, "--json", "-p", "do not send"]) == 2
        start, end = map(json.loads, capsys.readouterr().out.splitlines())
        assert end["error_code"] == "session_busy" and end["invocation"] == start["invocation"]
        assert "usage" not in end and "run_usage" not in end and not (old / "transcript.json").exists()
        monkeypatch.setattr("sys.stdin.isatty", lambda: True)
        assert cli.main(args) == 2 and "working" in capsys.readouterr().err
        with pytest.raises(session.SessionBusy, match="working"):
            session.refresh_config(agent)

    def fail(path, data):
        raise OSError("disk full")

    monkeypatch.setattr(session, "_atomic_write_json", fail)
    with pytest.raises(session.SettingsError, match="disk full"):
        session.refresh_config(agent)
    assert agent.cfg["context_window"] == 272000 and (old / "config.json").read_bytes() == before


def test_refresh_requires_a_session(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    for flags in ([], ["--resume", "bad", "sessions"]):
        with pytest.raises(SystemExit) as exc:
            cli.main(["--refresh-config", *flags])
        assert exc.value.code == 2
    for flags in (["--resume", "missing"], ["-c"], ["-c", "-p", "hello"]):
        assert cli.main(["--refresh-config", *flags]) == 2
    assert not session.sessions_dir().exists()


def test_refresh_refuses_a_concurrent_model_change_even_under_a_run_override(old, tmp_path):
    update()
    app = ui.Interactive(old, tmp_path, overrides={"model": "another"})
    session.apply_run_overrides(app.agent.cfg, app.run_overrides)
    changed = {**snapshot(old), "model": "third"}
    session._atomic_write_json(old / "config.json", changed)
    app.handle("/refresh")
    assert snapshot(old) == changed
    assert app.agent.cfg["model"] == "another" and app.agent.cfg["context_window"] == 272000


@pytest.mark.parametrize("route", [{"api_base": "http://local-models:11434/v1"},
                                   {"gateway": {"api_base": "http://local-models:8080/v1"}}])
def test_refresh_keeps_cli_routes_without_requiring_a_workdir(tmp_path, route):
    session.write_settings({**route, "model": "claude-example", "context_window": 50000})
    d = session.create(tmp_path, interactive=True)
    original = snapshot(d)
    original.pop("workdir")
    session._atomic_write_json(d / "config.json", original)
    agent = Agent(d)
    agent.start()
    session.save_setting("context_window", 100000)
    session.refresh_config(agent)
    assert "overflow fallback 83,616" in ui.refresh_summary(agent.cfg)
    saved = snapshot(d)
    assert saved["context_window"] == 100000 and "workdir" not in saved
    assert connections.identity(saved) == connections.identity(original)
    assert saved["provider"] == ("anthropic" if "gateway" in route else "openai-responses")


def test_headless_refresh_rejects_malformed_inactive_connection_without_submitting(old, capsys):
    before = (old / "config.json").read_bytes()
    session.write_settings({"active_connection": "new", "connections": {"current": {"config": {"provider": []}}}})
    assert cli.main(["--resume", old.name, "--refresh-config", "--json", "-p", "do not send"]) == 2
    result = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert result["status"] == "error" and "Cannot refresh" in result["summary"]
    assert (old / "config.json").read_bytes() == before
