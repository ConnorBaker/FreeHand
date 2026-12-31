"""Saved ChatGPT registrations and conversation affinity. No live account or model service."""
from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
import threading

import pytest

from fakes import FakeResponses, say, signed_in_store
from freehand import session
from freehand.runtime import auth, providers
from freehand.runtime.agent import Agent, SessionBusy, SessionChanged
from test_auth import browser, fake_auth as auth_server
from test_server import client as server_client

fake_auth = auth_server
client = server_client


@pytest.fixture
def accounts(isolated_home, monkeypatch):
    monkeypatch.delenv("FREEHAND_SESSION", raising=False)
    signed_in_store(isolated_home)
    store = auth.Store()
    data = store.load()
    first = data["accounts"]["user-1"]
    for i in range(2, 5):
        name = f"user-{i}"
        data["accounts"][name] = dict(first, subject=name, email=f"{name}@example.test", client_id=f"test-{i}",
                                      access_token=f"fake-{i}")
    store.save(data)
    return [row["id"] for row in store.accounts()["items"]]


def pin(d):
    return json.loads((d / "config.json").read_text()).get("chatgpt_account")


def test_picker_distinguishes_registrations_and_reuses_only_the_chosen_one(fake_auth):
    store = auth.Store()

    def register():
        auth.login(store, new_account=True, port=0, open_browser=browser(fake_auth, client_id=fake_auth.client_id),
                   notify=lambda _: None)

    register()
    original = store.accounts()["default"]
    # Same subject, same email, but a different workspace registration. Neither may overwrite the other.
    fake_auth.client_id = "another-client"
    register()
    one, two = store.accounts()["items"]
    assert one["id"] == original == store.accounts()["default"] != two["id"]
    assert one["email"] == two["email"]
    with pytest.raises(auth.AuthError, match="several"):
        store.resolve(one["email"])
    other = auth.Store(account=two["id"])
    seen = {}
    _, first = auth.login(other, port=0, open_browser=browser(fake_auth, client_id=None, seen=seen),
                          notify=lambda _: None)
    assert not first and seen["client_id"] == fake_auth.client_id
    assert store.accounts()["default"] == original
    assert auth.logout(other) and store.has_login() and not other.has_login()
    assert fake_auth.revoked[0]["client_id"] == fake_auth.client_id
    assert store.resolve(two["id"], ready=False) == two["id"]
    with pytest.raises(auth.AuthError):
        store.set_default(two["id"])


@pytest.mark.parametrize("unavailable", ["signed_out", "no_plan"])
def test_login_repairs_an_unusable_default_without_moving_conversations(fake_auth, tmp_path, unavailable):
    store = auth.Store()

    def register(client):
        fake_auth.client_id = client
        auth.login(store, new_account=True, port=0, open_browser=browser(fake_auth, client_id=client),
                   notify=lambda _: None)

    register("original")
    original = store.default_account()
    pinned = session.create(tmp_path, interactive=True)
    legacy = session.create(tmp_path, interactive=True)
    cfg = session.read_settings_file(legacy / "config.json")
    del cfg["chatgpt_account"]
    session._atomic_write_json(legacy / "config.json", cfg)
    if unavailable == "signed_out":
        assert auth.logout(store)
    else:
        fake_auth.scope = "openid email"
        register("original")
        fake_auth.scope = auth.SCOPE
    assert not store.has_login()

    register("replacement")
    replacement = store.accounts()["items"][-1]["id"]
    assert replacement != original and store.default_account() == replacement
    assert store.default_account(legacy=True) == original
    assert pin(session.create(tmp_path, interactive=True)) == replacement
    assert pin(session.create(tmp_path, interactive=False)) == replacement
    for folder in (legacy, pinned):
        runner = Agent(folder)
        runner.start()
        assert session.account_id(runner.cfg) == original and session.credentials_problem(runner.cfg)
        with pytest.raises(auth.NeedLogin):
            runner.credentials()
    assert not pin(legacy) and pin(pinned) == original

    # Repeating Add with the same email must neither steal a usable default nor merge workspaces.
    register("another")
    assert store.default_account() == replacement and len(store.accounts()["items"]) == 3
    with pytest.raises(auth.AuthError, match="several"):
        store.resolve("dev@example.com")


def test_cli_login_identifies_the_registration_and_honors_explicit_default(fake_auth, monkeypatch, capsys):
    from freehand import cli

    store = auth.Store()
    login = auth.login

    def offline(store, *, open_browser, port, **options):
        return login(store, open_browser=browser(fake_auth, client_id=fake_auth.client_id), port=0,
                     notify=lambda _: None, **options)

    monkeypatch.setattr(auth, "login", offline)
    assert cli.main(["login"]) == 0
    first = store.default_account()
    assert f"Default ChatGPT account: {first}" in capsys.readouterr().out
    fake_auth.client_id = "second"
    assert cli.main(["login", "--new-account"]) == 0
    second = store.accounts()["items"][-1]["id"]
    output = capsys.readouterr().out
    assert f"freehand accounts default {second}" in output and f"freehand login --account {second}" in output
    assert store.default_account() == first
    assert cli.main(["login", "--account", second, "--default"]) == 0
    assert f"Default ChatGPT account: {second}" in capsys.readouterr().out
    assert len(store.accounts()["items"]) == 2 and store.default_account() == second
    assert store.default_account(legacy=True) == first


def test_login_without_plan_usage_cannot_replace_a_signed_out_default(fake_auth, isolated_home):
    signed_in_store(isolated_home)
    store = auth.Store()
    original = store.default_account()
    assert auth.logout(store)
    fake_auth.client_id, fake_auth.scope = "no-plan", "openid email"
    auth.login(store, new_account=True, port=0, open_browser=browser(fake_auth, client_id=fake_auth.client_id),
               notify=lambda _: None)
    assert store.accounts()["default"] == original and not store.has_any_login()
    assert store.default_account(legacy=True) == original


def test_rotates_once_for_independent_sessions_not_previews_forks_workers_or_explicit_choices(accounts, tmp_path,
                                                                                            monkeypatch):
    a, b, c, d = accounts
    store = auth.Store()
    assert not store.accounts()["round_robin"]
    assert [pin(session.create(tmp_path, interactive=True)) for _ in range(2)] == [a, a]
    store.set_round_robin(True)
    first = session.create(tmp_path, interactive=True)
    assert pin(first) == a
    for _ in range(3):
        assert not session.new_config(tmp_path, interactive=True).get("chatgpt_account")
    assert pin(session.fork(first)) == a
    other = session.create(tmp_path, interactive=True, overrides={"chatgpt_account": "USER-4@EXAMPLE.TEST"})
    assert pin(other) == d
    with monkeypatch.context() as child:
        child.setenv("FREEHAND_SESSION", str(other))
        worker = session.create(tmp_path, interactive=False)
        assert pin(worker) == d
        child.setenv("FREEHAND_SESSION", str(worker))
        assert pin(session.create(tmp_path, interactive=False)) == d
        assert pin(session.create(tmp_path, interactive=False, overrides={"chatgpt_account": a})) == a
    assert [pin(session.create(tmp_path, interactive=False)) for _ in range(4)] == [b, c, d, a]
    store.set_round_robin(False)
    store.set_default(c)
    assert pin(session.create(tmp_path, interactive=True)) == c and pin(first) == a


def test_parallel_allocation_and_other_store_writes_are_serialized(tmp_path, accounts):
    auth.Store().set_round_robin(True)
    with ThreadPoolExecutor(max_workers=8) as pool:
        saves = [pool.submit(auth.Store().set_api_key, f"TEST_{n}", "local-only") for n in range(6)]
        dirs = list(pool.map(lambda _: session.create(tmp_path, interactive=False), range(16)))
        assert all(f.result() for f in saves)
    assert Counter(map(pin, dirs)) == {key: 4 for key in accounts}
    assert len(auth.Store().api_keys()) == 6
    assert auth.Store().accounts()["default"] == accounts[0]


def test_refresh_cannot_follow_a_change_of_default_or_revive_other_accounts(accounts, fake_auth):
    store = auth.Store(account=accounts[1])
    assert store.access_token(force_refresh=True)
    assert len(fake_auth.forms) == 1 and fake_auth.forms[0]["client_id"] == "test-2"
    assert auth.Store().accounts()["default"] == accounts[0]
    fake_auth.refresh_error = "invalid_grant"
    with pytest.raises(auth.NeedLogin):
        store.access_token(force_refresh=True)
    assert not store.has_login() and auth.Store().has_login()
    default = auth.Store()
    default.set_round_robin(True)
    assert [default.new_account() for _ in range(4)] == [accounts[i] for i in (0, 2, 3, 0)]


def test_legacy_assignment_pins_before_request_and_is_never_replaced_by_a_key(tmp_path, accounts, monkeypatch):
    d = session.create(tmp_path, interactive=True)
    cfg = json.loads((d / "config.json").read_text())
    del cfg["chatgpt_account"]
    session._atomic_write_json(d / "config.json", cfg)
    store = auth.Store()
    store.set_default(accounts[1])
    agent = Agent(d)
    agent.start()
    assert not pin(d)  # Inspection is read-only.
    with agent._session_lock():
        agent._resume_locked()
    assert pin(d) == accounts[0] and agent.credentials()[1] == "chatgpt"
    monkeypatch.setenv("OPENAI_API_KEY", "not-for-this-session")
    data = store.load()
    auth._clear_tokens(data["accounts"]["user-1"])
    store.save(data)
    assert session.credentials_problem(agent.cfg)
    with pytest.raises(auth.NeedLogin):
        agent.credentials()
    assert store.has_login()


def test_switch_is_exclusive_persistent_and_does_not_change_other_conversations(tmp_path, accounts, monkeypatch):
    d = session.create(tmp_path, interactive=True)
    first, stale = Agent(d), Agent(d)
    first.start()
    stale.start()
    closed = []
    monkeypatch.setattr(first.provider, "close", lambda: closed.append(True))
    with stale._session_lock(), pytest.raises(SessionBusy):
        session.switch_account(first, accounts[1])
    assert not closed and pin(d) == accounts[0]
    assert session.switch_account(first, accounts[1]) == accounts[1]
    assert closed and pin(d) == accounts[1]
    with pytest.raises(SessionChanged):
        stale.submit("not sent")
    other = session.create(tmp_path, interactive=True)
    assert pin(other) == accounts[0]
    assert session.select_account(d, accounts[3]) == pin(d) == accounts[3]
    assert not (d / "transcript.json").exists()


def test_real_turns_stay_on_account_across_default_changes_and_preserve_cache_key(tmp_path, accounts, monkeypatch):
    srv = FakeResponses([[say("first")], [say("second")], [say("third")]])
    try:
        monkeypatch.setattr(providers.Responses, "api_base", srv.url)
        d = session.create(tmp_path, interactive=True, overrides={"chatgpt_account": accounts[1]})
        a = Agent(d)
        a.start()
        assert a.submit("one") == ("replied", "first")
        auth.Store().set_default(accounts[2])
        assert a.submit("two") == ("replied", "second")
        raw = (d / "transcript.json").read_bytes()
        session.switch_account(a, accounts[3])
        assert raw == (d / "transcript.json").read_bytes()
        assert a.submit("three") == ("replied", "third")
        assert len(srv.requests) == 3 and "second" in json.dumps(srv.requests[-1]["input"])
        assert len({q["prompt_cache_key"] for q in srv.requests}) == 1
        assert [h["Authorization"] == f"Bearer fake-{i}" for h, i in zip(srv.headers, [2, 2, 4])] == [True] * 3
        assert all(not any(key in json.dumps(body) for key in accounts) for body in srv.requests)
        assert a.meta["model_calls"] == 3 and a.meta["cached_tokens"] == 2700
    finally:
        srv.close()


@pytest.mark.parametrize("changes", [{"auth": "api_key"}, {"auth": "none"}, {"provider": "anthropic"},
                                     {"api_base": "https://example.test/v1"}, {"api_key_env": "CUSTOM_KEY"},
                                     {"gateway": {"api_base": "https://example.test/v1"}}])
def test_non_plan_routes_never_take_a_rotation_slot(tmp_path, accounts, changes):
    store = auth.Store()
    store.set_round_robin(True)
    d = session.create(tmp_path, interactive=True, overrides=changes)
    assert not pin(d)
    with pytest.raises(session.SettingsError):
        session.create(tmp_path, interactive=True, overrides={**changes, "chatgpt_account": accounts[0]})
    assert pin(session.create(tmp_path, interactive=True)) == accounts[0]


def test_account_api_validates_selection_exposes_only_labels_and_refuses_busy_switches(client, accounts):
    status, settings = client.request("/api/settings")
    assert status == 200 and settings["chatgpt_accounts"]["default"] == accounts[0]
    overview = client.request("/api/state")[1]
    assert overview["chatgpt_accounts"] == settings["chatgpt_accounts"]
    assert all(set(row) == {"id", "email", "ready", "signed_in"} for row in settings["chatgpt_accounts"]["items"])
    assert "client_id" not in json.dumps(overview) and "refresh_token" not in json.dumps(settings)
    for bad in [{"default": None}, {"default": "missing"}, {"round_robin": "yes"},
                {"round_robin": True, "default": accounts[1]}]:
        assert client.request("/api/chatgpt", bad)[0] in (400, 409)
    assert client.request("/api/chatgpt", {"default": accounts[1]})[0] == 200
    assert client.request("/api/chatgpt", {"round_robin": True})[0] == 200
    status, data = client.request("/api/sessions", {"chatgpt_account": accounts[3], "no_project": True})
    assert status == 200
    c = client.hub.controller(data["id"])
    assert c.state()["chatgpt_account"] == accounts[3]
    path, body = f"/api/sessions/{c.dir.name}/config", {"key": "chatgpt_account", "value": accounts[0]}
    try:
        c.busy = True
        assert client.request(path, body)[0] == 409
        assert not c.pending and pin(c.dir) == accounts[3]
    finally:
        c.busy = False
    assert client.request(path, body)[1]["state"]["chatgpt_account"] == pin(c.dir) == accounts[0]
    # An older tab must not deliver to the new account, even while a turn is accepting follow-ups.
    c.busy = True
    try:
        stale = {"text": "not for the new account", "expected_account": accounts[3]}
        for action in ("message", "resume"):
            code, error = client.request(f"/api/sessions/{c.dir.name}/{action}", {**stale, "turn": 1})
            assert code == 409 and "account changed" in error["error"]
        assert not c.waiting and not c.agent.has_queued_input()
    finally:
        c.busy = False
    assert pin(client.hub.create(None).dir) == accounts[1]
    assert client.request("/api/logout", {"service": "chatgpt", "account": None})[0] == 409


def test_pending_login_cannot_be_reused_for_a_different_registration(client, accounts, monkeypatch):
    done = threading.Event()
    selected = []

    def login(store, *, open_browser, notify):
        selected.append(store.account)
        open_browser("https://example.test/authorize")
        assert done.wait(10)

    monkeypatch.setattr(auth, "login", login)
    try:
        body = {"service": "chatgpt", "account": accounts[1]}
        assert client.request("/api/login", body)[0] == 200
        assert client.request("/api/login", body)[0] == 200
        assert client.request("/api/login", {**body, "account": accounts[0]})[0] == 409
        assert client.request("/api/login", {"service": "chatgpt", "new_account": True})[0] == 409
        assert selected == [accounts[1]]
    finally:
        done.set()


def test_websocket_retry_stays_pinned_and_explicit_switch_opens_new_socket(tmp_path, accounts, monkeypatch):
    from fake_ws import FakeResponsesWS

    srv = FakeResponsesWS([[say("one")], {"drop": True}, [say("two")], [say("three")],
                           {"error": "subscription_sharing_usage_limit_exceeded"}])
    try:
        monkeypatch.setattr(providers.Responses, "api_base", srv.url)
        auth.Store().set_round_robin(True)
        d = session.create(tmp_path, interactive=True, overrides={"mid_turn_steering": True,
                           "retry_unconfirmed_websocket": True, "stream_max_retries": 2})
        agent = Agent(d)
        agent.start()
        agent.steerable = True
        selected = []
        original = auth.Store.access_token

        def record(store, *args, **kwargs):
            selected.append(store.account)
            return original(store, *args, **kwargs)

        monkeypatch.setattr(auth.Store, "access_token", record)
        monkeypatch.setattr(agent, "_sleep", lambda seconds: auth.Store().set_default(accounts[2]))
        assert agent.submit("first") == ("replied", "one")
        assert agent.submit("second") == ("replied", "two")
        assert len(srv.dropped) == 1 and srv.handshakes == 2 and selected == [accounts[0]] * 3
        assert auth.Store().accounts()["default"] == accounts[2]
        old = agent.provider._idle[0]
        session.switch_account(agent, accounts[3])
        assert old.closed
        assert agent.submit("third") == ("replied", "three")
        assert srv.handshakes == 3 and selected[-1] == accounts[3]
        assert agent.submit("last")[0] == "stopped_usage_limit"
        assert selected == [accounts[0]] * 3 + [accounts[3]] * 2 and not srv.http
        assert pin(d) == accounts[3] and pin(session.create(tmp_path, interactive=True)) == accounts[1]
    finally:
        srv.close()


def test_idle_browser_tracks_an_explicit_switch_without_losing_queued_input(tmp_path, accounts, monkeypatch):
    from freehand import control
    from repl_driver import wait_until

    monkeypatch.setattr(control, 'WATCH_EVERY_S', 0.05)
    d = session.create(tmp_path, interactive=True)
    c = control.Controller(d, tmp_path)
    try:
        c.agent.queue_message('keep this')
        session.select_account(d, accounts[1])
        wait_until(lambda: c.state()['chatgpt_account'] == accounts[1], timeout=4, what='account handoff')
        assert c.agent.take_inbox() == ['keep this']
        assert c.agent.session_config()['chatgpt_account'] == accounts[1]
    finally:
        c.close()


def test_signed_out_default_never_silently_reselects_the_legacy_account(client, accounts, tmp_path, monkeypatch):
    store = auth.Store()
    store.set_default(accounts[1])
    data = store.load()
    auth._clear_tokens(data["accounts"][data["active"]])
    store.save(data)
    fresh = Agent(session.create(tmp_path, interactive=True))
    fresh.start()
    assert session.account_id(fresh.cfg) is None and session.credentials_problem(fresh.cfg)
    monkeypatch.setenv("OPENAI_API_KEY", "for-auto-only")
    assert fresh.credentials()[1] == "api_key"
    monkeypatch.delenv("OPENAI_API_KEY")
    store.set_round_robin(True)
    for _ in range(3):
        assert client.request("/api/state")[1]["ready"] is True
    assert [pin(client.hub.create(None).dir) for _ in range(3)] == [accounts[i] for i in (0, 2, 3)]


def test_switching_connections_never_spends_a_rotation_or_loses_a_previous_pin(tmp_path, accounts, monkeypatch):
    from freehand import connections

    store = auth.Store()
    store.set_round_robin(True)
    monkeypatch.setenv('OPENAI_API_KEY', 'local-only')
    d = session.create(tmp_path, interactive=True, overrides={'chatgpt_account': accounts[3]})
    agent = Agent(d)
    agent.start()
    target = dict(provider='openai-responses', model='gpt-6.3-astra', api_base=providers.Responses.api_base)
    connections.move_session(agent, dict(target, auth='api_key', connection_id='key'), [])
    assert session.account_id(agent.cfg) is None
    assert agent.credentials()[1] == 'api_key'
    store.set_default(accounts[2])
    data = store.load()
    auth._clear_tokens(data['accounts']['user-4'])
    store.save(data)
    connections.move_session(agent, dict(target, auth='auto', connection_id='current'), [])
    assert session.account_id(agent.cfg) == pin(d) == accounts[3]
    with pytest.raises(auth.NeedLogin):
        agent.credentials()
    session.switch_account(agent, accounts[1])
    assert agent.credentials()[1] == 'chatgpt'
    assert pin(session.create(tmp_path, interactive=True)) == accounts[2]


def test_first_move_from_key_connection_uses_current_default_not_pre_upgrade_account(tmp_path, accounts):
    from freehand import connections

    d = session.create(tmp_path, interactive=True, overrides={'auth': 'api_key'})
    agent = Agent(d)
    agent.start()
    store = auth.Store()
    store.set_default(accounts[2])
    store.set_round_robin(True)
    changes = dict(provider='openai-responses', auth='chatgpt', connection_id='plan', model='gpt-6.3-astra')
    connections.move_session(agent, changes, [])
    assert pin(d) == session.account_id(agent.cfg) == accounts[2]
    assert pin(session.create(tmp_path, interactive=False)) == accounts[2]


def test_auxiliary_requests_share_pin_and_do_not_consume_a_rotation(tmp_path, accounts, monkeypatch):
    from freehand import suggestions
    from repl_driver import wait_until

    srv = FakeResponses([[say("answer")], [say("Title")], [say("Follow up?")]])
    try:
        monkeypatch.setattr(providers.Responses, "api_base", srv.url)
        store = auth.Store()
        store.set_round_robin(True)
        d = session.create(tmp_path, interactive=True, overrides={"chatgpt_account": accounts[2]})
        agent = Agent(d)
        agent.start()
        assert agent.submit("first") == ("replied", "answer")
        store.set_default(accounts[1])
        assert session.auto_title(d) == "Title"
        published = []
        manager = suggestions.Suggestions(d / ".state/suggestion.json", published.append)
        manager.request("one", agent.cfg, [{"type": "user", "text": "first"}])
        wait_until(lambda: published, what="suggested reply")
        assert published[0]["text"] == "Follow up?"
        assert len(srv.requests) == 3 and all(h["Authorization"] == "Bearer fake-3" for h in srv.headers)
        assert pin(session.create(tmp_path, interactive=True)) == accounts[1]
    finally:
        srv.close()


def test_old_title_request_cannot_send_after_an_account_switch(tmp_path, accounts, monkeypatch):
    srv = FakeResponses([[say("answer")], [say("stale title")]])
    try:
        monkeypatch.setattr(providers.Responses, "api_base", srv.url)
        d = session.create(tmp_path, interactive=True)
        agent = Agent(d)
        agent.start()
        assert agent.submit("first") == ("replied", "answer")
        original = auth.Store.access_token

        def switch_during_lookup(store, *args, **kwargs):
            session.switch_account(agent, accounts[1])
            return original(store, *args, **kwargs)

        monkeypatch.setattr(auth.Store, "access_token", switch_during_lookup)
        assert session.auto_title(d) is None
        assert pin(d) == accounts[1] and len(srv.requests) == 1
    finally:
        srv.close()


def test_signing_in_after_creation_does_not_turn_a_resume_or_fork_into_new_work(tmp_path, accounts):
    store = auth.Store()
    signed_in = store.load()
    store.save({"active": None, "accounts": {}})
    original = session.create(tmp_path, interactive=True)
    branch = session.fork(original)
    store.save(signed_in)
    store.set_round_robin(True)
    assert store.new_account() == accounts[0]
    for d in (original, branch):
        agent = Agent(d)
        agent.start()
        with agent._session_lock():
            agent._resume_locked()
        assert pin(d) == accounts[0]
    assert store.new_account() == accounts[1]


@pytest.mark.parametrize('invalid', [None, '', ['unknown'], 'missing'])
def test_invalid_pin_cannot_use_the_default_for_discovery_or_inference(accounts, tmp_path, monkeypatch, invalid):
    from freehand import ui

    d = session.create(tmp_path, interactive=True)
    cfg = session.read_settings_file(d / 'config.json')
    cfg['chatgpt_account'] = invalid
    session._atomic_write_json(d / 'config.json', cfg)
    a = Agent(d)
    a.start()
    monkeypatch.setattr(session, 'refresh_models', lambda *args, **kwargs: pytest.fail('must not fetch models'))
    assert session.credentials_problem(a.cfg)
    with pytest.raises(auth.NeedLogin):
        a.credentials()
    with pytest.raises(auth.NeedLogin):
        ui.list_models(a.cfg)


def test_browser_default_cannot_redirect_after_picker_check(accounts, client, monkeypatch):
    store = auth.Store()
    state = client.request('/api/state')[1]
    picker = {name: state[name] for name in ('connection', 'models_scope', 'model')}
    create = session.create

    def change_default(*args, **kwargs):
        store.set_default(accounts[2])
        return create(*args, **kwargs)

    monkeypatch.setattr(session, 'create', change_default)
    code, data = client.request('/api/sessions', {'picker': picker, 'no_project': True})
    assert code == 409 or (code == 200 and pin(session.find(data['id'])) == accounts[0])


def test_pre_picker_conversations_do_not_change_billing_when_a_login_changes(tmp_path, accounts, monkeypatch):
    store = auth.Store()
    monkeypatch.setenv('OPENAI_API_KEY', 'local-only')
    monkeypatch.setattr(auth, '_revoke', lambda acct: True)

    def legacy(kind):
        folder = session.create(tmp_path, interactive=True)
        config = session.read_settings_file(folder / 'config.json')
        config.pop('chatgpt_account')
        session._atomic_write_json(folder / 'config.json', config)
        a = Agent(folder)
        a.start()
        a.meta.update(auth=kind, turn=2)
        a.items = [a.provider.user([{'type': 'input_text', 'text': 'older conversation'}])]
        a.save_state()
        return folder

    plan, key = legacy('chatgpt'), legacy('api_key')
    assert auth.logout(store)
    stopped = Agent(plan)
    stopped.start()
    assert session.credentials_problem(stopped.cfg)
    with pytest.raises(auth.NeedLogin):
        stopped.credentials()
    store.set_default(accounts[1])
    old = Agent(key)
    old.start()
    with old._session_lock():
        old._resume_locked()
    assert old.credentials()[1] == 'api_key' and session.account_id(old.cfg) is None
    session.switch_account(old, accounts[2])
    assert old.credentials()[1] == 'chatgpt' and pin(key) == accounts[2]


def test_rotation_continues_when_last_used_registration_is_signed_out(accounts, monkeypatch):
    store = auth.Store()
    store.set_round_robin(True)
    assert [store.new_account() for _ in range(2)] == accounts[:2]
    monkeypatch.setattr(auth, '_revoke', lambda acct: True)
    assert auth.logout(auth.Store(account=accounts[1]))
    assert [store.new_account() for _ in range(3)] == [accounts[i] for i in (2, 3, 0)]


def test_browser_rotation_cannot_change_billing_after_policy_check(accounts, client, monkeypatch):
    store = auth.Store()
    store.set_round_robin(True)
    state = client.request('/api/state')[1]
    picker = {k: state[k] for k in ('connection', 'models_scope', 'model')}
    picker['round_robin'] = True
    create = session.create

    def change_policy(*args, **kwargs):
        store.set_round_robin(False)
        store.set_default(accounts[2])
        return create(*args, **kwargs)

    monkeypatch.setattr(session, 'create', change_policy)
    code, data = client.request('/api/sessions', {'picker': picker, 'no_project': True})
    assert code == 409 or (code == 200 and pin(session.find(data['id'])) == accounts[0])


@pytest.mark.parametrize('use_browser', [False, True])
def test_non_default_plans_count_when_deciding_whether_a_new_key_is_the_only_credential(
        accounts, client, monkeypatch, use_browser):
    from freehand import cli

    monkeypatch.delenv('ANTHROPIC_API_KEY', raising=False)
    monkeypatch.setattr(auth, '_revoke', lambda acct: True)
    store = auth.Store()
    store.set_round_robin(True)
    assert auth.logout(store)
    if use_browser:
        client.hub.save_key('anthropic', 'local-only')
    else:
        cli.save_key('Anthropic', providers.ANTHROPIC, 'ANTHROPIC_API_KEY', 'local-only', service='anthropic')
    assert session.new_config(client.hub.cwd, interactive=True)['provider'] == providers.RESPONSES
    assert pin(client.hub.create(None).dir) == accounts[1]


def test_overview_binds_the_displayed_account_to_the_picker(client, accounts, monkeypatch):
    store = auth.Store()
    monkeypatch.setattr(session, 'git_root', lambda cwd: store.set_default(accounts[1]))
    state = client.request('/api/state')[1]
    shown = state['chatgpt_accounts']['default']
    assert state['models_scope'] == state['chatgpt_scopes'][shown]
    picker = {k: state[k] for k in ('connection', 'models_scope', 'model')}
    status, data = client.request('/api/sessions', {'no_project': True, 'picker': picker})
    assert status == 409 or (status == 200 and pin(session.find(data['id'])) == shown)


def test_answer_and_switch_intent_cannot_follow_a_stale_tab(client, accounts):
    c = client.hub.create(None)
    question = c.questions({'questions': [{'title': 'Which file?'}]}, lambda: None)
    key = json.loads(question)['request_id']
    c.questions.draft(key, True)
    c.configure('chatgpt_account', accounts[1])
    url = f'/api/sessions/{c.dir.name}'
    c.busy = True  # A stale answer must not even be queued.
    try:
        body = {'id': key, 'answers': ['example'], 'expected_account': accounts[0]}
        assert client.request(url + '/answer', body)[0] == 409
        assert key in c.questions.pending and not c.agent.has_queued_input()
    finally:
        c.busy = False
    switch = {'key': 'chatgpt_account', 'value': accounts[2], 'expected_account': accounts[0]}
    assert client.request(url + '/config', switch)[0] == 409
    assert pin(c.dir) == accounts[1]


def test_browser_returns_unsent_input_if_another_client_switches_before_ownership(client, accounts, monkeypatch):
    c = client.hub.create(None)
    original = c.agent.submit

    def change(*args, **kwargs):
        session.select_account(c.dir, accounts[1])
        return original(*args, **kwargs)

    monkeypatch.setattr(c.agent, 'submit', change)
    monkeypatch.setattr(c.agent, 'call_model', lambda: pytest.fail('stale input reached the model'))
    c.send('keep the draft', [('test.png', b'\x89PNG\r\n\x1a\n')], expected_account=accounts[0])
    c.worker.join(5)
    assert not c.busy
    returned, = c.pending_returns.values()
    assert returned['texts'] == ['keep the draft'] and returned['images'][0]['name'] == 'test.png'
    assert c.state()['chatgpt_account'] == accounts[1]
    assert c.agent.session_config()['chatgpt_account'] == accounts[1]
    assert not c.agent.items


def test_mid_turn_signin_does_not_switch_an_automatic_key_session(accounts, tmp_path, monkeypatch):
    from fakes import call

    store = auth.Store()
    plans = store.load()
    store.save({'active': None, 'accounts': {}})
    monkeypatch.setenv('OPENAI_API_KEY', 'local-only')

    def sign_in(body):
        store.save(plans)
        return [call('bash', 1, command='true')]

    srv = FakeResponses([sign_in, [say('done')], [say('title')]])
    try:
        monkeypatch.setattr(providers.Responses, 'api_base', srv.url)
        d = session.create(tmp_path, interactive=True)
        a = Agent(d)
        a.start()
        assert a.submit('start') == ('replied', 'done')
        assert session.auto_title(d) == 'title'
        assert len(srv.requests) == 3 and all(h['Authorization'] == 'Bearer local-only' for h in srv.headers)
        reopened = Agent(d)
        reopened.start()
        assert reopened.credentials()[1] == 'api_key'
        session.switch_account(reopened, accounts[1])
        assert reopened.credentials()[1] == 'chatgpt'
    finally:
        srv.close()


def test_detour_retains_plan_for_workers_discovery_and_return(accounts, tmp_path, monkeypatch):
    from freehand import connections, control, ui

    store = auth.Store()
    monkeypatch.setattr(auth, '_revoke', lambda acct: True)
    monkeypatch.setattr(ui, '_fetch_models', lambda cfg: [session.account_id(cfg)])
    session.write_settings({'auth': 'chatgpt'})
    key = connections.mutate({'name': 'By key', 'key': 'local-only', 'config': {
        'provider': providers.RESPONSES, 'auth': 'api_key', 'model': 'fake'}})['id']
    d = session.create(tmp_path, interactive=True, overrides={'chatgpt_account': accounts[1]})
    ctl = control.Controller(d, tmp_path)
    try:
        ctl.configure('model', 'fake', key)
        assert ctl.agent.credentials()[1] == 'api_key'
        monkeypatch.setenv('FREEHAND_SESSION', str(d))
        child = session.create(tmp_path, interactive=False)
        assert pin(child) == accounts[1]
        assert auth.logout(store)
        ctl.configure('model', 'fake', 'current')
        assert ctl.agent.credentials()[1] == 'chatgpt' and pin(d) == accounts[1]
    finally:
        ctl.close()


def test_browser_offers_the_retained_account_after_a_provider_detour(accounts, client, monkeypatch):
    from freehand import connections, ui

    session.write_settings({'auth': 'chatgpt'})
    key = connections.mutate({'name': 'By key', 'key': 'local-only', 'config': {
        'provider': providers.RESPONSES, 'auth': 'api_key', 'model': 'fake'}})['id']
    ctl = client.hub.create(None, account=accounts[1])
    ctl.configure('model', 'fake', key)
    monkeypatch.setattr(auth, '_revoke', lambda acct: True)
    monkeypatch.setattr(ui, '_fetch_models', lambda cfg: [session.account_id(cfg) or 'not-a-plan'])
    assert auth.logout(auth.Store())
    status, choices = client.request(f'/api/workbench/connections?session={ctl.dir.name}')
    assert status == 200
    profile = next(row for row in choices['items'] if row['id'] == 'current')
    assert profile['credential']['ready']
    status, listed = client.request(f'/api/models?connection=current&session={ctl.dir.name}')
    assert status == 200 and listed['models'] == [accounts[1]]
    assert not client.request('/api/workbench/connections')[1]['items'][0]['credential']['ready']


def test_first_move_to_auto_with_key_does_not_resurrect_a_legacy_login(accounts, tmp_path, monkeypatch):
    from freehand import connections

    monkeypatch.setenv('OPENAI_API_KEY', 'local-only')
    monkeypatch.setattr(auth, '_revoke', lambda acct: True)
    d = session.create(tmp_path, interactive=True, overrides={'auth': 'api_key'})
    a = Agent(d)
    a.start()
    store = auth.Store()
    store.set_default(accounts[2])
    assert auth.logout(store)
    changes = dict(provider=providers.RESPONSES, auth='auto', connection_id='current', model='test')
    connections.move_session(a, changes, [])
    with a._session_lock():
        a._resume_locked()
    assert a.credentials()[1] == 'api_key' and pin(d) is None
    reopened = Agent(d)
    reopened.start()
    assert reopened.credentials()[1] == 'api_key'


def test_in_flight_key_title_is_dropped_when_conversation_moves_to_a_plan(tmp_path, accounts, monkeypatch):
    store = auth.Store()
    signed_in = store.load()
    store.save({'active': None, 'accounts': {}})
    monkeypatch.setenv('OPENAI_API_KEY', 'local-only')
    srv = FakeResponses([[say('first reply')], [say('out of date')]])
    try:
        monkeypatch.setattr(providers.Responses, 'api_base', srv.url)
        d = session.create(tmp_path, interactive=True)
        a = Agent(d)
        a.start()
        assert a.submit('first') == ('replied', 'first reply')
        store.save(signed_in)
        credentials = Agent.credentials

        def switch_during_lookup(temporary, *args, **kwargs):
            result = credentials(temporary, *args, **kwargs)
            session.switch_account(a, accounts[1])
            return result

        monkeypatch.setattr(Agent, 'credentials', switch_during_lookup)
        assert session.auto_title(d) is None
        assert len(srv.requests) == 1 and pin(d) == accounts[1]
    finally:
        srv.close()


def test_idle_client_cannot_follow_default_after_another_client_binds_a_key(accounts, tmp_path, monkeypatch):
    store = auth.Store()
    full = store.load()
    store.save({'active': None, 'accounts': {}})
    d = session.create(tmp_path, interactive=True)
    idle, writer = Agent(d), Agent(d)
    idle.start()
    writer.start()
    monkeypatch.setenv('OPENAI_API_KEY', 'local-only')
    with writer._session_lock():
        writer._resume_locked()
    assert writer.credentials()[1] == 'api_key'
    store.save(full)
    with idle._session_lock():
        with pytest.raises(SessionChanged):
            idle.session_config()
        idle.session_config(sync_account=True)
        idle._resume_locked()
    assert idle.credentials()[1] == 'api_key'
    assert session.account_id(idle.cfg) is None


def test_first_send_binds_displayed_account_before_echo(tmp_path, accounts, monkeypatch):
    from freehand import control

    store = auth.Store()
    signed_in = store.load()
    store.save({'active': None, 'accounts': {}})
    srv = FakeResponses([[say('received')]])
    monkeypatch.setattr(providers.Responses, 'api_base', srv.url)
    d = session.create(tmp_path, interactive=True, overrides={'mid_turn_steering': False})
    ctl = control.Controller(d, tmp_path)
    try:
        store.save(signed_in)
        shown = ctl.state()['chatgpt_account']
        assert shown == accounts[0] and pin(d) is None
        ctl.listeners.append(lambda event: store.set_default(accounts[1]) if event['type'] == 'user' else None)
        ctl.send('for first only', expected_account=shown)
        ctl.worker.join(8)
        assert not ctl.busy and pin(d) == shown != store.default_account()
        assert len(srv.requests) == 1 and srv.headers[0]['Authorization'] != 'Bearer fake-2'
    finally:
        ctl.close()
        srv.close()
