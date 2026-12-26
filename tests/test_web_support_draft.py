"""Local Support drafts on provider stops, with a fake clipboard and no model calls."""
from __future__ import annotations

import json

from browser_ui import click
import test_web_timeline as timeline

page = timeline.page


def begin(page):
    page.eval("drawHistory([]); view.state = {busy:true}; show({type:'user',n:0,text:'Check this'}); "
              "show({type:'model_call',turn:1})")


def end(page, status="stopped_refusal", **fields):
    event = {"type": "turn_end", "status": status, **fields}
    page.eval(f"show({json.dumps(event)})")


def test_refusal_keeps_provider_receipt_separate_and_copies_only_on_request(page):
    begin(page)
    page.eval("setInput('Unsent message'); "
              "window.copies = []; Object.defineProperty(navigator, 'clipboard', "
              "{value:{writeText:async text => copies.push(text)}})")
    summary = "Provider-only detail. See https://example.com/help"
    draft = 'Support\n<img src=x> **literal** https://example.com/plain\n  Second line.\n'
    end(page, summary=summary, support_draft=draft)
    assert page.eval("log.querySelector('.receipt').textContent") == summary
    assert page.eval("log.querySelector('.receipt a').href") == "https://example.com/help"
    assert page.eval("!log.querySelector('.again, .retry-status')")
    assert page.eval("log.querySelector('.support-draft summary').textContent") == "Support draft (local · not sent)"
    assert not page.eval("log.querySelector('.support-draft').open")
    click(page, ".support-draft summary")
    assert page.eval("log.querySelector('.support-draft pre').textContent") == draft
    assert not page.eval("log.querySelector('.support-draft pre').childElementCount")
    assert "Provider-only" not in page.eval("log.querySelector('.support-draft').textContent")
    assert page.eval("$('input').value") == "Unsent message"
    assert page.eval("copies") == []
    click(page, ".support-draft button")
    assert page.eval("copies") == [draft]
    assert page.eval("$('input').value") == "Unsent message"


def test_save_failure_visible_while_closed_and_text_selectable_without_clipboard(page):
    begin(page)
    page.eval("Object.defineProperty(navigator, 'clipboard', "
              "{value:{writeText:async () => {throw Error('denied')}}})")
    end(page, support_draft="Copy reply", support_save_failed=True)
    assert page.eval("log.querySelector('.support-draft summary .save-failed').checkVisibility()")
    click(page, ".support-draft summary")
    click(page, ".support-draft button")
    page.wait_for("$('toasts').textContent.includes('Could not reach the clipboard')")
    page.eval("freehandLanguage('zh')")
    assert "未发送" in page.eval("log.querySelector('.support-draft summary').textContent")
    assert "无法" in page.eval("log.querySelector('.support-draft .save-failed').textContent")
    click(page, ".support-draft pre")
    assert page.eval("getSelection().toString()") == "Copy reply"  # the UI is translated, not the draft


def test_only_refusals_with_a_draft_offer_a_preview(page):
    begin(page)
    for status in ("error", "stopped_usage_limit", "context_full", "interrupted", "replied", "done"):
        end(page, status, support_draft="Unexpected draft", support_save_failed=True)
    end(page, summary="Older refusal")
    end(page, support_draft="")
    assert "Older refusal" in page.eval("log.textContent")
    assert "Unexpected draft" not in page.eval("log.textContent")
    assert page.eval("!log.querySelector('.support-draft')")


def test_real_draft_matches_the_file_and_survives_a_browser_restart(tmp_path, isolated_home, chrome_binary):
    import test_web_e2e as e2e
    import test_web_e2e_more as web
    from fake_providers import _Server
    from fakes import say, send_sse, stream_events
    from freehand import control, export, suggestions

    def respond(h, index, body):
        if not index:
            error = {"code": "content_policy_violation", "message": "private explanation"}
            send_sse(h, [{"type": "response.failed", "response": {"id": "resp_example", "error": error}}])
        else:
            send_sse(h, stream_events({"id": "ok", "status": "completed", "output": [say("New answer.")], "usage": {}}))

    browser = e2e.CDPPage(chrome_binary)
    srv = _Server(respond)
    project = tmp_path / "project"
    project.mkdir()
    httpd, hub = web.serve(project, srv.url, browser)
    try:
        web.send(browser, "private request")
        preview = "log.querySelector('.support-draft pre')?.textContent"
        browser.wait_for(f"{web.IDLE} && {preview}")
        d = hub.controller(browser.eval("view.session")).dir
        draft = d / "support/turn-1.txt"
        saved = draft.read_text(encoding="utf-8").rstrip()
        assert saved == browser.eval(preview) and "resp_example" in saved and "(web)" in saved
        assert "private" not in saved and str(d) not in saved and "support_draft" not in export.export_html(d)
        assert "resp_example" not in export.export_html(d) + suggestions.context(control.history(d))
        assert (d / "log/stops/turn-1.txt").is_file()
        draft.write_text("locally edited", encoding="utf-8")
        browser.eval("window.__beforeReload=1; location.reload()")
        browser.wait_for(f"!window.__beforeReload && typeof view !== 'undefined' && {web.IDLE} && {preview}")
        assert browser.eval(preview) == saved and browser.eval("log.querySelectorAll('.support-draft').length") == 1
        assert len(srv.requests) == 1
        web.send(browser, "different question")
        browser.wait_for(f"{web.IDLE} && log.innerText.includes('New answer.')")
        assert len(srv.requests) == 2 and "resp_example" not in str(srv.requests[1])
        assert "possible false positive" not in str(srv.requests[1]) and not browser.exceptions
        assert draft.read_text(encoding="utf-8") == "locally edited"
    finally:
        browser.close()
        web.stop(httpd, srv)


def test_individual_flag_survives_a_successful_answer_and_reload(tmp_path, isolated_home, chrome_binary):
    import test_web_e2e as e2e
    import test_web_e2e_more as web
    from fake_providers import DeclineOnce

    browser = e2e.CDPPage(chrome_binary)
    srv = DeclineOnce()
    project = tmp_path / "project"
    project.mkdir()
    httpd, hub = web.serve(project, srv.url, browser)
    try:
        web.send(browser, "example")
        for first in (True, False):
            if not first:
                browser.eval("window.__beforeReload=1; location.reload()")
            browser.wait_for(f"!window.__beforeReload && typeof view !== 'undefined' && {web.IDLE} && "
                             "log.innerText.includes('New answer.')")
            d = hub.controller(browser.eval("view.session")).dir
            draft = (d / "support/turn-1-flag-1.txt").read_text(encoding="utf-8").rstrip()
            assert "individual request" in draft and not (d / "support/turn-1.txt").exists()
            assert browser.eval("log.querySelectorAll('.support-draft').length") == 1
            assert browser.eval("log.querySelector('.support-draft pre').textContent") == draft
            assert not browser.eval("log.querySelector('.receipt.err')")
        assert len(srv.requests) == 2 and not browser.exceptions
    finally:
        browser.close()
        web.stop(httpd, srv)
