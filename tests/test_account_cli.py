"""Saved ChatGPT accounts are chosen by the person, not by a turn, retry, or model picker."""
import io
import json

import pytest
from rich.console import Console

from fakes import signed_in_store
from freehand import cli, session, ui
from freehand.runtime import auth


@pytest.fixture
def ids(isolated_home, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("FREEHAND_SESSION", raising=False)
    signed_in_store(isolated_home)
    store = auth.Store()
    data = store.load()
    data["accounts"]["user-2"] = dict(data["accounts"]["user-1"], subject="user-2", client_id="second-registration",
                                       email="other@example.com")
    store.save(data)
    accounts = {a["email"]: a["id"] for a in store.accounts()["items"]}
    return accounts["dev@example.com"], accounts["other@example.com"]


def saved(d):
    return json.loads((d / "config.json").read_text(encoding="utf-8"))


def terminal(tmp_path, account):
    d = session.create(tmp_path, interactive=True, overrides={"chatgpt_account": account})
    app = ui.Interactive(d, tmp_path, console=Console(file=io.StringIO(), width=200))
    app.wait = lambda label, work: (True, work())
    return app


def test_saved_accounts_and_status_identify_the_default_without_credentials(ids, capsys):
    first, second = ids
    for args in (["accounts"], ["accounts", "list"], ["status"]):
        assert cli.main(args) == 0
        text = capsys.readouterr().out
        assert "Round-robin: off" in text
        assert any(first in line and "dev@example.com" in line and "default" in line for line in text.splitlines())
        assert any(second in line and "other@example.com" in line for line in text.splitlines())
        for item in auth.Store().load()["accounts"].values():
            assert not any(item[k] in text for k in ("subject", "client_id", "refresh_token", "access_token"))
    assert cli.main(["accounts", "default", "other@example.com"]) == 0
    assert auth.Store().accounts()["default"] == second
    for mode in ("on", "off"):
        assert cli.main(["accounts", "round-robin", mode]) == 0
        assert auth.Store().accounts()["round_robin"] is (mode == "on")
    assert cli.main(["accounts", "default", "unknown"]) != 0
    assert auth.Store().accounts()["default"] == second


def test_login_logout_choose_one_registration_in_cli_and_terminal(ids, tmp_path, monkeypatch):
    first, second = ids
    called = []

    def login(store, *, new_account=False, **kwargs):
        called.append("add" if new_account else ("login", store.active()["email"]))
        return store.active(), False

    def logout(store):
        called.append(("logout", store.active()["email"]))
        return True

    monkeypatch.setattr(auth, "login", login)
    monkeypatch.setattr(auth, "logout", logout)
    assert cli.main(["login", "--new-account"]) == 0
    assert cli.main(["login", "--account", second]) == 0
    assert cli.main(["logout", "--account", "other@example.com"]) == 0
    app = terminal(tmp_path, second)
    app.handle("/account add")
    app.select = lambda *args, **kwargs: 0
    app.handle("/login")  # This conversation's account, not the default.
    app.handle(f"/logout {second}")
    assert called == ["add", ("login", "other@example.com"), ("logout", "other@example.com")] * 2
    assert cli.main(["logout", "--account", "missing"]) != 0 and len(called) == 6
    assert auth.Store().accounts()["default"] == first


@pytest.mark.parametrize("args", [
    ["login", "--new-account", "--account", "one"], ["logout", "openai", "--account", "one"],
    ["--account", "one", "login", "--key-env", "KEY"], ["--account", "one", "logout", "--account", "two"],
    ["accounts", "round-robin", "maybe"], ["--account", "  "], ["--account", "one", "status"],
])
def test_inapplicable_or_malformed_account_options_are_errors(args, monkeypatch):
    monkeypatch.setattr(cli, "_checked_dispatch", lambda *a: pytest.fail("should stop at argument validation"))
    with pytest.raises(SystemExit) as problem:
        cli.main(args)
    assert problem.value.code == 2


def test_headless_new_named_continue_and_fork_save_only_the_selected_account(ids, isolated_home, monkeypatch, capsys):
    first, second = ids
    agents = isolated_home / "agents"
    agents.mkdir()
    (agents / "reviewer.md").write_text("Review this.", encoding="utf-8")
    seen = []

    def run(agent, **kwargs):
        agent.start()
        agent.turn_start_meta = agent.meta.copy()
        agent.meta.update(status="done", finish_summary="ok")
        seen.append((agent.h, session.account_id(agent.cfg)))
        return 0

    def submit(agent, message, **kwargs):
        agent.turn_start_meta = agent.meta.copy()
        seen.append((agent.h, session.account_id(agent.cfg)))
        return "replied", "ok"

    monkeypatch.setattr(ui.Agent, "run", run)
    monkeypatch.setattr(ui.Agent, "submit", submit)
    assert cli.main(["--account", "other@example.com", "-p", "hello"]) == 0
    d = seen[-1][0]
    assert seen[-1] == (d, second) and saved(d)["chatgpt_account"] == second
    assert "other@example.com" not in (d / "task.md").read_text(encoding="utf-8")
    (d / "messages.json").write_text('[{"time": 1, "text": "hello"}]', encoding="utf-8")
    assert cli.main(["-c", "--account", first, "-p", "switch"]) == 0
    assert seen[-1] == (d, first) and saved(d)["chatgpt_account"] == first
    assert "history" in capsys.readouterr().err
    assert cli.main(["--resume", d.name, "--fork", "--account", second, "-p", "fork"]) == 0
    branch = seen[-1][0]
    assert branch != d and saved(branch)["chatgpt_account"] == second and saved(d)["chatgpt_account"] == first
    assert cli.main(["--resume", branch.name, "-p", "again"]) == 0 and seen[-1] == (branch, second)
    for args in (["--account", second, "--agent", "reviewer", "-p", "task"],
                 ["agent", "run", "reviewer", "task", "--account", second]):
        assert cli.main(args) == 0
        assert session.info(seen[-1][0])["agent"] == "reviewer" and seen[-1][1] == second
    assert auth.Store().accounts()["default"] == first


def test_missing_or_ambiguous_account_does_not_start_or_change_a_session(ids, tmp_path, monkeypatch, capsys):
    first, _ = ids
    d = session.create(tmp_path, interactive=True, overrides={"chatgpt_account": first})
    store = auth.Store()
    data = store.load()
    data["accounts"]["user-2"]["email"] = "dev@example.com"
    store.save(data)
    monkeypatch.setattr(ui, "run_headless", lambda *a, **kw: pytest.fail("should not send"))
    for arg in ("missing", "dev@example.com"):
        assert cli.main(["--account", arg, "--resume", d.name, "--fork", "--json", "-p", "test"]) == 2
        assert json.loads(capsys.readouterr().out)["status"] == "error"
    assert list(session.sessions_dir().iterdir()) == [d] and saved(d)["chatgpt_account"] == first


def test_interactive_resume_selection_does_not_follow_new_or_resume(ids, tmp_path, monkeypatch):
    first, second = ids
    d = session.create(tmp_path, interactive=True, overrides={"chatgpt_account": first})
    other = session.create(tmp_path, interactive=True, overrides={"chatgpt_account": first})
    (other / "messages.json").write_text('[{"time": 1, "text": "hello"}]', encoding="utf-8")
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)

    def run(app):
        assert app.dir == d and app.first == "hello" and saved(d)["chatgpt_account"] == second
        assert "chatgpt_account" not in app.run_overrides and "chatgpt_account" not in app.overrides
        app.select = lambda *args, **kwargs: 0
        app.handle("/resume")
        assert app.dir == other and session.account_id(app.agent.cfg) == first
        app.handle("/new")
        assert app.dir != other and session.account_id(app.agent.cfg) == first
        return 0

    monkeypatch.setattr(ui.Interactive, "run", run)
    assert cli.main(["--account", second, "--resume", d.name, "hello"]) == 0
    assert saved(other)["chatgpt_account"] == first and saved(d)["chatgpt_account"] == second


def test_terminal_picker_management_status_and_busy_guard(ids, tmp_path):
    first, second = ids
    app = terminal(tmp_path, first)

    def pick(title, rows, **options):
        assert "history" in options["subtitle"] and "cache" in options["subtitle"]
        return next(i for i, (label, _) in enumerate(rows) if second in label)

    app.select = pick
    app.handle("/account")
    assert saved(app.dir)["chatgpt_account"] == second
    app.handle("/status")
    text = app.c.file.getvalue()
    assert f"{second} other@example.com (assigned" in " ".join(text.split()) and "cache may be cold" in text
    assert auth.Store().accounts()["default"] == first
    app.busy = True
    app.handle(f"/account {first}")
    assert saved(app.dir)["chatgpt_account"] == second
    app.busy = False
    app.handle("/account dev@example.com")
    app.handle(f"/account default {second}")
    app.handle("/account round-robin on")
    assert saved(app.dir)["chatgpt_account"] == first
    assert auth.Store().accounts()["default"] == second and auth.Store().accounts()["round_robin"]


@pytest.mark.parametrize("kind", ["new", "pinned", "legacy"])
def test_setup_offers_saved_accounts_without_browser_or_implicit_switch(ids, tmp_path, monkeypatch, kind):
    first, second = ids
    store = auth.Store()
    d = session.create(tmp_path, interactive=True)
    if kind == "legacy":
        cfg = saved(d)
        del cfg["chatgpt_account"]
        session._atomic_write_json(d / "config.json", cfg)
    monkeypatch.setattr(auth, "_revoke", lambda acct: True)
    assert auth.logout(store)
    if kind == "new":
        d = session.create(tmp_path, interactive=True)
    else:
        store.set_default(second)
    before, accounts = saved(d), store.accounts()
    monkeypatch.setattr(auth, "login", lambda *a, **kw: pytest.fail("must not open the browser"))
    app = ui.Interactive(d, tmp_path, first="unsent", console=Console(file=io.StringIO(), width=200))
    assert app.setup_due and app.first is None and app.prefill == "unsent"

    def pick(title, rows, **kwargs):
        assert title == "Choose a ChatGPT account"
        assert ("default" if kind == "new" else "history") in kwargs["subtitle"]
        return next(i for i, (label, detail) in enumerate(rows) if second in label and "ready" in detail)

    app.select = lambda *a, **kw: None
    assert not app.login() and saved(d) == before
    app.select = pick
    assert app.login() and saved(d)["chatgpt_account"] == session.account_id(app.agent.cfg) == second
    assert store.accounts() == accounts and not app.turns_started and app.prefill == "unsent"
    reopened = ui.Interactive(d, tmp_path, console=Console(file=io.StringIO()))
    assert not reopened.setup_due and session.account_id(reopened.agent.cfg) == second
    assert store.default_account(legacy=True) == first


def test_unusable_default_reports_saved_choices_instead_of_requesting_another_login(ids, monkeypatch, capsys):
    monkeypatch.setattr(auth, "_revoke", lambda acct: True)
    assert auth.logout(auth.Store())
    for args, code in ((["status"], 0), (["accounts"], 0), (["doctor"], 1), (["-p", "not sent"], 2)):
        assert cli.main(args) == code
        out = capsys.readouterr()
        assert "freehand accounts default ID" in out.out + out.err
    assert auth.Store().accounts()["default"] == ids[0]
    auth.Store().set_round_robin(True)
    cli.main(["doctor"])
    assert capsys.readouterr().out.split("credentials", 1)[1].splitlines()[0].strip() == "configured"
    assert "last_assigned" not in auth.Store().load()


def test_terminal_recovery_renews_the_assignment_not_the_default(ids, tmp_path, monkeypatch):
    first, second = ids
    app = terminal(tmp_path, first)
    store = auth.Store()
    store.set_default(second)
    registration = auth.Store(account=first)
    before = store.load()
    monkeypatch.setattr(auth, "_revoke", lambda acct: True)
    assert auth.logout(registration)

    def login(selected, **kw):
        assert selected.account == first and not kw["new_account"]
        store.save(before)
        return selected.active(), False

    monkeypatch.setattr(auth, "login", login)
    app.select = lambda title, rows, **kw: next(i for i, (name, _) in enumerate(rows) if "Sign in again" in name)
    assert app.login() and saved(app.dir)["chatgpt_account"] == first
    assert store.default_account() == second


def test_resumed_terminal_uses_only_the_chosen_registration_even_with_the_same_email(ids, tmp_path, monkeypatch):
    from fakes import FakeResponses, say
    from freehand.runtime import providers
    from test_terminal import Session

    store = auth.Store()
    srv = FakeResponses([[say("original reply")], [say("continued")]])
    try:
        monkeypatch.setattr(providers.Responses, "api_base", srv.url)
        monkeypatch.setattr(auth, "login", lambda *a, **kw: pytest.fail("must not open the browser"))
        d = session.create(tmp_path, interactive=True)
        agent = ui.Agent(d)
        agent.start()
        assert agent.submit("first") == ("replied", "original reply")
        before = (d / "transcript.json").read_bytes()
        data = store.load()
        data["accounts"]["user-2"]["email"] = "dev@example.com"
        data["accounts"]["user-3"] = dict(data["accounts"]["user-2"], subject="user-3", client_id="third",
                                          access_token="fake-third")
        auth._clear_tokens(data["accounts"][data["active"]])
        store.save(data)
        third = store.accounts()["items"][-1]["id"]
        drv = Session(d, tmp_path)
        drv.asked("Choose a ChatGPT account")
        drv.send(third + "\r")
        drv.back()
        try:
            assert saved(d)["chatgpt_account"] == third and store.accounts()["default"] == ids[0]
            assert not drv.app.turns_started and "history" in drv.out
            assert len(srv.requests) == 1 and (d / "transcript.json").read_bytes() == before
            drv.turn("continue")
            assert len(srv.requests) == 2 and "original reply" in json.dumps(srv.requests[1]["input"])
            assert srv.headers[1]["Authorization"] == "Bearer fake-third"
        finally:
            drv.quit()
    finally:
        srv.close()


def test_discovery_and_both_model_caches_follow_the_assignment(ids, tmp_path, monkeypatch):
    first, second = ids
    app = terminal(tmp_path, first)
    fetched = []

    def refresh(selector, base, **kw):
        fetched.append(selector)
        return [{"slug": selector}]

    monkeypatch.setattr(auth.Store, "access_token", lambda s: s.active()["email"])
    monkeypatch.setattr(auth, "list_models", lambda *a, **kw: [])
    monkeypatch.setattr(session, "refresh_models", refresh)
    original = ui.models_scope(app.agent.cfg)
    assert app.models() == ["dev@example.com"]
    app.handle(f"/account {second}")
    assert ui.models_scope(app.agent.cfg) != original
    assert app.models() == ["other@example.com"] == ui.models_now(app.agent.cfg)
    monkeypatch.setattr(session, "models_stale", lambda: True)
    monkeypatch.setattr(ui.threading.Thread, "start", ui.threading.Thread.run)
    app.refresh_models_later()
    assert cli.main(["models", "--account", second]) == 0
    session.save_setting("api_base", "https://models.example/v1")
    assert cli.main(["models", "--account", second]) == 2
    assert fetched == ["dev@example.com"] + ["other@example.com"] * 3


def test_account_selection_cannot_redirect_a_different_connection(ids, tmp_path, monkeypatch, capsys):
    _, second = ids
    d = session.create(tmp_path, interactive=True, overrides={"auth": "none", "api_base": "https://other.example/v1"})
    before = saved(d)
    monkeypatch.setattr(ui.Agent, "submit", lambda *a, **kw: pytest.fail("should not send"))
    assert cli.main(["--resume", d.name, "--account", second, "--json", "-p", "test"]) == 2
    assert json.loads(capsys.readouterr().out.splitlines()[-1])["status"] == "error"
    app = ui.Interactive(d, tmp_path, console=Console(file=io.StringIO()))
    app.handle(f"/account {second}")
    assert saved(d) == before and session.account_id(app.agent.cfg) is None


@pytest.mark.parametrize('on_key', [False, True])
def test_headless_launch_cannot_change_accounts_after_announcing_session(ids, monkeypatch, capsys, on_key):
    from fakes import FakeResponses, say
    from freehand.runtime import providers

    srv = FakeResponses([[say('wrong owner')]])
    try:
        monkeypatch.setattr(providers.Responses, 'api_base', srv.url)
        emit = ui.JsonEvents.emit
        store = auth.Store()
        signed_in = store.load()
        if on_key:
            monkeypatch.setenv('OPENAI_API_KEY', 'local-only')
            store.save({'active': None, 'accounts': {}})

        def switch(renderer, event):
            emit(renderer, event)
            if event['type'] == 'session':
                if on_key:
                    store.save(signed_in)
                session.select_account(session.find(event['id']), ids[1])

        monkeypatch.setattr(ui.JsonEvents, 'emit', switch)
        options = [] if on_key else ['--account', ids[0]]
        code = cli.main([*options, '--json', '-p', 'for first only'])
        assert not srv.requests and code == 2
        assert json.loads(capsys.readouterr().out.splitlines()[-1])['error_code'] == 'session_changed'
    finally:
        srv.close()


@pytest.mark.parametrize('interactive', [False, True])
def test_rejected_config_refresh_does_not_commit_account_switch(ids, tmp_path, monkeypatch, interactive):
    d = session.create(tmp_path, interactive=interactive)
    before = saved(d)
    session.save_setting('api_base', 'https://other.example/v1')
    monkeypatch.setattr('sys.stdin.isatty', lambda: True)
    monkeypatch.setattr(ui.Interactive, 'run', lambda self: pytest.fail('should not start'))
    monkeypatch.setattr(ui.Agent, 'submit', lambda *a, **kw: pytest.fail('should not send'))
    suffix = [] if interactive else ['-p', 'continue']
    assert cli.main(['--resume', d.name, '--account', ids[1], '--refresh-config', *suffix]) == 2
    assert saved(d) == before


def test_unused_session_keeps_explicit_pin_on_another_chatgpt_profile(ids, tmp_path, monkeypatch):
    from freehand import connections

    store = auth.Store()
    store.set_round_robin(True)
    cid = connections.mutate({'name': 'Second profile', 'config': {
        'provider': 'openai-responses', 'auth': 'chatgpt', 'model': 'test'}})['id']
    app = terminal(tmp_path, ids[1])
    monkeypatch.setattr(app, 'start_over', lambda: None)
    app.switch_connection(cid, 'test')
    assert saved(app.dir)['chatgpt_account'] == ids[1]
    assert store.new_account() == ids[0]


def test_refresh_with_explicit_account_recovers_signed_out_terminal(ids, tmp_path, monkeypatch):
    session.write_settings({'model': 'gpt-6.3-astra'})
    d = session.create(tmp_path, interactive=True)
    monkeypatch.setattr(auth, '_revoke', lambda acct: True)
    assert auth.logout(auth.Store())
    monkeypatch.setattr('sys.stdin.isatty', lambda: True)

    def run(app):
        assert saved(d)['chatgpt_account'] == ids[1] == session.account_id(app.agent.cfg)
        assert not app.setup_due and app.first == 'continue'
        return 0

    monkeypatch.setattr(ui.Interactive, 'run', run)
    assert cli.main(['--resume', d.name, '--account', ids[1], '--refresh-config', 'continue']) == 0
