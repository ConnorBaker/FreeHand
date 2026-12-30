"""An independent draft keeps the selected account and model together through its first send."""
from __future__ import annotations

import json

import test_accounts
import test_web_e2e as e2e
import test_workbench as wb
from fakes import FakeResponses, say
from freehand import session, ui
from freehand.runtime import auth, providers
from repl_driver import wait_until
from test_web_workbench import start

accounts = test_accounts.accounts
client = wb.client
chrome_page = e2e.chrome_page


def test_draft_account_and_model_survive_another_default_and_the_first_send(client, accounts, chrome_page, monkeypatch):
    page = chrome_page
    srv = FakeResponses([[say("selected")], [say("rotated")]])
    try:
        monkeypatch.setattr(providers.Responses, "api_base", srv.url)
        monkeypatch.setattr(ui, "_fetch_models", lambda cfg: ["shared", f"model-{session.account_id(cfg)}"])
        session.save_setting("model", "shared")
        store = auth.Store()
        start(page, client, wb.create(client))
        page.eval("newConversation()")
        page.wait_for("!view.session && !$('chatgpt-account').disabled && !$('chatgpt-account').hidden")
        page.eval("$('chatgpt-account').click(); [...document.querySelectorAll('.account-picker button')]"
                  ".find(b => b.textContent.includes('user-2@example.test')).click()")
        page.wait_for("$('chatgpt-account').textContent.includes('user-2@example.test') && !view.modelsLoading")
        chosen = 'model-' + accounts[1]
        assert chosen in page.eval("view.models")
        page.eval(f"chooseModel({json.dumps(chosen)})")
        store.set_default(accounts[2])
        page.eval("loadOverview()")
        assert page.eval("$('chatgpt-account').textContent") == 'user-2@example.test'
        assert page.eval('modelNow()') == chosen
        page.eval("setInput('a message'); send()")
        wait_until(lambda: srv.requests, what='first message')
        assert srv.requests[0]['model'] == chosen
        assert page.eval('view.state.chatgpt_account') == accounts[1]
        assert srv.headers[0]['Authorization'] == 'Bearer fake-2'
        client.wait_idle(page.eval('view.session'))
        store.set_round_robin(True)
        assert store.new_account() == accounts[2]
        page.eval('newConversation()')
        page.eval('loadOverview()')
        page.eval("chooseModel('shared'); setInput('another message'); send()")
        wait_until(lambda: len(srv.requests) == 2, what='second message')
        assert srv.requests[1]['model'] == 'shared'
        assert page.eval('view.state.chatgpt_account') == accounts[3]
    finally:
        srv.close()
