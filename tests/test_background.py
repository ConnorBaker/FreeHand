"""Background Bash uses the same session and model loop, including while the person is typing."""
from __future__ import annotations

import json
import shutil
import sys
import threading

import pytest

from fakes import FakeResponses, call, make_session, say, transcript
from freehand import export, session
from freehand.runtime.agent import Agent, Cancelled
from repl_driver import Driver, wait_until
import test_web_e2e_more as web

page = web.page


def test_background_wakes_after_reply_without_user_or_polling(tmp_path):
    srv = FakeResponses([
        [call("bash", 1, command="until test -f ready; do sleep 0.05; done; echo finished; exit 7", background=True),
         call("bash", 2, command="echo foreground")],
        [say("Waiting")], [say("Received")],
    ])
    h = make_session(tmp_path, srv.url, bash_timeout_s=1)
    agent = Agent(h)
    worker = threading.Thread(target=agent.run)
    worker.start()
    try:
        wait_until(lambda: any(e.get("text") == "Waiting" for e in export.journal(h)), what="first reply")
        assert worker.is_alive()
        assert len(srv.requests) == 2
        outputs = [i["output"] for i in srv.requests[1]["input"] if i.get("type") == "function_call_output"]
        assert "background" in outputs[0] and "foreground" in outputs[1]
        pending = "Managed jobs awaiting results: t001_c1"
        assert pending in json.dumps(srv.requests[1]["input"])
        assert "reply without tools to wait" in json.dumps(srv.requests[0]["tools"])
        (tmp_path / "work" / "ready").touch()
        worker.join(5)
        assert not worker.is_alive()
        assert len(srv.requests) == 3
        # A login shell can emit terminal controls on exit. Check the result message, not the command text.
        results = [i["content"][0]["text"] for i in srv.requests[-1]["input"] if i.get("role") == "user"]
        [last] = [item for item in results if item.startswith("[background bash ")]
        assert "finished" in last.splitlines() and "[exit 7," in last.splitlines()[-1]
        assert agent.meta["finish_summary"] == "Received" and agent.meta["bash_calls"] == 2
        assert pending not in json.dumps(srv.requests[2]["input"]) and pending not in json.dumps(transcript(h))
        assert [e["result"]["exit_code"] for e in export.timeline(h) if e["kind"] == "bash"] == [7, 0]
        assert len([e for e in export.journal(h) if e["kind"] == "user"]) == 0
    finally:
        (tmp_path / "work" / "ready").touch()
        worker.join(5)
        srv.close()


def test_headless_max_turns_stops_background_job_after_reply(tmp_path):
    srv = FakeResponses([[call("bash", 1, command="sleep 30", background=True)], [say("Waiting")]])
    try:
        h = make_session(tmp_path, srv.url, max_turns=2)
        agent = Agent(h)
        assert agent.run() == 0
        assert agent.meta["status"] == "stopped_max_turns"
        assert len(srv.requests) == 2
        [result] = [e for e in export.journal(h) if e["kind"] == "tool_result" and e.get("background_id")]
        assert result["exit_code"] < 0
    finally:
        srv.close()


def test_explicit_background_timeout_wakes_and_runs_hook_once(tmp_path):
    srv = FakeResponses([[call("bash", 1, command="sleep 30", background=True, timeout_s=1)],
                         [say("Waiting")], [say("Timed out")]])
    try:
        h = make_session(tmp_path, srv.url)
        agent = Agent(h)
        agent.start()
        hooks = []
        agent.post_bash_hook = lambda cmd, rc, dur: hooks.append((cmd, rc))
        assert agent.submit("start") == ("replied", "Timed out")
        assert "[killed after 1s timeout]" in json.dumps(srv.requests[-1]["input"])
        assert len(hooks) == 1 and hooks[0][0] == "sleep 30" and hooks[0][1] != 0
    finally:
        srv.close()


def test_background_wait_accepts_user_message_and_cancel(tmp_path):
    srv = FakeResponses([[call("bash", 1, command="sleep 30", background=True)],
                         [say("Waiting")], [say("Still running")], [say("New turn")]])
    h = make_session(tmp_path, srv.url)
    agent = Agent(h)
    agent.start()
    stopped = threading.Event()

    def submit():
        try:
            agent.submit("start")
        except Cancelled:
            stopped.set()

    worker = threading.Thread(target=submit)
    worker.start()
    try:
        wait_until(lambda: any(e.get("text") == "Waiting" for e in export.journal(h)), what="first reply")
        agent.queue_message("status?")
        wait_until(lambda: any(e.get("text") == "Still running" for e in export.journal(h)), what="status reply")
        assert "status?" in json.dumps(srv.requests[-1]["input"])
        agent.cancel()
        worker.join(5)
        assert stopped.is_set()
        assert agent.submit("again") == ("replied", "New turn")
        assert len(srv.requests) == 4
    finally:
        agent.cancel()
        worker.join(5)
        srv.close()


@pytest.mark.parametrize("value", ["false", 1, None])
def test_invalid_background_does_not_start_command(tmp_path, value):
    srv = FakeResponses([[call("bash", 1, command="touch bad", background=value)], [say("Done")]])
    try:
        h = make_session(tmp_path, srv.url)
        assert Agent(h).run() == 0
        assert not (tmp_path / "work" / "bad").exists()
        assert "background must be" in next(i["output"] for i in transcript(h) if "output" in i)
    finally:
        srv.close()


def test_terminal_interrupt_keeps_jobs_and_wakes_for_each_result(tmp_path):
    first = "trap 'echo released > cleanup' EXIT; echo $$ > pid; until test -f ready; do sleep 0.05; done; echo first"
    second = "touch second; sleep 30"
    srv = FakeResponses([
        [call("bash", 1, command=first, background=True),
         call("bash", 2, command="touch waiting; sleep 30")],
        [call("bash", 3, command=second, background=True)], [say("Both running")],
        [say("Second stopped")], [say("First finished")],
    ])
    session.save_setting("api_base", srv.url)
    work = tmp_path / "project"
    work.mkdir()
    driver = Driver(session.create(work, interactive=True), work)
    try:
        driver.send("start\r")
        wait_until(lambda: (work / "waiting").exists() and (work / "pid").exists(), what="foreground wait")
        driver.send("\x1b")
        wait_until(lambda: "Interrupted" in driver.out, timeout=4, what="interrupt receipt")
        assert driver.app.busy and not driver.app.stopping
        assert len(srv.requests) == 1
        driver.send("run another\r")
        wait_until(lambda: "Both running" in driver.out and (work / "second").exists(), what="second command")
        pid = int((work / "pid").read_text())
        assert f"[background started: job ID t001_c1, shell PID {pid}]" in json.dumps(srv.requests[1]["input"])
        driver.send("/ps\r")
        wait_until(lambda: f"t001_c1  PID {pid}" in driver.out and "t002_c1  PID" in driver.out, what="both IDs")
        driver.send("/stop\r/stop t001_c2\r")
        wait_until(lambda: "Usage: /stop" in driver.out and "No running" in driver.out, what="invalid stops")
        assert len(srv.requests) == 3
        driver.send("/stop t002_c1\r")
        wait_until(lambda: "Second stopped" in driver.out, timeout=4, what="second result")
        assert not (work / "cleanup").exists()
        (work / "ready").touch()
        driver.wait_idle(5)
        assert (work / "cleanup").read_text().strip() == "released"
        assert len(srv.requests) == 5
        assert "run another" in json.dumps(srv.requests[1]["input"])
        last = json.dumps(srv.requests[-1]["input"])
        assert last.count("background bash t002_c1 completed") == 1
        assert last.count("background bash t001_c1 completed") == 1
        assert "first\\n[exit 0" in last
        assert "/stop" not in last and "/ps" not in last
        assert "First finished" in driver.out
    finally:
        (work / "ready").touch()
        driver.app.agent.cancel()
        driver.quit()
        srv.close()


def test_terminal_interrupt_wakes_without_another_message(tmp_path):
    srv = FakeResponses([[call("bash", n, command=f"until test -f ready{n}; do sleep 0.05; done; echo job{n}",
                               background=True) for n in (1, 2)],
                         [call("bash", 3, command="touch waiting; sleep 30")],
                         [say("Received one")], [say("Received both")]])
    session.save_setting("api_base", srv.url)
    work = tmp_path / "project"
    work.mkdir()
    driver = Driver(session.create(work, interactive=True), work)
    try:
        driver.send("start\r")
        wait_until(lambda: (work / "waiting").exists(), what="foreground wait")
        driver.send("\x1b")
        wait_until(lambda: "Interrupted" in driver.out, timeout=4, what="interrupt receipt")
        (work / "ready2").touch()
        wait_until(lambda: "Received one" in driver.out, timeout=4, what="automatic wake")
        (work / "ready1").touch()
        driver.wait_idle(5)
        assert len(srv.requests) == 4
        for request, n in zip(srv.requests[2:], (2, 1)):
            assert f"job{n}\\n[exit 0" in json.dumps(request["input"])
        assert "Received both" in driver.out
    finally:
        for n in (1, 2):
            (work / f"ready{n}").touch()
        driver.app.agent.cancel()
        driver.quit()
        srv.close()


@pytest.mark.skipif(sys.platform != "linux" or not shutil.which("timeout"), reason="Linux process groups")
def test_stop_reaches_timeout_in_its_own_process_group(tmp_path):
    srv = FakeResponses([])
    work = tmp_path / "work"
    agent = Agent(make_session(tmp_path, srv.url))
    agent.start()
    try:
        cmd = ("trap 'touch released' EXIT; timeout 10 bash -c 'trap \"touch stopped; exit\" TERM; "
               "touch started; sleep 15'; echo done")
        agent.tool_bash({"command": cmd, "background": True}, 1)
        wait_until(lambda: (work / "started").exists(), what="nested command")
        [(key, pid, command)] = agent.background_jobs()
        assert command == cmd and not agent.stop_background(str(pid))
        assert agent.stop_background(key)
        wait_until(lambda: (work / "stopped").exists() and (work / "released").exists(), timeout=3, what="cleanup")
        wait_until(lambda: not agent.background_jobs(), timeout=3, what="stopped job")
        assert not agent.stop_background(key)
    finally:
        srv.close()


def test_terminal_wait_gives_way_to_model_activity(tmp_path):
    srv = FakeResponses([[call("bash", 1, command="until test -f ready; do sleep 0.05; done", background=True)],
                         [say("Started")], [say("Still running")], [say("Finished")]])
    session.save_setting("api_base", srv.url)
    work = tmp_path / "project"
    work.mkdir()
    driver = Driver(session.create(work, interactive=True), work)
    waiting = "Waiting for background commands"
    statuses = []

    def observe(kind, data):
        driver.app.observe(kind, data)
        status = driver.app.renderer.doing()
        if not statuses or statuses[-1] != status:
            statuses.append(status)

    try:
        driver.app.agent.observer = observe
        driver.send("start\r")
        wait_until(lambda: waiting in statuses, timeout=4, what="background wait")
        driver.send("status?\r")
        wait_until(lambda: statuses.count(waiting) == 2, timeout=4, what="back to waiting")
        assert statuses[-4:] == [waiting, "Thinking", "Writing", waiting]
        (work / "ready").touch()
        driver.wait_idle(5)
        assert statuses[-2:] == ["Thinking", "Writing"]
        assert "Finished" in driver.out
    finally:
        (work / "ready").touch()
        driver.app.agent.cancel()
        driver.wait_idle(5)
        driver.quit()
        srv.close()


def test_terminal_timer_outlives_the_foreground_timeout(tmp_path):
    srv = FakeResponses([[call("bash", 1, command="sleep 1.2", background=True)],
                         [say("Timer started.")], [say("Timer finished.")]])
    try:
        session.save_setting("api_base", srv.url)
        session.save_setting("bash_timeout_s", 1)
        work = tmp_path / "project"
        work.mkdir()
        driver = Driver(session.create(work, interactive=True), work)
        try:
            driver.turn("Set a timer")
            assert "Timer started." in driver.out and "Timer finished." in driver.out
            assert "[exit 0," in json.dumps(srv.requests[2]["input"])
        finally:
            driver.quit()
    finally:
        srv.close()


def test_browser_wakes_for_both_commands_in_completion_order(tmp_path, page):
    from browser_ui import review_screenshots

    model = FakeResponses([
        [call("bash", n, command=f"until test -f ready{n}; do sleep 0.05; done; echo result-{n}",
              description=f"Wait for job {n}", background=True, timeout_s=20) for n in (1, 2)],
        [say("Both jobs started.")], [say("Second job completed.")], [say("Both jobs completed.")],
    ])
    work = tmp_path / "project"
    work.mkdir()
    httpd, _ = web.serve(work, model.url, page)
    try:
        web.send(page, "Run two jobs")
        page.wait_for("log.innerText.includes('Both jobs started.')")
        review_screenshots(page, "background-wait")
        (work / "ready2").touch()
        page.wait_for("log.innerText.includes('Second job completed.')")
        (work / "ready1").touch()
        page.wait_for("log.innerText.includes('Both jobs completed.') && !view.state.busy")
        assert len(model.requests) == 4
        for request, n in zip(model.requests[2:], (2, 1)):
            assert f"result-{n}\\n[exit 0" in json.dumps(request["input"])
        assert page.eval("log.querySelectorAll('.you').length") == 1
        assert not page.exceptions
        review_screenshots(page, "background-done")
    finally:
        (work / "ready1").touch()
        (work / "ready2").touch()
        web.stop(httpd, model)


@pytest.mark.parametrize("early", [False, True], ids=["milestone", "premature-completion"])
def test_goal_waits_for_unseen_results_without_extra_model_calls(tmp_path, early):
    milestone = call("update_goal", 3, status="complete", reason="Too soon") if early else say("Waiting for it")
    srv = FakeResponses([[call("create_goal", 1, objective="Verify failure handling")],
                         [call("bash", 2, command="until test -f ready; do sleep .05; done; exit 17",
                               background=True, timeout_s=15)], [milestone],
                         [call("update_goal", 4, status="complete", reason="Observed exit 17")], [say("Verified")]])
    agent = Agent(make_session(tmp_path, srv.url))
    agent.start()
    waiting = threading.Event()
    answer = []

    def observe(kind, data):
        if kind == "background_wait":
            waiting.set()

    def submit():
        answer.append(agent.submit("verify", goal="--derive --steps 5 verify"))

    agent.observer = observe
    worker = threading.Thread(target=submit)
    worker.start()
    try:
        assert waiting.wait(5) and worker.is_alive() and len(srv.requests) == 3
        assert agent.read_goal()["status"] == "active"
        (tmp_path / "work" / "ready").touch()
        worker.join(5)
        assert answer == [("replied", "Verified")] and len(srv.requests) == 5
        wake = json.dumps(srv.requests[3]["input"])
        assert wake.count("background bash t002_c1 completed") == 1 and "[exit 17," in wake
        assert ("Inspect pending background results" in wake) == early
        assert "goal turn 2" not in wake
        assert agent.read_goal()["status"] == "complete" and agent.read_goal()["steps"] == 5
        assert not agent.background_jobs() and not agent.provider.open_calls(agent.items)
    finally:
        agent.cancel()
        worker.join(5)
        srv.close()


def test_goal_pause_cancels_wait_and_cannot_wake_or_leak_into_next_turn(tmp_path):
    srv = FakeResponses([[call("bash", 1, command="sleep 30", background=True)], [say("Waiting")],
                         [say("Ordinary answer")], [call("update_goal", 2, status="complete", reason="Checked")],
                         [say("Done")]])
    session.save_setting("api_base", srv.url)
    d = session.create(tmp_path, interactive=True)
    drv = Driver(d, tmp_path)
    try:
        drv.send("/goal verify cancellation\r")
        wait_until(lambda: drv.app.renderer.phase == "background", timeout=5, what="goal waiting")
        drv.send("/goal pause\r")
        drv.wait_idle(5)
        a = drv.app.agent
        assert a.read_goal()["status"] == "paused" and len(srv.requests) == 2
        [result] = [e for e in export.journal(d) if e["kind"] == "tool_result" and e.get("background_id")]
        assert result["exit_code"] < 0 and not a.background_jobs()
        drv.turn("ordinary message")
        assert a.read_goal()["status"] == "paused" and len(srv.requests) == 3
        assert "background bash t001_c1 completed" not in json.dumps(srv.requests[2]["input"])
        drv.turn("/goal resume")
        assert a.read_goal()["status"] == "complete" and len(srv.requests) == 5
    finally:
        drv.app.agent.cancel()
        drv.quit()
        srv.close()


def test_goal_limit_cleans_up_managed_work_before_wait(tmp_path):
    srv = FakeResponses([[call("bash", 1, command="sleep 30", background=True)], [say("Waiting")]])
    try:
        agent = Agent(make_session(tmp_path, srv.url))
        agent.start()
        assert agent.submit("verify", goal="--steps 2 verify")[0] == "stopped_goal_limit"
        assert len(srv.requests) == 2 and not agent.background_jobs() and agent.read_goal()["status"] == "paused"
        [result] = [e for e in export.journal(agent.h) if e["kind"] == "tool_result" and e.get("background_id")]
        assert result["exit_code"] < 0
    finally:
        srv.close()


def hold_provider(decline):
    def refuse(body):
        decline.wait(15)
        return [{**say(""), "content": [{"type": "refusal", "refusal": "declined"}]}]

    return FakeResponses([[call("bash", 1, command="touch running; sleep 20", background=True, timeout_s=25)], refuse])


def test_terminal_hold_keeps_local_controls_active_and_never_wakes_model(tmp_path):
    decline = threading.Event()
    srv = hold_provider(decline)
    session.save_setting("api_base", srv.url)
    d = session.create(tmp_path, interactive=True)
    driver = Driver(d, tmp_path)
    try:
        driver.send("start\r")
        wait_until(lambda: (tmp_path / "running").exists() and len(srv.requests) == 2, what="live job")
        driver.send("/ps keep t001_c1 12\r")
        wait_until(lambda: "may finish" in driver.out, what="local opt-in")
        decline.set()
        wait_until(lambda: "Waiting only for" in driver.out, what="hold notice")
        assert driver.app.busy
        driver.send("/stop t001_c1\r")
        driver.wait_idle(6)
        assert not driver.app.busy and len(srv.requests) == 2
        assert driver.app.agent.meta["status"] == "stopped_refusal"
        assert "stop requested" in driver.app.agent.job_command("/ps", "")
        assert "/ps keep" not in json.dumps(transcript(d))
    finally:
        decline.set()
        driver.app.agent.cancel()
        driver.quit()
        srv.close()


def test_browser_hold_is_visible_stoppable_and_local(tmp_path, page):
    decline = threading.Event()
    srv = hold_provider(decline)
    httpd, hub = web.serve(tmp_path, srv.url, page)
    try:
        web.send(page, "start")
        wait_until(lambda: (tmp_path / "running").exists() and len(srv.requests) == 2, what="live job")
        web.send(page, "/ps keep t001_c1 12")
        page.wait_for("$('notice').textContent.includes('may finish') && !view.sending")
        decline.set()
        page.wait_for("log.textContent.includes('Waiting only for') && view.state.busy")
        page.eval("window.__beforeReload = 1; location.reload()")
        page.wait_for("!window.__beforeReload && typeof view !== 'undefined' && view.state?.busy && "
                      "Boolean(view.stream) && log.innerText.includes('Waiting only for t001_c1')", timeout=6)
        assert not page.eval("Boolean(log.querySelector('.receipt.err'))")
        web.send(page, "/stop t001_c1")
        page.wait_for("!view.state.busy && !view.sending && "
                      "log.querySelector('.receipt.err')?.innerText.includes('provider declined')")
        assert page.eval("log.querySelectorAll('.receipt.err').length") == 1
        assert hub.controller(page.eval("view.session")).agent.meta["status"] == "stopped_refusal"
        web.send(page, "/ps")
        page.wait_for("$('notice').textContent.includes('stop requested') && !view.sending")
        assert not page.exceptions and len(srv.requests) == 2
    finally:
        decline.set()
        web.stop(httpd, srv)
