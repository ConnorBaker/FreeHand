"""The personal profile is explicit, independent of discovery, and never a package default."""
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

from freehand import cli, connections, session, ui
from freehand.runtime import auth, compaction, providers

ROOT = Path(__file__).resolve().parents[1]
INSTALLER = ROOT / "scripts/install-config.py"
MODEL = "gpt-6.3-astra"
FLASH, NANO = "mistral-5-flash", "mistral-5-nano"
ASTRA_BUDGET = {"threshold_tokens": 784800, "reserve_tokens": 87200, "keep_recent_tokens": 50000}
MISTRAL_BUDGET = {"threshold_tokens": 400000, "reserve_tokens": 65536, "keep_recent_tokens": 150000}


@pytest.fixture
def install(monkeypatch, capsys):
    # Exercise the standalone entry point once below. Keep validation and repeated installs in process.
    with monkeypatch.context() as patch:
        patch.setattr(sys, "path", sys.path.copy())
        main = runpy.run_path(str(INSTALLER))["main"]

    def run(*args, status=0):
        monkeypatch.setattr(sys, "argv", [str(INSTALLER), *args])
        if status:
            with pytest.raises(SystemExit) as stopped:
                main()
            assert stopped.value.code == status
        else:
            main()
        out, err = capsys.readouterr()
        return out + err

    return run


def test_install_config_help_names_the_flake_command(install, isolated_home, capsys):
    with pytest.raises(SystemExit) as stopped:
        install("--help")
    assert stopped.value.code == 0
    assert "usage: install-config " in capsys.readouterr().out
    assert not isolated_home.exists()


def test_preset_requires_no_cache_or_sign_in(install, isolated_home, tmp_path):
    home = isolated_home
    assert "872000" in install("--dry-run")
    assert not home.exists()
    subprocess.run([sys.executable, "-IB", str(INSTALLER)], cwd=tmp_path, check=True, timeout=20)
    for interactive in (True, False):
        cfg = session.new_config(tmp_path, interactive=interactive)
        assert (cfg["model"], cfg["context_window"], cfg["reasoning_effort"]) == (MODEL, 872000, "max")
        assert cfg["service_tier"] == "priority"
        settings = compaction.settings(cfg)
        assert settings == {"enabled": True, **ASTRA_BUDGET}
        assert compaction.threshold(cfg, settings) == 784800
    session.apply_run_overrides(cfg, {"model": "gpt-6.1-sol"})
    assert cfg["context_window"] == 500000 and cfg["reasoning_effort"] == "high" and cfg["service_tier"] is None
    assert compaction.settings(cfg) == {**compaction.DEFAULTS, "enabled": True}
    assert not (home / "models.json").exists() and not (home / "auth.json").exists()
    guidance = (ROOT / "docs/AGENTS.global.md").read_bytes()
    assert (home / "AGENTS.md").read_bytes() == guidance
    assert session.context_block(tmp_path, project=False).count(guidance.decode().strip()) == 1
    roles = session.agents(tmp_path, project=False)
    assert {role["name"] for role in roles} == {"component", "reviewer", "reproducer", "investigator"}
    for role in roles:
        file = f"agents/{role['name']}.md"
        assert role["body"] and role["description"]
        assert (home / file).read_bytes() == (ROOT / "profiles/astra" / file).read_bytes()
    assert "up to date" in install() and not list(home.glob("astra-backup-*"))


def test_login_keeps_the_installed_profile(install, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    install()
    monkeypatch.setattr(auth, "login", lambda *a, **kw: ({"subject": "offline", "plan_usage": True}, True))
    monkeypatch.setattr(cli, "plan_line", lambda: "offline")
    assert cli.main(["login", "--no-browser"]) == 0
    assert cli.main(["agent", "list"]) == 0 and "investigator" in capsys.readouterr().out
    assert "up to date" in install()


def test_merge_preserves_other_models_connections_sessions_and_project_trust(install, isolated_home):
    home = isolated_home
    other = {"name": "other", "config": {"model": "other"}}
    originals = {"projects": {"a": False}, "unrelated": 43, "active_connection": "a",
                 "connections": {"a": {"config": {"model": "old"}, "name": "A"}, "b": other},
                 "model_options": {"other": {"context_window": 4500}, MODEL: {"max_output_tokens": 19000}},
                 "compaction": {"threshold_tokens": 160000,
                                "model_overrides": {"other/model": {"threshold_tokens": 4200}}}}
    (home / "agents").mkdir(parents=True)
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
    assert current["connections"]["a"]["config"] == connections.config_of(current)
    assert current["connections"]["b"] == other
    assert current["model_options"][MODEL]["max_output_tokens"] == 19000
    assert current["model_options"]["other"] == originals["model_options"]["other"]
    assert current["projects"] == originals["projects"] and current["unrelated"] == 43
    assert current["compaction"]["threshold_tokens"] == 160000
    assert current["compaction"]["model_overrides"]["other/model"] == {"threshold_tokens": 4200}
    if os.name != "nt":
        assert (home / "config.json").stat().st_mode & 0o077 == 0
    assert "up to date" in install()


@pytest.mark.parametrize("raw", ['{', '{"model_options": []}', '{"provider": "anthropic"}',
                                 '{"gateway": {"api_base":"http://localhost"}}', '{"active_connection":"lost"}'])
def test_bad_config_or_unrelated_connection_changes_no_files(install, isolated_home, raw):
    isolated_home.mkdir()
    cfg = isolated_home / "config.json"
    cfg.write_text(raw)
    install(status=2)
    assert cfg.read_text() == raw
    assert not (isolated_home / "AGENTS.md").exists() and not list(isolated_home.glob("astra-backup-*"))


@pytest.mark.skipif(os.name == "nt", reason="creating symbolic links may require elevated privileges")
def test_never_writes_through_a_linked_agents_directory(install, isolated_home, tmp_path):
    isolated_home.mkdir()
    (isolated_home / "agents").symlink_to(tmp_path, target_is_directory=True)
    assert "linked path" in install(status=2)
    assert not (tmp_path / "reviewer.md").exists()


@pytest.mark.parametrize("active", [
    {"provider": "anthropic"}, {"api_base": "https://example.invalid/v1"}, {"gateway": {"api_base": "other"}},
    {"model_options": {"other": {"context_window": 8000}}}, {"model_options": {MODEL: {"max_output_tokens": 8000}}},
])
def test_installer_rejects_a_divergent_active_connection(install, isolated_home, active):
    session.write_settings({"active_connection": "a", "connections": {"a": {"name": "A", "config": active}}})
    original = session.settings_path().read_bytes()
    for args in (("--dry-run",), ()):
        assert "connection" in install(*args, status=2)
        assert session.settings_path().read_bytes() == original and not (isolated_home / "AGENTS.md").exists()
        assert not list(isolated_home.glob("astra-backup-*"))


def test_saved_mistral_switch_and_return_to_astra_are_scoped_and_offline(install, isolated_home, tmp_path, monkeypatch):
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
        assert (cfg["context_window"], cfg["reasoning_effort"]) == (1048576, "max")
        assert compaction.settings(cfg) == {"enabled": True, **MISTRAL_BUDGET}
        assert compaction.threshold(cfg, compaction.settings(cfg)) == 400000
    # An explicitly smaller endpoint window still wins over the profile threshold.
    assert compaction.threshold({**cfg, "context_window": 400000}, compaction.settings(cfg)) == 400000 - 65536
    session.set_default_provider(providers.RESPONSES, {"auth": "auto"})
    restored = session.new_config(tmp_path, interactive=True)
    assert restored["connection_id"] == active and restored["model"] == MODEL
    assert restored["context_window"] == 872000 and compaction.settings(restored)["threshold_tokens"] == 784800
    assert restored["service_tier"] == "priority" and restored["api_key_env"] == "OPENAI_API_KEY"
    assert not (isolated_home / "auth.json").exists() and not (isolated_home / "models.json").exists()
    assert "up to date" in install()


def test_merges_an_existing_mistral_connection_without_replacing_its_defaults(install):
    config = {"provider": providers.CHAT, **session.service_settings("mistral", model="custom"),
              "model_options": {FLASH: {"max_output_tokens": 16000}, "custom": {"reasoning_effort": "low"}}}
    profile = {"name": "My existing service", "config": config, "models": ["custom", NANO]}
    session.write_settings({"connections": {"office": profile}})
    install()
    data = session.read_settings()
    assert set(data["connections"]) == {"current", "office"}
    updated = data["connections"]["office"]
    assert updated["name"] == profile["name"] and updated["models"] == ["custom", NANO, FLASH]
    assert updated["config"]["model"] == "custom"
    models = updated["config"]["model_options"]
    assert models[FLASH] == {"max_output_tokens": 16000, "context_window": 1048576, "reasoning_effort": "max"}
    assert models["custom"] == config["model_options"]["custom"]
    assert "up to date" in install()


@pytest.mark.parametrize("conflict", ["occupied", "ambiguous", "full"])
def test_never_repoints_or_guesses_an_existing_connection(install, isolated_home, conflict):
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


def test_one_off_cli_settings_require_an_unambiguous_endpoint_and_key(install, tmp_path):
    install()
    before = session.settings_path().read_bytes()
    route = {"provider": providers.CHAT, **session.service_settings("mistral", model=FLASH)}
    cfg = session.new_config(tmp_path, interactive=False, overrides=route)
    assert cfg["connection_id"] == "mistral" and cfg["reasoning_effort"] == "max" and not cfg.get("service_tier")
    assert compaction.threshold(cfg, compaction.settings(cfg)) == 400000
    low = session.new_config(tmp_path, interactive=True, overrides={**route, "reasoning_effort": "low"})
    assert low["reasoning_effort"] == "low"
    for change in ({"api_base": "https://other.example/v1"}, {"api_key_env": "OTHER_KEY"}, {"api_key_env": None}):
        cfg = session.new_config(tmp_path, interactive=True, overrides={**route, **change})
        assert cfg["connection_id"] == "current" and cfg["reasoning_effort"] == "high"
        assert cfg["api_key_env"] == change.get("api_key_env", "MISTRAL_API_KEY")
    assert session.settings_path().read_bytes() == before
    data = session.read_settings()
    data["connections"]["duplicate"] = data["connections"]["mistral"]
    session.write_settings(data)
    cfg = session.new_config(tmp_path, interactive=True, overrides=route)
    assert cfg["connection_id"] == "current" and cfg["reasoning_effort"] == "high"


def test_fast_is_scoped_and_reversible_even_with_a_cached_short_window(install, isolated_home, tmp_path):
    session.write_settings({"service_tier": "auto"})
    cache = {"models": {MODEL: {"context_window": 272000}}}
    (isolated_home / "models.json").write_text(json.dumps(cache))
    install("--no-fast")
    assert session.new_config(tmp_path, interactive=True)["service_tier"] == "default"
    assert "up to date" in install("--no-fast")
    assert f"model_options.{MODEL}.service_tier = priority" in install("--fast", "--dry-run")
    install("--fast")
    data = session.read_settings()
    assert data["connections"][data["active_connection"]]["config"] == connections.config_of(data)
    assert data["service_tier"] == "auto" and data["model_options"][MODEL]["service_tier"] == "priority"
    cfg = session.new_config(tmp_path, interactive=True)
    assert session.context_window(MODEL) == 272000 and cfg["context_window"] == 872000
    assert compaction.threshold(cfg, compaction.settings(cfg)) == 784800
    session.apply_run_overrides(cfg, {"model": "gpt-6.1-sol"})
    assert cfg["service_tier"] == "auto"
    session.apply_run_overrides(cfg, {"model": MODEL})
    assert cfg["service_tier"] == "priority"
    assert "up to date" in install()
