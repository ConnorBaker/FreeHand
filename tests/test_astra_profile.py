"""The personal profile is explicit, independent of discovery, and never a package default."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from freehand import session
from freehand.runtime import compaction

ROOT = Path(__file__).resolve().parents[1]
MODEL = "gpt-6.3-astra"


def install(*args, status=0):
    p = subprocess.run([sys.executable, "-IB", str(ROOT / "scripts/install-astra-profile.py"), *args],
                       capture_output=True, text=True, timeout=20)
    assert p.returncode == status, p.stderr
    return p.stdout + p.stderr


def test_preset_requires_no_cache_or_sign_in(isolated_home, tmp_path):
    home = isolated_home
    assert "272000" in install("--dry-run")
    assert not home.exists()
    install()
    for interactive in (True, False):
        cfg = session.new_config(tmp_path, interactive=interactive)
        assert (cfg["model"], cfg["context_window"], cfg["reasoning_effort"]) == (MODEL, 272000, "max")
        settings = compaction.settings(cfg)
        assert settings == dict(enabled=True, threshold_tokens=220000, reserve_tokens=32768, keep_recent_tokens=50000)
        assert compaction.threshold(cfg, settings) == 220000
        sol = session.model_changes(cfg, "gpt-6.1-sol")
        assert sol["context_window"] == 500000 and sol["reasoning_effort"] == "high"
    assert not (home / "models.json").exists() and not (home / "auth.json").exists()
    assert (home / "AGENTS.md").read_bytes() == (ROOT / "docs/AGENTS.global.md").read_bytes()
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
    assert current["compaction"]["model_overrides"] == originals["compaction"]["model_overrides"]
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
    assert (cfg["model"], cfg["reasoning_effort"], cfg["context_window"]) == (MODEL, "max", 272000)
    assert "up to date" in install()
