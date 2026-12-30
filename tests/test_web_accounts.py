"""The composer and Settings select saved ChatGPT sign-ins, without contacting an identity or model service."""
from __future__ import annotations

import json

import pytest

from browser_ui import click
from fakes import signed_in_store
from freehand import control, server, session, ui, workbench
from freehand.runtime import auth
import test_web_e2e as e2e
import test_workbench as wb

client = wb.client
chrome_page = e2e.chrome_page


@pytest.fixture()
def accounts(isolated_home, monkeypatch):
    signed_in_store(isolated_home)
    store = auth.Store()
    data = store.load()
    for n in range(2, 5):
        data["accounts"][f"user-{n}"] = dict(data["accounts"]["user-1"], subject=f"user-{n}",
                                             client_id=f"client-{n}", email=f"dev{n}@example.com")
    store.save(data)
    session.save_setting("auth", "chatgpt")
    session.save_setting("api_base", "https://api.openai.com/v1")
    monkeypatch.setattr(ui, "_fetch_models", lambda cfg: [])
    monkeypatch.setattr(workbench.limits, "read", lambda *args, **kwargs: None)
    monkeypatch.setattr(control.Controller, "send", lambda *args, **kwargs: "started")
    return {a["email"]: a["id"] for a in store.accounts()["items"]}


def start(page, client):
    page.navigate(server.address(client.httpd, client.hub))
    page.wait_for("view.overview && !view.session && !view.opening && !$('chatgpt-account').hidden")
    page.eval("""window.realApi = api; window.creations = []; window.logins = [];
        api = async (path, body, signal) => {
            if (path === '/api/sessions' && body) creations.push(JSON.parse(JSON.stringify(body)));
            if (path === '/api/login' || path === '/api/logout') {
                logins.push([path, body]);
                return path === '/api/login' ? {signin: {done: true}} : realApi('/api/settings');
            }
            return realApi(path, body, signal);
        }; void 0""")


def pick(page, label):
    click(page, "#chatgpt-account")
    page.eval("[...document.querySelectorAll('.account-picker [role=menuitemradio]')]"
              f".find(b => b.textContent.startsWith({json.dumps(label)})).click()")


def test_choose_new_and_switch_between_turns(client, chrome_page, accounts):
    page = chrome_page
    start(page, client)
    chosen, other = accounts["dev2@example.com"], accounts["dev3@example.com"]
    page.eval("setInput('first draft')")
    pick(page, "dev2@")
    assert page.eval("!view.session && input.value === 'first draft' && creations.length === 0")
    page.eval("newConversation()")
    assert page.eval("$('chatgpt-account').textContent.startsWith('Automatic')")
    page.eval(f"openFolder({json.dumps(str(client.hub.cwd))})")
    assert page.eval("$('chatgpt-account').textContent") == "dev2@example.com"
    pick(page, "Automatic")
    assert page.eval("$('chatgpt-account').textContent.includes('dev@example.com')")
    pick(page, "dev2@")
    page.eval("send()")
    assert page.eval("creations.map(c => c.chatgpt_account)") == [chosen]
    assert page.eval("view.state.chatgpt_account") == chosen
    assert page.eval("$('chatgpt-account').disabled && $('chatgpt-account').textContent === 'dev2@example.com'")
    page.eval("openSession(view.session)")  # The stub accepted the send without starting an actual model turn.
    pick(page, "dev3@")
    assert page.eval("dialog.open && dialog.textContent.includes('history') && dialog.textContent.includes('cache')")
    click(page, "#dialog .row button:first-child")
    assert page.eval("view.state.chatgpt_account") == chosen
    pick(page, "dev3@")
    click(page, "#dialog button.ink")
    page.wait_for("!$('chatgpt-account').disabled && $('chatgpt-account').textContent === 'dev3@example.com'")
    sid = page.eval("view.session")
    assert client.hub.controller(sid).state()["chatgpt_account"] == other
    assert auth.Store().accounts()["default"] == accounts["dev@example.com"]

    # A slow config response must not replace the new draft or let a send race the account change.
    page.eval("""window.saveApi = api; api = async (...args) => {
        const result = await saveApi(...args);
        if (args[1]?.key === 'chatgpt_account') await new Promise(resolve => window.release = resolve);
        return result;
    }; setInput('keep this draft')""")
    pick(page, "dev2@")
    click(page, "#dialog button.ink")
    page.wait_for("Boolean(window.release) && $('send').disabled")
    page.eval("send()")
    assert page.eval("input.value") == "keep this draft"
    page.eval("newConversation()")
    page.eval("release()")
    page.wait_for("!$('chatgpt-account').disabled")
    assert page.eval("!view.session && !view.state && $('chatgpt-account').textContent.startsWith('Automatic')")
    assert not page.exceptions


def test_manage_accounts_and_clear_incompatible_pick(client, chrome_page, accounts):
    page = chrome_page
    page.set_viewport(390, 760)
    start(page, client)
    chosen = accounts["dev4@example.com"]
    line = f'.chatgpt-accounts [data-account="{chosen}"]'
    click(page, "#chatgpt-account")
    click(page, ".account-picker [role=menuitem]")
    page.wait_for("document.querySelectorAll('.chatgpt-accounts [data-account]').length === 4")
    click(page, f"{line} button:not(.quiet-btn)")
    page.wait_for(f"Boolean(document.querySelector('{line} .svc-default'))")
    assert auth.Store().accounts()["default"] == chosen
    assert not auth.Store().accounts()["round_robin"]
    click(page, ".chatgpt-accounts [role=switch]")
    page.wait_for("Boolean(document.querySelector('.chatgpt-accounts:not([inert]) [aria-checked=true]'))")
    assert auth.Store().accounts()["round_robin"]
    for selector in (".chatgpt-accounts .section-tools button", f"{line} button:not(.danger)", f"{line} button.danger"):
        page.eval("window.before = document.querySelector('.chatgpt-accounts'); void 0")
        click(page, selector)
        if selector.endswith(".danger"):
            click(page, "dialog.stacked button.danger")
        page.wait_for("!before.isConnected")
    assert page.eval("logins") == [
        ["/api/login", {"service": "chatgpt", "new_account": True}],
        ["/api/login", {"service": "chatgpt", "account": chosen}],
        ["/api/logout", {"service": "chatgpt", "account": chosen}],
    ]
    click(page, ".settings-close")
    assert page.eval("$('chatgpt-account').textContent") == "Automatic · Round-robin"
    pick(page, "dev4@")
    session.save_setting("auth", "api_key")
    page.eval("loadOverview()")
    assert page.eval("$('chatgpt-account').hidden")
    session.save_setting("auth", "chatgpt")
    page.eval("loadOverview()")
    assert page.eval("$('chatgpt-account').textContent") == "Automatic · Round-robin"
    page.eval("ensureSession()")
    assert page.eval("creations.length === 1 && !('chatgpt_account' in creations[0])")
    assert page.eval("view.state.chatgpt_account") in accounts.values()
    assert not page.exceptions


def test_explicit_account_survives_draft_reload(client, chrome_page, accounts):
    page = chrome_page
    start(page, client)
    pick(page, 'dev2@')
    page.eval("setInput('draft for two'); keepDraft(); saveDrafts(); window.freehandStorage.flush()")
    page.call('Page.reload')
    page.wait_for("typeof view !== 'undefined' && view.overview && !view.session && !view.opening")
    page.wait_for("input.value === 'draft for two'")
    assert page.eval("$('chatgpt-account').textContent") == 'dev2@example.com'
    page.eval('send()')
    assert page.eval('view.state.chatgpt_account') == accounts['dev2@example.com']


def test_inactive_draft_replaced_in_another_tab_follows_its_account(client, chrome_page, accounts):
    page = chrome_page
    start(page, client)
    page.eval('newConversation()')
    pick(page, 'dev2@')
    key = page.eval("setInput('first draft'); keepDraft(); saveDrafts(); draftKey()")
    assert page.eval('freehandStorage.flush()')
    page.eval(f'openFolder({json.dumps(str(client.hub.cwd))})')
    page.call('Runtime.evaluate', {'expression': "window.other = open('/'); void 0", 'userGesture': True})
    try:
        page.wait_for("Boolean(other.document.querySelector('#chatgpt-account:not([hidden])'))")
        page.eval("other.document.querySelector('#new-conversation').click()")
        page.wait_for("other.document.querySelector('#input').value === 'first draft'")
        page.eval("other.document.querySelector('#chatgpt-account').click(); "
                  "[...other.document.querySelectorAll('.account-picker [role=menuitemradio]')]"
                  ".find(b => b.textContent.startsWith('dev3@')).click(); "
                  "other.setInput('replacement'); other.keepDraft(); other.saveDrafts(); other.freehandStorage.flush()")
        page.wait_for(f"drafts[{json.dumps(key)}] === 'replacement'")
        page.eval('newConversation()')
        assert page.eval('input.value') == 'replacement'
        assert page.eval('draftAccount()') == accounts['dev3@example.com']
        page.eval('send()')
        assert page.eval('view.state.chatgpt_account') == accounts['dev3@example.com']
        assert page.eval(f'saveDrafts(); !recall(draftAccountKey, {{}})[{json.dumps(key)}]')
    finally:
        page.eval('other.close()')
