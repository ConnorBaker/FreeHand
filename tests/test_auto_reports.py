"""Automatic drafts are local artifacts. Diagnostic errors never change the stop or its accounting."""
import io
import json
import os
import stat

import pytest
from rich.console import Console

from fake_providers import _Server
from fakes import FakeResponses, meta, say, send_json
from freehand import control, export, session, stops, supervision, tui, ui
from freehand.runtime import agent, support
from test_stop_reports import client


REFUSED = {**say(""), "content": [{"type": "refusal", "refusal": "private detail"}]}


def test_full_screen_draft_and_paths_reflow_without_corrupting_copied_identifiers(tmp_path):
    identifier = "req_" + "a" * 117

    def reject(h, index, body):
        send_json(h, 400, {"error": {"code": "content_policy_violation"}}, {"x-request-id": identifier})

    server = _Server(reject)
    try:
        a = client(tmp_path, server)
        assert a.submit("private")[0] == "stopped_refusal"
        log = tui.ScreenLog()
        console = Console(file=log, force_terminal=True, width=76, highlight=False, color_system=None)
        reflow = tui.LogConsole(console, log)
        display = ui.Interactive.__new__(ui.Interactive)
        display.dir, display.agent, display.c = a.h, a, console
        display.renderer = ui.Renderer(console, live=True, draw_spinner=False)
        display.stop_notice(live=True)
        for width in (76, 48):
            reflow.reflow(width)
            assert all(len(log.plain(i)) <= width for i in range(len(log.lines)))
            log.sel = ((0, 0), (len(log.lines) - 1, width))
            copied = log.selected()
            assert identifier in copied and str(a.support_path) in copied
            assert a.support_path.read_text(encoding="utf-8").rstrip() in copied
        assert len(server.requests) == 1
    finally:
        server.close()


@pytest.mark.parametrize("nested,broken", [(False, False), (False, True), (True, False)])
def test_headless_diagnostics_do_not_change_machine_results(tmp_path, monkeypatch, nested, broken):
    server = FakeResponses([[REFUSED]])
    try:
        if nested:
            monkeypatch.setenv("FREEHAND_SESSION", str(session.create(tmp_path, interactive=True)))
        else:
            monkeypatch.delenv("FREEHAND_SESSION", raising=False)
        d = session.create(tmp_path, interactive=False, overrides={"api_base": server.url, "auth": "none"})
        (d / "task.md").write_text("private message", encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        console = Console(file=err, highlight=False)
        inv = supervision.Invocation()
        inv.session(d.name, False)
        if broken:
            def fail(*args, **kwargs):
                raise BrokenPipeError("closed stderr")
            monkeypatch.setattr(console, "print", fail)
        rc, _ = ui.run_headless(d, console=console, json_out=out, invocation=inv)
        assert inv.finish(rc) == 1
        result, = [e for e in map(json.loads, out.getvalue().splitlines()) if e["type"] == "result"]
        assert result["status"] == "stopped_refusal" and result["run_usage"]["model_calls"] == 1
        record = json.loads(inv.path.read_bytes())
        assert record["decision"] == "hold" and record["reason"] == "refusal"
        assert "Support draft" not in out.getvalue() and "possible false positive" not in out.getvalue()
        report = d / "support/turn-1.txt"
        assert (str(report) in err.getvalue()) == (not nested and not broken)
        assert "private" not in report.read_text(encoding="utf-8") and len(server.requests) == 1
        assert (d / "log/stops/turn-1.txt").is_file()
    finally:
        server.close()


@pytest.mark.parametrize("failure", ["draft", "local", "existing", "write"])
def test_disk_failure_keeps_refusal_and_reviewable_copy(tmp_path, monkeypatch, failure):
    srv = FakeResponses([[REFUSED], [say("unrelated answer")]])
    try:
        a = client(tmp_path, srv)
        path = a.h / "support/turn-1.txt"
        if failure == "draft":
            path.parent.write_text("occupied")
        elif failure == "local":
            (a.h / "log/stops").write_text("occupied")
        elif failure == "existing":
            path.parent.mkdir()
            path.write_text("user copy")
        else:
            original = support.save

            def fail(root, turn, text, **kwargs):
                if kwargs.get("local"):
                    return original(root, turn, text, **kwargs)
                with monkeypatch.context() as patch:
                    def full(fd):
                        raise OSError("private failure message")
                    patch.setattr(os, "fsync", full)
                    return original(root, turn, text, **kwargs)
            monkeypatch.setattr(support, "save", fail)
        assert a.submit("private request")[0] == "stopped_refusal"
        assert meta(a.h)["status"] == "stopped_refusal" and len(srv.requests) == 1
        assert (stops.snapshot(a) is None) == (failure == "local")
        notice = stops.preview(meta(a.h))
        assert bool(notice.get("support_save_failed")) == (failure != "local")
        text = notice["support_draft"]
        assert "possible false positive" in text and "private" not in text and "[add" not in text
        assert text == stops.report(a.h, support=True)
        event, = [e for e in control.history(a.h) if e["type"] == "turn_end"]
        assert all(event[k] == v for k, v in notice.items())
        if failure == "existing":
            assert path.read_text() == "user copy"
        if failure == "write":
            assert not list(path.parent.iterdir())
        if failure == "local":
            assert path.read_text(encoding="utf-8").rstrip() == text
        other = agent.Agent(a.h)
        assert other.run() == 1 and len(srv.requests) == 1
        assert other.submit("independent question")[0] == "replied"
        assert not stops.preview(meta(a.h)) and "support_save_failed" not in meta(a.h)
        assert len(srv.requests) == 2 and "possible false positive" not in str(srv.requests)
    finally:
        srv.close()


def test_report_directories_are_private_and_do_not_follow_links(tmp_path):
    (tmp_path / "log").mkdir()
    for local in (True, False):
        path = support.save(tmp_path, 1, "report", local=local)
        assert support.existing(tmp_path, 1, local=local) == path
        if os.name != "nt":
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
            assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
        with pytest.raises(FileExistsError):
            support.save(tmp_path, 1, "other", local=local)
        assert path.read_text() == "report\n"
        if os.name != "nt":
            elsewhere = tmp_path / str(local)
            path.parent.rename(elsewhere)
            path.parent.symlink_to(elsewhere, target_is_directory=True)
            assert support.existing(tmp_path, 1, local=local) is None
            with pytest.raises(OSError):
                support.save(tmp_path, 2, "stop", local=local)
            assert [p.name for p in elsewhere.iterdir()] == [path.name]


def test_reopened_conversation_does_not_report_a_new_incident_or_overwrite_a_draft(tmp_path):
    def reject(h, index, body):
        send_json(h, 403, {"error": {"code": agent.CONVERSATION_STOP}}, {"x-request-id": "req_safe"})

    server = _Server(reject)
    try:
        a = client(tmp_path, server)
        assert a.submit("private")[0] == "stopped_refusal"
        first = a.support_path
        assert first and "req_safe" in first.read_text(encoding="utf-8")
        assert stops.snapshot(a)
        first.write_text("local notes")
        assert a.submit("not dispatched")[0] == "stopped_refusal"
        assert a.last_stop is a.support_path is None and stops.snapshot(a) is None
        assert [p for p in first.parent.iterdir()] == [first] and first.read_text() == "local notes"
        assert len(server.requests) == 1 and "local notes" not in str(control.history(a.h))
        assert "req_safe" not in export.export_html(a.h)
    finally:
        server.close()


@pytest.mark.parametrize("end", ["success", "refusal", "interrupted"])
def test_flag_draft_does_not_require_a_terminal_refusal(tmp_path, end):
    from fakes import send_sse, stream_events

    def send(h, index, body):
        message = "Your prompt was flagged as potentially violating our usage policy. private wording"
        error = {"code": "invalid_prompt", "message": message}
        if not index:
            send_json(h, 400, {"error": error}, {"x-request-id": "req_first"})
        elif index == 1:
            send_sse(h, [{"type": "response.failed", "response": {"id": "resp_second", "error": error}}])
        elif end == "refusal":
            send_json(h, 400, {"error": error}, {"x-request-id": "req_final"})
        else:
            send_sse(h, stream_events({"id": "resp_ok", "status": "completed", "output": [say("answer")], "usage": {}}))

    srv = _Server(send)
    try:
        a = client(tmp_path, srv, stream_max_retries=2)
        a._sleep = lambda _: None
        if end == "interrupted":
            def interrupted(_):
                raise agent.Cancelled()
            a._sleep = interrupted
            with pytest.raises(agent.Cancelled):
                a.submit("private submission")
        else:
            status, _ = a.submit("private submission")
            assert status == ("stopped_refusal" if end == "refusal" else "replied")
        folder = a.h / "support"
        flags = sorted(folder.glob("turn-1-flag-*.txt"))
        assert len(flags) == (1 if end == "interrupted" else 2)
        texts = [p.read_text(encoding="utf-8").rstrip() for p in flags]
        assert "req_first" in texts[0] and "HTTP status: 400" in texts[0]
        assert all("private" not in t and " stop |" not in t and "interrupted" not in t for t in texts)
        assert [e["support_draft"] for e in control.history(a.h) if e["type"] == "provider_flag"] == texts
        assert "req_first" not in export.export_html(a.h) + str(srv.requests)
        if end != "interrupted":
            assert "resp_second" in texts[1] and "req_first" not in texts[1] and "HTTP status: 200" in texts[1]
        if end == "refusal":
            assert "req_final" in a.support_path.read_text(encoding="utf-8") and len(list(folder.iterdir())) == 3
        else:
            assert stops.report(a.h) is None and a.last_stop is a.support_path is None
            assert not (folder / "turn-1.txt").exists()
    finally:
        srv.close()


def test_earlier_flag_has_a_terminal_notice_live_and_on_reopen(tmp_path):
    from fake_providers import DeclineOnce
    from repl_driver import Driver

    srv = DeclineOnce()
    try:
        d = client(tmp_path, srv).h
        for first in (True, False):
            drv = Driver(d, tmp_path)
            try:
                if first:
                    drv.turn("example")
                assert "New answer." in drv.out and "Previous request stopped" not in drv.out
                path = d / "support/turn-1-flag-1.txt"
                assert drv.out.count(str(path)) == 1 and path.is_file()
                assert "stopped_refusal" not in drv.out and not (d / "log/stops").exists()
            finally:
                drv.quit()
        assert len(srv.requests) == 2
    finally:
        srv.close()


@pytest.mark.parametrize("nested", [False, True])
def test_worker_prepares_early_flag_without_printing_diagnostics_into_tool_results(tmp_path, monkeypatch, nested):
    from fake_providers import DeclineOnce

    srv = DeclineOnce()
    try:
        if nested:
            monkeypatch.setenv("FREEHAND_SESSION", str(session.create(tmp_path, interactive=True)))
        else:
            monkeypatch.delenv("FREEHAND_SESSION", raising=False)
        d = session.create(tmp_path, interactive=False, overrides={"api_base": srv.url, "auth": "none"})
        (d / "task.md").write_text("example", encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        rc, _ = ui.run_headless(d, console=Console(file=err), json_out=out)
        path = d / "support/turn-1-flag-1.txt"
        assert rc == 0 and path.is_file() and not (d / "support/turn-1.txt").exists()
        assert (str(path) in err.getvalue()) == (not nested)
        assert str(path) not in out.getvalue() and "Subject:" not in out.getvalue() + err.getvalue()
        assert "provider_flag" not in out.getvalue() and json.loads(out.getvalue().splitlines()[-1])["status"] == "done"
    finally:
        srv.close()


def test_failed_flag_save_keeps_reviewable_preview_and_successful_turn(tmp_path):
    from fake_providers import DeclineOnce
    from repl_driver import Driver

    srv = DeclineOnce()
    try:
        d = client(tmp_path, srv).h
        (d / "support").write_text("occupied", encoding="utf-8")
        drv = Driver(d, tmp_path)
        try:
            drv.turn("example")
            event, = [e for e in control.history(d) if e["type"] == "provider_flag"]
            assert event["support_save_failed"] and event["support_draft"] in drv.out
            assert "Could not save" in drv.out and "New answer." in drv.out
            assert "support_save_failed" not in meta(d) and not stops.report(d)
            assert "possible false positive" not in str(srv.requests) and len(srv.requests) == 2
        finally:
            drv.quit()
    finally:
        srv.close()


def test_last_flag_gets_one_terminal_receipt_not_an_extra_flag(tmp_path):
    from fake_providers import DeclineOnce

    srv = DeclineOnce()
    try:
        a = client(tmp_path, srv, retry_budget_s=0)
        assert a.submit("example")[0] == "stopped_refusal" and len(srv.requests) == 1
        assert list((a.h / "support").iterdir()) == [a.h / "support/turn-1.txt"]
        receipt, = [e for e in control.history(a.h) if e.get("support_draft")]
        assert receipt["type"] == "turn_end" and receipt["status"] == "stopped_refusal"
    finally:
        srv.close()
