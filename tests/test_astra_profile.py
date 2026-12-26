"""The personal profile is explicit, independent of discovery, and never a package default."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from freehand import connections, session, ui
from freehand.runtime import compaction, providers
from freehand.runtime.agent import Agent

ROOT = Path(__file__).resolve().parents[1]
MODEL = "gpt-6.3-astra"
FLASH, NANO = "mistral-5-flash", "mistral-5-nano"
OLD_BUDGET = {"threshold_tokens": 220000, "reserve_tokens": 32768, "keep_recent_tokens": 50000}
ASTRA_BUDGET = {"threshold_tokens": 784800, "reserve_tokens": 87200, "keep_recent_tokens": 50000}
ASTRA_OPTIONS = {"context_window": 872000, "reasoning_effort": "max", "service_tier": "priority"}
MISTRAL_BUDGET = {"threshold_tokens": 400000, "reserve_tokens": 65536, "keep_recent_tokens": 150000}


def install(*args, status=0):
    p = subprocess.run([sys.executable, "-IB", str(ROOT / "scripts/install-astra-profile.py"), *args],
                       capture_output=True, text=True, timeout=20)
    assert p.returncode == status, p.stderr
    return p.stdout + p.stderr


def test_preset_requires_no_cache_or_sign_in(isolated_home, tmp_path):
    home = isolated_home
    assert "872000" in install("--dry-run")
    assert not home.exists()
    install()
    for interactive in (True, False):
        cfg = session.new_config(tmp_path, interactive=interactive)
        assert (cfg["model"], cfg["context_window"], cfg["reasoning_effort"]) == (MODEL, 872000, "max")
        assert cfg["service_tier"] == "priority"
        settings = compaction.settings(cfg)
        assert settings == {"enabled": True, **ASTRA_BUDGET}
        assert compaction.threshold(cfg, settings) == 784800
        sol = session.model_changes(cfg, "gpt-6.1-sol")
        assert sol["context_window"] == 500000 and sol["reasoning_effort"] == "high"
        assert sol["service_tier"] is None
        other = {**cfg, **sol, "model": "gpt-6.1-sol"}
        assert compaction.settings(other) == {**compaction.DEFAULTS, "enabled": True}
        assert compaction.threshold(other, compaction.settings(other)) == 500000 - 16384
    assert not (home / "models.json").exists() and not (home / "auth.json").exists()
    assert (home / "AGENTS.md").read_bytes() == (ROOT / "docs/AGENTS.global.md").read_bytes()
    guidance = (home / "AGENTS.md").read_text(encoding="utf-8").strip()
    assert session.context_block(tmp_path, project=False).count(guidance) == 1
    roles = session.agents(tmp_path, project=False)
    assert {role["name"] for role in roles} == {"component", "reviewer", "reproducer", "investigator"}
    assert all(role["body"] and role["description"] for role in roles)
    assert "up to date" in install() and not list(home.glob("astra-backup-*"))


def test_merge_leaves_other_models_connections_sessions_and_project_trust_intact(isolated_home):
    home = isolated_home
    other = {"name": "other", "config": {"model": "other"}}
    originals = {"projects": {"a": False}, "unrelated": 43, "active_connection": "a",
                 "connections": {"a": {"config": {"model": "old"}, "name": "A"}, "b": other},
                 "model_options": {"other": {"context_window": 4500}, MODEL: {"max_output_tokens": 19000}},
                 "compaction": {"model_overrides": {"other/model": {"threshold_tokens": 4200}}}}
    home.mkdir()
    (home / "agents").mkdir()
    (home / "agents/reviewer.md").write_bytes(b"local version")
    (home / "sessions").mkdir()
    (home / "sessions/test").write_bytes(b"untouched")
    old = json.dumps(originals).encode()
    (home / "config.json").write_bytes(old)
    assert "Replace" in install("--dry-run") and not list(home.glob("astra-backup-*"))
    assert (home / "config.json").read_bytes() == old
    install()
    backup, = home.glob("astra-backup-*")
    assert (backup / "agents/reviewer.md").read_bytes() == b"local version"
    assert (backup / "config.json").read_bytes() == old
    assert (home / "sessions/test").read_bytes() == b"untouched"
    current = session.read_settings()
    assert current["connections"]["a"]["config"]["model_options"] == current["model_options"]
    assert current["connections"]["b"] == other
    assert current["model_options"][MODEL]["max_output_tokens"] == 19000
    assert current["model_options"]["other"] == originals["model_options"]["other"]
    assert current["projects"] == originals["projects"] and current["unrelated"] == 43
    assert current["compaction"]["model_overrides"]["other/model"] == {"threshold_tokens": 4200}
    if os.name != "nt":
        assert (home / "config.json").stat().st_mode & 0o077 == 0
    assert "up to date" in install()


@pytest.mark.parametrize("raw", ['{', '{"model_options": []}', '{"provider": "anthropic"}',
                                 '{"gateway": {"api_base":"http://localhost"}}', '{"active_connection":"lost"}'])
def test_bad_config_or_unrelated_connection_changes_no_files(isolated_home, raw):
    home = isolated_home
    home.mkdir()
    (home / "config.json").write_text(raw)
    install(status=2)
    assert (home / "config.json").read_text() == raw
    assert not (home / "AGENTS.md").exists() and not list(home.glob("astra-backup-*"))


@pytest.mark.skipif(os.name == "nt", reason="creating symbolic links may require elevated privileges")
def test_never_writes_through_a_linked_agents_directory(isolated_home, tmp_path):
    isolated_home.mkdir()
    (isolated_home / "agents").symlink_to(tmp_path, target_is_directory=True)
    assert "linked path" in install(status=2)
    assert not (tmp_path / "reviewer.md").exists()


@pytest.mark.parametrize("active", [
    {"provider": "anthropic"}, {"api_base": "https://example.invalid/v1"}, {"gateway": {"api_base": "other"}},
    {"model_options": {"other": {"context_window": 8000}}},
    {"model_options": {MODEL: {"max_output_tokens": 8000}}},
])
def test_installer_does_not_discard_settings_in_a_divergent_active_connection(isolated_home, active):
    isolated_home.mkdir()
    cfg = isolated_home / "config.json"
    original = json.dumps({"active_connection": "a", "connections": {"a": {"name": "A", "config": active}}})
    cfg.write_text(original)
    for args in (("--dry-run",), ()):
        assert "connection" in install(*args, status=2)
        assert cfg.read_text() == original and not (isolated_home / "AGENTS.md").exists()
        assert not list(isolated_home.glob("astra-backup-*"))


def test_profile_then_remote_login_keeps_astra_defaults(isolated_home, tmp_path, monkeypatch, capsys):
    from freehand import cli
    from freehand.runtime import auth

    install()
    captured = {}

    def sign_in(store, **kwargs):
        captured.update(kwargs)
        return {"subject": "offline", "plan_usage": True}, True

    monkeypatch.setattr(auth, "login", sign_in)
    monkeypatch.setattr(cli, "plan_line", lambda: "offline")
    monkeypatch.setenv("SSH_CONNECTION", "10.0.0.2 50000 10.0.0.3 22")
    assert cli.main(["login", "--no-browser"]) == 0
    assert "ssh -L 1455:127.0.0.1:1455" in capsys.readouterr().err and callable(captured["open_browser"])
    assert cli.main(["agent", "list"]) == 0 and "investigator" in capsys.readouterr().out
    cfg = session.new_config(tmp_path, interactive=True)
    assert (cfg["model"], cfg["reasoning_effort"], cfg["context_window"]) == (MODEL, "max", 872000)
    assert "up to date" in install()


def test_upgrade_removes_only_the_old_profile_budget_and_backs_up_once(isolated_home):
    original = {"model": MODEL, "model_options": {MODEL: {"context_window": 272000, "reasoning_effort": "max"}},
                "compaction": {"enabled": True, **OLD_BUDGET,
                               "model_overrides": {"openai-chat/custom": {"threshold_tokens": 8000}}}}
    session.write_settings(original)
    before = session.settings_path().read_bytes()
    preview = install("--dry-run")
    assert "220000" in preview and "400000" in preview and "mistral-5-flash" in preview
    assert session.settings_path().read_bytes() == before
    install()
    data = session.read_settings()
    assert data["model"] == MODEL and data["model_options"] == {MODEL: ASTRA_OPTIONS}
    assert set(data["compaction"]) == {"enabled", "model_overrides"}
    overrides = data["compaction"]["model_overrides"]
    assert overrides["openai-responses/" + MODEL] == ASTRA_BUDGET
    assert overrides["openai-chat/custom"] == {"threshold_tokens": 8000}
    assert overrides["openai-chat/" + FLASH] == MISTRAL_BUDGET
    assert "up to date" in install()
    backup, = isolated_home.glob("astra-backup-*")
    assert (backup / "config.json").read_bytes() == before


def test_upgrade_to_vibe_settings_changes_only_mistral_defaults(isolated_home):
    install()
    previous = session.read_settings()
    budgets = previous["compaction"]["model_overrides"]
    options = previous["connections"]["mistral"]["config"]["model_options"]
    for model in providers.MISTRAL_5:
        budgets["openai-chat/" + model]["threshold_tokens"] = 900000
        options[model]["reasoning_effort"] = "max"
    session.write_settings(previous)
    before = session.settings_path().read_bytes()
    preview = install("--dry-run")
    assert preview.count(".threshold_tokens = 400000") == len(providers.MISTRAL_5)
    assert preview.count(".reasoning_effort = high") == len(providers.MISTRAL_5)
    assert session.settings_path().read_bytes() == before
    install()
    for model in providers.MISTRAL_5:
        budgets["openai-chat/" + model]["threshold_tokens"] = 400000
        options[model]["reasoning_effort"] = "high"
    assert session.read_settings() == previous
    assert "up to date" in install()
    backup, = isolated_home.glob("astra-backup-*")
    assert (backup / "config.json").read_bytes() == before


def test_matching_numbers_alone_do_not_identify_the_legacy_profile(isolated_home):
    session.write_settings({"compaction": {"enabled": True, **OLD_BUDGET}})
    install()
    assert "up to date" in install()
    fallback = session.read_settings()["compaction"]
    assert all(fallback[k] == v for k, v in OLD_BUDGET.items())


def test_saved_mistral_switch_and_return_to_astra_are_scoped_and_offline(isolated_home, tmp_path, monkeypatch):
    install()
    data = session.read_settings()
    active = data["active_connection"]
    assert data["connections"][active]["config"] == connections.config_of(data)
    assert set(data["model_options"]) == {MODEL}
    monkeypatch.setattr(ui, "_fetch_models", lambda cfg: pytest.fail("saved picker contacted provider"))
    picker = connections.picker_config("mistral", tmp_path)
    assert ui.models_reply(picker)["models"] == [FLASH, NANO]
    assert session.read_settings() == data
    session.set_default_provider(providers.CHAT, session.service_settings("mistral"))
    assert session.read_settings()["active_connection"] == "mistral"
    cfg = session.new_config(tmp_path, interactive=True)
    assert cfg["model"] == FLASH and cfg["api_key_env"] == "MISTRAL_API_KEY" and cfg["auth"] == "api_key"
    assert cfg["api_base"] == "https://api.mistral.ai/v1" and MODEL not in cfg["model_options"]
    for model in providers.MISTRAL_5:
        session.apply_run_overrides(cfg, {"model": model})
        assert (cfg["context_window"], cfg["reasoning_effort"]) == (1048576, "high")
        assert session.model_efforts(cfg) == ["low", "high", "max"]
        metadata = session.model_metadata(model)
        assert metadata["max_output_tokens"] == 256000 and set(metadata["input_modalities"]) == {"image", "text"}
        assert compaction.settings(cfg) == {"enabled": True, **MISTRAL_BUDGET}
        assert compaction.threshold(cfg, compaction.settings(cfg)) == 400000
    # An explicitly smaller endpoint window still wins over the profile threshold.
    assert compaction.threshold({**cfg, "context_window": 400000}, compaction.settings(cfg)) == 400000 - 65536
    session.set_default_provider(providers.RESPONSES, {"auth": "auto"})
    restored = session.new_config(tmp_path, interactive=True)
    assert restored["connection_id"] == active and restored["model"] == MODEL
    assert restored["context_window"] == 872000 and compaction.settings(restored)["threshold_tokens"] == 784800
    assert restored["service_tier"] == "priority"
    assert restored["api_key_env"] == "OPENAI_API_KEY"
    assert not (isolated_home / "auth.json").exists() and not (isolated_home / "models.json").exists()
    assert "up to date" in install()


def test_one_off_mistral_cli_uses_saved_defaults_without_making_it_active(isolated_home, tmp_path):
    install()
    before = session.settings_path().read_bytes()
    for model in providers.MISTRAL_5:
        opts = {"provider": providers.CHAT, **session.service_settings("mistral", model=model)}
        cfg = session.new_config(tmp_path, interactive=False, overrides=opts)
        assert cfg["connection_id"] == "mistral"
        assert cfg["reasoning_effort"] == "high" and cfg["context_window"] == 1048576
        assert compaction.threshold(cfg, compaction.settings(cfg)) == 400000
        low = session.new_config(tmp_path, interactive=True, overrides={**opts, "reasoning_effort": "low"})
        assert low["reasoning_effort"] == "low"
    assert session.settings_path().read_bytes() == before
    assert session.new_config(tmp_path, interactive=False)["model"] == MODEL


def test_upgrade_respects_custom_budgets_and_merges_an_existing_mistral_connection(isolated_home):
    config = {"provider": providers.CHAT, **session.service_settings("mistral"),
              "model_options": {FLASH: {"max_output_tokens": 16000}, "custom": {"reasoning_effort": "low"}}}
    profile = {"name": "My existing service", "config": config, "models": ["custom", NANO]}
    custom = {**OLD_BUDGET, "threshold_tokens": 160000}
    session.write_settings({"connections": {"office": profile}, "compaction": {"enabled": True, **custom}})
    install()
    data = session.read_settings()
    assert set(data["connections"]) == {"current", "office"}
    assert all(data["compaction"][k] == v for k, v in custom.items())
    updated = data["connections"]["office"]
    assert updated["name"] == profile["name"] and updated["models"] == ["custom", NANO, FLASH]
    assert updated["config"]["model"] == config["model"]
    models = updated["config"]["model_options"]
    assert models[FLASH] == {"max_output_tokens": 16000, "context_window": 1048576, "reasoning_effort": "high"}
    assert models["custom"] == config["model_options"]["custom"]
    assert "up to date" in install()


@pytest.mark.parametrize("conflict", ["occupied", "ambiguous", "full"])
def test_never_repoints_or_guesses_an_existing_connection(isolated_home, conflict):
    config = {"provider": providers.CHAT, **session.service_settings("mistral")}
    if conflict == "occupied":
        saved = {"mistral": {"name": "Other", "config": {**config, "api_base": "https://other.example/v1"}}}
    elif conflict == "ambiguous":
        saved = {key: {"name": key, "config": config} for key in ("one", "two")}
    else:
        saved = {str(i): {"name": str(i), "config": {}} for i in range(99)}
    session.write_settings({"connections": saved})
    before = session.settings_path().read_bytes()
    assert "connection" in install(status=2).lower()
    assert session.settings_path().read_bytes() == before and not list(isolated_home.glob("astra-backup-*"))
    assert not (isolated_home / "AGENTS.md").exists()


def test_cli_does_not_guess_a_key_or_inherit_an_ambiguous_override(isolated_home, tmp_path):
    install()
    route = {"provider": providers.CHAT, **session.service_settings("mistral", model=FLASH)}
    for change in ({"api_base": "https://other.example/v1"}, {"api_key_env": "OTHER_KEY"}, {"api_key_env": None}):
        cfg = session.new_config(tmp_path, interactive=True, overrides={**route, **change})
        assert cfg["connection_id"] == "current" and cfg["reasoning_effort"] == "high"
        assert cfg["api_key_env"] == change.get("api_key_env", "MISTRAL_API_KEY")
    data = session.read_settings()
    data["connections"]["duplicate"] = data["connections"]["mistral"]
    session.write_settings(data)
    cfg = session.new_config(tmp_path, interactive=True, overrides=route)
    assert cfg["connection_id"] == "current" and cfg["reasoning_effort"] == "high"


def test_upgrade_to_extended_astra_and_fast_is_scoped_and_reversible(isolated_home, tmp_path):
    session.write_settings({"service_tier": "auto"})
    install()
    previous = session.read_settings()
    # Plan discovery reports the short default, not the profile's explicit extended window.
    cache = {"models": {MODEL: {"context_window": 272000}}}
    (isolated_home / "models.json").write_text(json.dumps(cache))
    previous["model_options"][MODEL] = {"reasoning_effort": "max", "context_window": 272000}
    previous["compaction"]["model_overrides"]["openai-responses/" + MODEL] = OLD_BUDGET
    session.sync_connection(previous)
    session.write_settings(previous)
    original = session.settings_path().read_bytes()
    saved = session.create(tmp_path, interactive=True)
    preview = install("--dry-run")
    assert f"model_options.{MODEL}.service_tier = priority" in preview
    assert "872000" in preview and "784800" in preview
    assert session.settings_path().read_bytes() == original
    install()
    data = session.read_settings()
    assert data["connections"][data["active_connection"]]["config"] == connections.config_of(data)
    assert data["service_tier"] == "auto" and data["model_options"][MODEL]["service_tier"] == "priority"
    prior = json.loads((saved / "config.json").read_text())
    assert prior["service_tier"] == "auto" and prior["context_window"] == 272000
    assert compaction.settings(prior) == {"enabled": True, **OLD_BUDGET}
    agent = Agent(saved)
    agent.start()
    session.refresh_config(agent)
    for refreshed in (agent.cfg, json.loads((saved / "config.json").read_text())):
        assert refreshed["model_options"][MODEL] == ASTRA_OPTIONS
        assert all(refreshed[key] == value for key, value in ASTRA_OPTIONS.items())
        assert compaction.settings(refreshed) == {"enabled": True, **ASTRA_BUDGET}
    assert any((p / "config.json").read_bytes() == original for p in isolated_home.glob("astra-backup-*"))
    assert "up to date" in install("--fast") and "up to date" in install()
    for interactive in (True, False):
        cfg = session.new_config(tmp_path, interactive=interactive)
        assert cfg["service_tier"] == "priority" and cfg["reasoning_effort"] == "max"
        assert session.context_window(MODEL) == 272000 and cfg["context_window"] == 872000
        assert compaction.threshold(cfg, compaction.settings(cfg)) == 784800
        session.apply_run_overrides(cfg, {"model": "gpt-6.1-sol"})
        assert cfg["service_tier"] == "auto"
        session.apply_run_overrides(cfg, {"model": MODEL})
        assert cfg["service_tier"] == "priority"
    options = {"provider": providers.CHAT, **session.service_settings("mistral", model=FLASH)}
    chat = session.new_config(tmp_path, interactive=False, overrides=options)
    assert chat["model"] == FLASH and not chat.get("service_tier")
    install("--no-fast")
    assert session.new_config(tmp_path, interactive=True)["service_tier"] == "default"
    assert "up to date" in install("--no-fast")
    install()
    assert session.new_config(tmp_path, interactive=True)["service_tier"] == "priority"
