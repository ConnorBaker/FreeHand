"""Named subagents: NAME.md files with front matter, listed to the model and run as child sessions."""
import json

import pytest

from fakes import completed_worker
from freehand import cli, session, ui


def _agent(root, name, desc="reviews code", body="You review code."):
    root.mkdir(parents=True, exist_ok=True)
    (root / f"{name}.md").write_text(f"---\nname: {name}\ndescription: {desc}\n---\n{body}\n", encoding="utf-8")


def test_agents_listed_in_context_with_project_override(tmp_path, isolated_home):
    _agent(isolated_home / "agents", "bug-hunter", "mine")
    _agent(tmp_path / ".freehand" / "agents", "bug-hunter", "the project's")
    session.set_trust(tmp_path, True)
    found = session.agents(tmp_path)
    assert [(a["name"], a["description"], a["body"]) for a in found] == [
        ("bug-hunter", "the project's", "You review code.")]
    block = session.context_block(tmp_path)
    assert "<agents>" in block and "bug-hunter: the project's" in block and "agent run NAME" in block


def test_untrusted_folder_agents_left_out(tmp_path, isolated_home):
    _agent(tmp_path / ".agents" / "agents", "sneaky")
    assert session.agents(tmp_path, project=False) == []
    assert "<agents>" not in session.context_block(tmp_path, project=False)


def test_no_agent_files_changes_nothing(tmp_path, isolated_home):
    assert "<agents>" not in session.context_block(tmp_path)


def test_agent_run_makes_child_session(tmp_path, isolated_home, monkeypatch, capsys):
    _agent(isolated_home / "agents", "reviewer", body="Be terse.")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FREEHAND_SESSION", "/x/sessions/parent-1")
    seen = {}

    def fake_headless(d, **kw):
        seen["d"] = d
        completed_worker(kw["invocation"])
        return 0, "final answer"
    monkeypatch.setattr(ui, "run_headless", fake_headless)
    monkeypatch.setattr(session, "credentials_problem", lambda cfg: None)
    assert cli.main(["agent", "run", "reviewer", "check", "foo.py"]) == 0
    assert capsys.readouterr().out.strip() == "final answer"
    d = seen["d"]
    task = (d / "task.md").read_text(encoding="utf-8")
    assert "Be terse." in task and task.rstrip().endswith("check foo.py")
    meta = json.loads((d / "session.json").read_text(encoding="utf-8"))
    assert meta["parent_session"] == "parent-1" and meta["agent"] == "reviewer" and meta["id"]


def test_print_with_agent_flag_and_unknown_agent(tmp_path, isolated_home, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert cli.main(["-p", "hi", "--agent", "nope"]) == 2
    assert "No agent named 'nope'" in capsys.readouterr().err
    assert cli.main(["agent", "list"]) == 0
    assert "No agents" in capsys.readouterr().out


@pytest.mark.parametrize("flags", [[], ["-c", "-p", "check"], ["--resume", "a", "-p", "check"]])
def test_agent_only_applies_to_new_headless_sessions(tmp_path, isolated_home, monkeypatch, flags):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as error:
        cli.main(["--agent", "reviewer", *flags])
    assert error.value.code == 2


def test_agent_json_both_forms_and_untrusted_override(tmp_path, isolated_home, monkeypatch):
    _agent(isolated_home / "agents", "reviewer", body="Use global rules.")
    _agent(tmp_path / ".agents" / "agents", "reviewer", body="Ignored local rules.")
    _agent(isolated_home / "agents", "bad name")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(session, "credentials_problem", lambda cfg: None)
    seen = []

    def headless(d, **kwargs):
        text = (d / "task.md").read_text(encoding="utf-8")
        assert kwargs["json_out"] is not None
        assert text.count("Use global rules.") == 1 and "Ignored local rules." not in text
        assert "bad name" not in text and session.info(d)["agent"] == "reviewer"
        seen.append(d)
        completed_worker(kwargs["invocation"])
        return 0, ""

    monkeypatch.setattr(ui, "run_headless", headless)
    assert cli.main(["--json", "agent", "run", "reviewer", "check"]) == 0
    assert cli.main(["--agent", "reviewer", "-p", "check", "--json"]) == 0
    assert len(seen) == 2
