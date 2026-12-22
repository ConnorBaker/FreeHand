"""Abrupt process death, not just Cancelled: the next client sees only files, never a live Agent."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from fakes import FakeResponses, call, make_session, meta, say, transcript
from freehand.runtime.agent import Agent


CUT = '''
import os, sys
from pathlib import Path
from freehand.runtime.agent import Agent
root, cut = sys.argv[1:]
a = Agent(Path(root))
a.start()
log, save, update = a.journal, a.save_transcript, a.recovery.update

def journal(kind, **fields):
    log(kind, **fields)
    if kind == "tool_result" and cut == "journal":
        os._exit(72)

def checkpoint(*args, **kwargs):
    save(*args, **kwargs)
    if a.recovery.batch and cut == "transcript":
        os._exit(72)

def dispatch(key, **fields):
    update(key, **fields)
    if fields.get("state") == "dispatching" and cut == "dispatch":
        os._exit(72)

a.journal, a.save_transcript, a.recovery.update = journal, checkpoint, dispatch
a.observer = lambda kind, _: os._exit(72) if kind == cut else None
a.submit("start", goal="test")
'''


def crash(h, cut):
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"))
    result = subprocess.run([sys.executable, "-c", CUT, str(h), cut], timeout=15, env=env)
    assert result.returncode == 72


def start(h):
    agent = Agent(h)
    agent.start()
    agent.log_to_stderr = False
    return agent


@pytest.mark.parametrize("cut", ["tool_start", "dispatch", "journal", "tool_end", "transcript"])
def test_hard_exit_does_not_repeat_or_invent_results(tmp_path, cut):
    server = FakeResponses([[say("warm")], [call("bash", 1, command="echo one >> effects; echo evidence"),
                                            call("bash", 2, command="echo two >> effects; echo other")],
                            [say("ordinary")], [say("again")]])
    try:
        h = make_session(tmp_path, server.url)
        start(h).submit("warm")
        crash(h, cut)
        agent = start(h)
        assert len(server.requests) == 2 and agent.read_goal()["tokens_used"] == 151
        assert agent.read_goal()["steps"] == 1 and "Goal paused" in agent.goal_status()
        agent.submit("inspect only")
        start(h).submit("inspect again")
        assert meta(h)["model_calls"] == 4
        for request in server.requests[2:]:
            results = [i["output"] for i in request["input"] if i.get("type") == "function_call_output"]
            assert len(results) == 2
            if cut in ("journal", "tool_end", "transcript"):
                assert results[0].startswith("evidence\n[exit 0")
            else:
                assert ("not started" if cut == "tool_start" else "unknown") in results[0]
            assert ("[exit 0" if cut == "transcript" else "not started") in results[1]
        effects = tmp_path / "work/effects"
        actual = effects.read_text().splitlines() if effects.exists() else []
        assert actual == ([] if cut in ("dispatch", "tool_start") else
                          ["one", "two"] if cut == "transcript" else ["one"])
        assert not agent.provider.open_calls(transcript(h))
    finally:
        server.close()


def test_recovery_respects_an_offline_edit_and_missing_output(tmp_path):
    server = FakeResponses([[call("bash", 1, command="echo proof; exit 15")], [say("ok")]])
    try:
        h = make_session(tmp_path, server.url)
        crash(h, "journal")
        (h / "log/outputs/t001_c1.txt").unlink()
        (h / "transcript.json").write_text(json.dumps([say("edited")]))
        start(h).submit("look")
        assert "edited" in str(server.requests[-1]["input"])
        assert "exit 15; recorded output unavailable" in str(server.requests[-1]["input"])
    finally:
        server.close()
