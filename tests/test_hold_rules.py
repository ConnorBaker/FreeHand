"""Only a snapshot of the user's exact hold_jobs rules may grant time to a running job."""
import json
import os
from types import SimpleNamespace

import pytest

from freehand import hooks, session


def _attach(tmp_path, monkeypatch, jobs):
    monkeypatch.setattr(session, "load_settings", lambda: {"hold_jobs": jobs})
    agent = SimpleNamespace()
    hooks.attach(agent, tmp_path / "session", tmp_path)
    return agent.hold_grace


def test_hold_jobs_only_from_user_settings(tmp_path, monkeypatch):
    project = tmp_path.resolve()
    sid = project / "session"
    sid.mkdir()
    (project / ".freehand").mkdir()
    job = {"workdir": str(project), "command": "local-job", "grace_s": 10}
    config = {"hold_jobs": [job]}
    for directory in (project / ".freehand", sid):
        (directory / "config.json").write_text(json.dumps(config), encoding="utf-8")
    monkeypatch.chdir(project)
    monkeypatch.setenv("FREEHAND_HOLD_JOBS", json.dumps([job]))
    agent = SimpleNamespace(cfg=config)
    hooks.attach(agent, sid, project)
    assert agent.hold_grace(str(project), "local-job") == 0

    session.save_setting("hold_jobs", [dict(job, command="user-job")])
    assert "hold_jobs" not in session.new_config(project, interactive=False)
    assert agent.hold_grace(str(project), "user-job") == 0
    hooks.attach(agent, sid, project)
    assert agent.hold_grace(str(project), "user-job") == 10
    assert agent.hold_grace(str(project), "local-job") == 0
    assert agent.cfg == {"hold_jobs": [job]}


def test_hold_jobs_neither_run_commands_nor_bypass_pre_bash(tmp_path, monkeypatch):
    calls = []

    def fake_hook(command, payload, timeout_s, cwd=None):
        calls.append((command, payload["command"]))
        return 1, "", "blocked"

    monkeypatch.setattr(hooks, "_run_shell_json", fake_hook)
    cwd = str(tmp_path.resolve())
    session.save_setting("hooks", {"pre_bash": ["check"]})
    session.save_setting("hold_jobs", [{"workdir": cwd, "command": "local-job", "grace_s": 30}])
    agent = SimpleNamespace()
    hooks.attach(agent, tmp_path / "session", tmp_path)
    assert agent.hold_grace(cwd, "local-job") == 30
    assert not calls
    assert agent.pre_bash_hook("local-job") == "blocked"
    assert calls == [("check", "local-job")]


def test_hold_jobs_snapshot_exact_command_and_actual_cwd(tmp_path, monkeypatch):
    project = tmp_path.resolve()
    other = project / "other folder"
    other.mkdir()
    command = "  local-job *.dat\n"
    jobs = [{"workdir": str(other), "command": command, "grace_s": 3600},
            {"workdir": str(project), "command": command, "grace_s": 1}]
    match = _attach(project, monkeypatch, jobs)
    jobs[0].update(command="changed", grace_s=2)
    jobs.clear()
    assert match(str(other), command) == 3600
    assert match(str(project), command) == 1
    for variant in ("changed", command.strip(), command.rstrip(), command + "more", command.replace("*", "x")):
        assert match(str(other), variant) == 0
    assert match(str(other) + os.sep, command) == 0
    assert match(str(project.parent), command) == 0


def test_invalid_hold_jobs_fail_closed(tmp_path, monkeypatch):
    cwd = str(tmp_path.resolve())
    job = {"workdir": cwd, "command": "local-job", "grace_s": 10}
    for jobs in (None, job, "local-job", [], [None], [{}], [dict(job, extra=True)], [job, job],
                 [job, dict(job, grace_s=20)], [dict(job, grace_s=None), job], [job, dict(job, extra=True)]):
        assert _attach(tmp_path, monkeypatch, jobs)(cwd, "local-job") == 0, jobs
    match = _attach(tmp_path, monkeypatch, [job, dict(job, command="other"), job])
    assert match(cwd, "local-job") == 0 and match(cwd, "other") == 10
    for grace in (True, False, None, -1, 0, 3601, 10.0, "10", [], {}):
        assert _attach(tmp_path, monkeypatch, [dict(job, grace_s=grace)])(cwd, "local-job") == 0, grace
    for command in ("", " \n\t", "a\0b", None, 10, [], {}):
        assert _attach(tmp_path, monkeypatch, [dict(job, command=command)])(cwd, command) == 0, command


def test_hold_jobs_require_literal_canonical_folder(tmp_path, monkeypatch):
    cwd = str(tmp_path.resolve())
    file = tmp_path / "file"
    file.touch()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("JOB_FOLDER", cwd)
    for path in (".", "~", "$JOB_FOLDER", cwd + os.sep, cwd + os.sep + ".", cwd + "\0", str(file),
                 str(tmp_path / "missing"), None, [], 42):
        match = _attach(tmp_path, monkeypatch, [{"workdir": path, "command": "local-job", "grace_s": 10}])
        assert match(path, "local-job") == match(cwd, "local-job") == 0, path


def test_hold_jobs_reject_directory_aliases_even_after_attach(tmp_path, monkeypatch):
    folder = tmp_path.resolve() / "folder"
    folder.mkdir()
    job = {"workdir": str(folder), "command": "local-job", "grace_s": 10}
    match = _attach(tmp_path, monkeypatch, [job])
    assert match(str(folder), "local-job") == 10
    folder.rmdir()
    try:
        folder.symlink_to(tmp_path, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"Cannot create a directory symlink: {exc}")
    assert match(str(folder), "local-job") == 0
    alias = _attach(tmp_path, monkeypatch, [job])
    assert alias(str(folder), "local-job") == alias(str(tmp_path.resolve()), "local-job") == 0
