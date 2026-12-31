"""Sign in with ChatGPT: OpenAI's documented self-serve flow for open-source, locally run apps.

Docs: developers.openai.com/siwc/token-sharing-open-source (sign-in, token-reference, errors-and-recovery).
The first sign-in registers this app with `client_id=dynamic_agent_client`; OpenAI returns an issued client ID bound to
the user and workspace, which every later sign-in and refresh uses. The access token is a Bearer token for the normal
`api.openai.com/v1/responses` endpoint and draws on the user's ChatGPT plan usage.

Credentials live in $FREEHAND_HOME/auth.json (default ~/.freehand), written atomically with mode 0600. Tokens are never
logged or printed. Standard library only, Python 3.9+.
"""
from __future__ import annotations

import base64
import contextlib
import hashlib
import http.client
import importlib.util
import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Iterator

try:
    from . import osutil as _osutil
    from .tcp import connect_tcp
except ImportError:  # standalone runtime
    import osutil as _osutil  # type: ignore[no-redef]  # noqa: E402
    from tcp import connect_tcp

try:
    from .. import __version__ as _version
except (ImportError, ValueError):  # copied into a container, where the package around it is absent
    _version = ""
# Some gateways refuse urllib's own "Python-urllib/3.x" (Cloudflare answers 403, error 1010).
USER_AGENT = f"freehand/{_version}" if _version else "freehand"

AGENT_NAME = "Freehand"
DYNAMIC_CLIENT_ID = "dynamic_agent_client"
RESOURCE = "https://api.openai.com/v1"
PLAN_SCOPE = "chatgpt.tokens.use.direct"
SCOPE = f"openid profile email offline_access resource.invoke {PLAN_SCOPE}"
CALLBACK_PATH = "/auth/callback"
DEFAULT_PORT = 1455
USAGE_URL = "https://chatgpt.com/settings/usage"
REFRESH_MARGIN_S = 300           # refresh this close to expiry so no request starts with a token about to lapse
# Refresh errors after which the token set is unusable: clear it and sign in again with the issued client ID.
TERMINAL_REFRESH_ERRORS = {"invalid_grant", "invalid_refresh_token", "token_expired", "refresh_token_expired",
                           "refresh_token_invalidated", "refresh_token_reused"}


class AuthError(Exception):
    """A sign-in or refresh problem; temporary unless it is a NeedLogin."""


class NeedLogin(AuthError):
    """No usable credentials: the user has to run `freehand login`."""


_PRIVATE_HOMES: set[str] = set()


def home() -> Path:
    """$FREEHAND_HOME (default ~/.freehand). On Windows use a private directory; the OS controls its access list.

    On POSIX, the directory (0700) protects files written with the default umask. Tighten a home created or
    left wider by an older version the first time this process uses it."""
    path = Path(os.environ.get("FREEHAND_HOME") or (Path.home() / ".freehand"))
    key = str(path)
    if key not in _PRIVATE_HOMES:
        _PRIVATE_HOMES.add(key)
        with contextlib.suppress(OSError):
            path.mkdir(parents=True, exist_ok=True, mode=0o700)
            if hasattr(os, "getuid") and path.stat().st_mode & 0o077 and path.stat().st_uid == os.getuid():
                path.chmod(0o700)
    return path


def auth_base() -> str:
    return (os.environ.get("FREEHAND_AUTH_BASE") or "https://auth.openai.com").rstrip("/")


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def jwt_claims(token: str) -> dict[str, Any]:
    try:
        payload = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except Exception as exc:  # noqa: BLE001
        raise AuthError(f"malformed ID token ({exc})") from None


def error_code(body: str) -> str | None:
    try:
        data = json.loads(body)
    except (ValueError, TypeError):
        return None
    if isinstance(data, list) and data:
        data = data[0]
    if not isinstance(data, dict):
        return None
    err = data.get("error")
    if isinstance(err, dict):
        for key in ("code", "type"):
            value = err.get(key)
            if isinstance(value, str) and value:
                return value
        raw = err.get("code")
        return str(raw) if raw is not None and raw != "" else None
    if isinstance(err, str) and err:
        return err
    raw = data.get("code")
    return str(raw) if raw is not None and raw != "" else None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def api_opener(*, track: Callable[[Any], Any] | None = None,
               check_cancel: Callable[[], None] | None = None,
               connected: Callable[[], None] | None = None) -> urllib.request.OpenerDirector:
    """Only the configured endpoint may receive an API request, including its headers and body."""
    def create(*args: Any, **kwargs: Any) -> Any:
        sock = connect_tcp(*args, **kwargs, check_cancel=check_cancel)
        return track(sock) if track else sock

    class _HTTPConn(http.client.HTTPConnection):
        def connect(self) -> None:
            self._create_connection = create
            super().connect()
            if connected:
                connected()

    class _HTTPSConn(http.client.HTTPSConnection):
        def connect(self) -> None:
            self._create_connection = create
            super().connect()
            if track:
                track(self.sock)
            if connected:
                connected()

    class _HTTPHandler(urllib.request.HTTPHandler):
        def http_open(self, req: urllib.request.Request) -> Any:
            return self.do_open(_HTTPConn, req)

    class _HTTPSHandler(urllib.request.HTTPSHandler):
        def https_open(self, req: urllib.request.Request) -> Any:
            # Only the context: Python 3.12 dropped HTTPSHandler._check_hostname and HTTPSConnection's
            # check_hostname argument (the context carries it), and passing either fails every HTTPS call there.
            return self.do_open(_HTTPSConn, req, context=self._context)

    return urllib.request.build_opener(_NoRedirect, _HTTPHandler(), _HTTPSHandler())


def post_form(url: str, fields: dict[str, str], timeout: float = 60) -> dict[str, Any]:
    req = urllib.request.Request(url, data=urllib.parse.urlencode(fields).encode(), method="POST", headers={
        "Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json",
        "User-Agent": USER_AGENT})
    with api_opener().open(req, timeout=timeout) as resp:
        raw = resp.read()
    return json.loads(raw) if raw.strip() else {}


def get_json(url: str, token: str | None = None, timeout: float = 60) -> Any:
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    with api_opener().open(urllib.request.Request(url, headers=headers), timeout=timeout) as resp:
        return json.loads(resp.read())


# ----------------------------------------------------------------------------------------------------------------- #
def _account_id(key: str, record: dict[str, Any]) -> str:
    # A session stores neither an email nor the service's subject/client IDs. Old registrations need no migration.
    identity = [record.get("subject") or key, record.get("client_id")]
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:12]


def _ready(record: dict[str, Any] | None) -> bool:
    return bool(record and record.get("refresh_token") and record.get("plan_usage"))


class Store:
    """The active registration is the default. A store bound to a local ID never follows a new default."""

    def __init__(self, root: Path | None = None, *, account: str | None = None) -> None:
        self.root = Path(root) if root else home()
        self.path = self.root / "auth.json"
        self.account = account

    def load(self) -> dict[str, Any]:
        try:
            data = json.loads(_osutil.read_text(self.path))
        except FileNotFoundError:
            data = {}
        data.setdefault("active", None)
        data.setdefault("accounts", {})
        return data

    def _write_private(self, path: Path, text: str) -> None:
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        _osutil.replace(tmp, path)
        os.chmod(path, 0o600)

    def save(self, data: dict[str, Any]) -> None:
        self._write_private(self.path, json.dumps(data, indent=1) + "\n")

    def host_id(self) -> str:
        """Opaque, stable, per-install ID (urn:uuid form), created once before the first sign-in."""
        with self._locked():
            return self._host_id()

    def _host_id(self) -> str:
        path = self.root / "host_id"
        try:
            value = path.read_text(encoding="utf-8").strip()
            if value.startswith("urn:uuid:"):
                return value
        except FileNotFoundError:
            pass
        value = f"urn:uuid:{uuid.uuid4()}"
        self._write_private(path, value + "\n")
        return value

    @staticmethod
    def _key(data: dict[str, Any], account: str | None) -> str | None:
        if account is None:
            return data["active"]
        keys = [k for k, v in data["accounts"].items() if _account_id(k, v) == account]
        return keys[0] if len(keys) == 1 else None

    def active(self) -> dict[str, Any] | None:
        data = self.load()
        return data["accounts"].get(self._key(data, self.account))

    def has_login(self) -> bool:
        return _ready(self.active())

    def accounts(self) -> dict[str, Any]:
        """The complete public picker payload. Never return a credential record, even for a signed-out account."""
        data = self.load()
        items = []
        default = None
        for key, acct in data["accounts"].items():
            ident = _account_id(key, acct)
            if key == data["active"]:
                default = ident
            items.append({"id": ident, "email": str(acct.get("email") or ""),
                          "signed_in": bool(acct.get("refresh_token")), "ready": _ready(acct)})
        key = self._next(data)
        return {"items": items, "default": default, "round_robin": data.get("round_robin") is True,
                "next": _account_id(key, data["accounts"][key]) if key is not None else None}

    @staticmethod
    def _resolve(data: dict[str, Any], selector: str, ready: bool) -> str:
        if not isinstance(selector, str) or not selector.strip():
            raise AuthError("Choose a saved ChatGPT account.")
        name = selector.strip().casefold()
        matches = [key for key, acct in data["accounts"].items()
                   if name in (_account_id(key, acct), str(acct.get("email") or "").casefold())]
        if not matches:
            raise AuthError("No such ChatGPT account. See `freehand accounts`.")
        if len(matches) > 1:
            raise AuthError("That name matches several ChatGPT accounts. Choose a unique account ID.")
        key = matches[0]
        if ready and not _ready(data["accounts"][key]):
            raise AuthError("Sign in to that ChatGPT account and allow plan usage first.")
        return key

    def resolve(self, selector: str, *, ready: bool = True) -> str:
        data = self.load()
        key = self._resolve(data, selector, ready)
        return _account_id(key, data["accounts"][key])

    @staticmethod
    def _set_default(data: dict[str, Any], key: str) -> None:
        # Pre-picker conversations belong to the original registration, even if it is now signed out.
        if key != data["active"] and data["active"] in data["accounts"]:
            data.setdefault("legacy_account", data["active"])
        data["active"] = key

    def set_default(self, selector: str) -> None:
        with self._locked():
            data = self.load()
            key = self._resolve(data, selector, True)
            if key != data["active"]:
                self._set_default(data, key)
                self.save(data)

    def set_round_robin(self, enabled: bool) -> None:
        if type(enabled) is not bool:
            raise AuthError("Round-robin must be on or off.")
        with self._locked():
            data = self.load()
            if data.get("round_robin") is not enabled:
                data["round_robin"] = enabled
                data.pop("last_assigned", None)
                self.save(data)

    def has_any_login(self) -> bool:
        return any(_ready(acct) for acct in self.load()["accounts"].values())

    def default_account(self, *, legacy: bool = False) -> str | None:
        """Never lose a pre-picker conversation's registration on logout or expiry."""
        data = self.load()
        key = data.get("legacy_account", data["active"]) if legacy else data["active"]
        acct = data["accounts"].get(key)
        if not acct or (not legacy and not _ready(acct)):
            return None
        return _account_id(key, acct)

    @staticmethod
    def _next(data: dict[str, Any]) -> str | None:
        records = data["accounts"]
        if data.get("round_robin") is not True:
            return data["active"] if _ready(records.get(data["active"])) else None
        # Find the cursor before filtering: signing out the last account must not restart the cycle.
        keys = list(records)
        last = data.get("last_assigned")
        start = keys.index(last) + 1 if last in keys else 0
        if last not in keys and _ready(records.get(data["active"])):
            start = keys.index(data["active"])
        return next((k for k in keys[start:] + keys[:start] if _ready(records[k])), None)

    def new_account(self, *, expected: str | None = None, rotating: bool | None = None) -> str | None:
        """Only creation advances the cursor. Validate browser previews under the same lock as allocation."""
        with self._locked():
            data = self.load()
            key = self._next(data)
            ident = _account_id(key, data["accounts"][key]) if key is not None else None
            if ((rotating is not None and rotating != (data.get("round_robin") is True))
                    or (expected is not None and expected != (ident or ""))):
                raise AuthError("The account changed. Check the account picker and try again.")
            if key is not None and data.get("round_robin") is True:
                data["last_assigned"] = key
                self.save(data)
            return ident

    def api_keys(self) -> dict[str, str]:
        """API keys saved with `freehand login <provider>`, each under the name of the environment variable it
        stands in for (OPENAI_API_KEY, ANTHROPIC_API_KEY, ...)."""
        try:
            keys = self.load().get("api_keys")
        except (OSError, ValueError):
            return {}
        return {k: v for k, v in keys.items() if isinstance(v, str) and v} if isinstance(keys, dict) else {}

    def set_api_key(self, name: str, value: str | None) -> bool:
        """Save a key under *name*, or remove it with None. Returns whether anything changed."""
        with self._locked():
            data = self.load()
            keys = data.get("api_keys") if isinstance(data.get("api_keys"), dict) else {}
            if value is None and name not in keys:
                return False
            if value is None:
                keys.pop(name)
            else:
                keys[name] = value
            data["api_keys"] = keys
            self.save(data)
            return True

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        """Serialize refreshes across processes: refresh tokens rotate, and a race invalidates one of them."""
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        with open(self.root / "auth.lock", "a") as f:
            _osutil.lock(f)
            try:
                yield
            finally:
                _osutil.unlock(f)

    def access_token(self, force_refresh: bool = False, timeout: float = 60) -> str:
        """A valid access token for the active account, refreshing it when it is near expiry (or when forced)."""
        data = self.load()
        key = self._key(data, self.account)
        acct = data["accounts"].get(key)
        hint = (f"run `freehand login --account {self.account}`" if self.account and acct else "run `freehand login`")
        if not _ready(acct):
            raise NeedLogin(f"not signed in with ChatGPT or plan usage not enabled; {hint}")
        ident = _account_id(key, acct)
        if not force_refresh and float(acct.get("expires_at") or 0) - REFRESH_MARGIN_S > time.time():
            return acct["access_token"]
        seen = acct.get("access_token")
        with self._locked():
            data = self.load()                       # another process may have refreshed while we waited
            acct = data["accounts"].get(key)
            if not _ready(acct) or _account_id(key, acct) != ident:
                raise NeedLogin(f"the selected ChatGPT account needs authorization; {hint}")
            fresh = float(acct.get("expires_at") or 0) - REFRESH_MARGIN_S > time.time()
            if fresh and (not force_refresh or acct.get("access_token") != seen):
                return acct["access_token"]
            try:
                token = post_form(f"{auth_base()}/api/accounts/oauth/token", {
                    "grant_type": "refresh_token", "client_id": acct["client_id"],
                    "refresh_token": acct["refresh_token"], "resource": RESOURCE},
                    timeout=timeout)                # no scope: keep the grant
            except urllib.error.HTTPError as exc:
                code = error_code(exc.read().decode("utf-8", "replace"))
                if code in TERMINAL_REFRESH_ERRORS:
                    _clear_tokens(acct)
                    self.save(data)
                    raise NeedLogin(f"the ChatGPT sign-in is no longer valid ({code}); {hint}") from None
                raise AuthError(f"token refresh failed (HTTP {exc.code}, {code or 'no error code'})") from None
            except (urllib.error.URLError, TimeoutError, ConnectionError, ValueError) as exc:
                raise AuthError(f"token refresh failed ({exc.__class__.__name__})") from None
            _apply_token_response(acct, token)
            self.save(data)
            if not _ready(acct):
                raise NeedLogin(f"ChatGPT plan usage is no longer enabled; {hint}")
            return acct["access_token"]


def _clear_tokens(acct: dict[str, Any]) -> None:
    for key in ("access_token", "refresh_token", "id_token", "expires_at"):
        acct.pop(key, None)


def _apply_token_response(acct: dict[str, Any], token: dict[str, Any]) -> None:
    """Replace access token, expiry, scopes and (rotated) refresh token together."""
    for field in ("access_token", "refresh_token", "expires_in"):
        if not token.get(field):
            raise AuthError(f"token response is missing {field}")
    scopes = str(token.get("scope") or "").split() or acct.get("scopes") or []
    acct.update(access_token=token["access_token"], refresh_token=token["refresh_token"],
                token_type=token.get("token_type") or "Bearer", expires_at=time.time() + float(token["expires_in"]),
                scopes=scopes, plan_usage=PLAN_SCOPE in scopes, saved_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
    if token.get("id_token"):
        acct["id_token"] = token["id_token"]


# ----------------------------------------------------------------------------------------------------------------- #
class _Callback:
    """Loopback listener for the browser redirect. It is started before the browser opens."""

    def __init__(self, state: str, port: int) -> None:
        self.state = state
        self.result: dict[str, str] = {}
        self.done = threading.Event()
        cb = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a: Any) -> None:
                pass

            def _page(self, status: int, text: str) -> None:
                body = (f"<!doctype html><meta charset=utf-8><title>Freehand</title>"
                        f"<body style='font-family:system-ui;padding:3em'><p>{text}</p></body>").encode()
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                url = urllib.parse.urlsplit(self.path)
                if url.path != CALLBACK_PATH:
                    self._page(404, "Not found.")
                    return
                q = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
                if q.get("state") != cb.state:              # validate state before anything else
                    self._page(400, "This sign-in link does not match the pending Freehand sign-in.")
                    return
                if q.get("error"):
                    self._page(400, "ChatGPT was not connected. You can close this window.")
                elif not q.get("code"):
                    self._page(400, "The callback did not contain an authorization code.")
                    q = {"error": "missing_code"}
                else:
                    # The code still has to be exchanged and the account saved after this callback.
                    self._page(200, "You can close this window. Return to Freehand to check your sign-in status.")
                cb.result = q
                cb.done.set()

        try:
            self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        except OSError:
            if port == 0:
                raise
            self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)   # only the port may vary
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def redirect_uri(self) -> str:
        return f"http://127.0.0.1:{self.port}{CALLBACK_PATH}"   # 127.0.0.1, never localhost

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def check_id_token(id_token: str, client_id: str, nonce: str) -> dict[str, Any]:
    """Validate the ID token's claims. It comes straight from the token endpoint over TLS, which OpenID Connect Core
    (3.1.3.7) accepts in place of checking the signature; the standard library has no RS256 verifier."""
    claims = jwt_claims(id_token)
    aud = claims.get("aud")
    if claims.get("iss") != auth_base():
        raise AuthError("ID token issuer does not match")
    if client_id not in (aud if isinstance(aud, list) else [aud]):
        raise AuthError("ID token audience does not match the issued client ID")
    if float(claims.get("exp") or 0) < time.time() - 60:
        raise AuthError("ID token has expired")
    if claims.get("nonce") != nonce:
        raise AuthError("ID token nonce does not match this sign-in")
    if not claims.get("sub"):
        raise AuthError("ID token has no subject")
    return claims


def login(store: Store, *, new_account: bool = False, make_default: bool = False, port: int = DEFAULT_PORT,
          open_browser: Callable[[str], Any] | None = None, notify: Callable[[str], Any] = print,
          timeout: float = 600) -> tuple[dict[str, Any], bool]:
    """Run the browser sign-in. Returns (account record with its local ID, first_sign_in)."""
    host_id = store.host_id()
    existing = None if new_account else store.active()
    if store.account is not None and (new_account or not existing):
        raise AuthError("Choose a saved registration or add a new account, not both.")
    reauth = bool(existing and existing.get("client_id"))
    client_id = existing["client_id"] if reauth else DYNAMIC_CLIENT_ID
    verifier = b64url(secrets.token_bytes(32))
    state, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    cb = _Callback(state, port)
    try:
        params = {"client_id": client_id, "response_type": "code", "redirect_uri": cb.redirect_uri,
                  "scope": SCOPE, "resource": RESOURCE, "state": state, "nonce": nonce,
                  "code_challenge": b64url(hashlib.sha256(verifier.encode()).digest()),
                  "code_challenge_method": "S256", "ext_agent_host_id": host_id}
        if reauth:
            if existing.get("email"):
                params["login_hint"] = existing["email"]
        else:
            params["agent_name_hint"] = AGENT_NAME          # first registration only
        url = f"{auth_base()}/api/accounts/authorize?{urllib.parse.urlencode(params)}"
        notify(f"Continue with ChatGPT in your browser. If it does not open, visit:\n{url}")
        if open_browser is None:
            import webbrowser
            open_browser = webbrowser.open
        open_browser(url)
        if not cb.done.wait(timeout):
            raise AuthError("timed out waiting for the browser sign-in")
        result = cb.result
    finally:
        cb.close()
    if result.get("error"):
        raise AuthError(f"ChatGPT sign-in was not completed ({result['error']})")
    issued = result.get("client_id")
    if reauth:
        if issued and issued != client_id:
            raise AuthError("the callback returned a different client ID than this registration; not saved")
        issued = client_id
    elif not issued or issued == DYNAMIC_CLIENT_ID:
        raise AuthError("registration incomplete: the callback did not contain an issued client ID")
    try:
        token = post_form(f"{auth_base()}/api/accounts/oauth/token", {
            "grant_type": "authorization_code", "client_id": issued, "code": result["code"],
            "code_verifier": verifier, "redirect_uri": cb.redirect_uri, "resource": RESOURCE})
    except urllib.error.HTTPError as exc:
        code = error_code(exc.read().decode("utf-8", "replace"))
        raise AuthError(f"code exchange failed (HTTP {exc.code}, {code or 'no error code'}); run `freehand login` again") from None
    if not token.get("id_token"):
        raise AuthError("token response did not contain an ID token")
    claims = check_id_token(token["id_token"], issued, nonce)
    if reauth and existing.get("subject") and claims["sub"] != existing["subject"]:
        raise AuthError("signed in as a different account; use `freehand login --new-account` to add it")
    # The browser may have been open for minutes. Merge only this verified registration, under the
    # same lock as refresh, logout, allocation and API-key changes. A second workspace can share a subject.
    with store._locked():
        data = store.load()
        records = data["accounts"]
        sub = claims["sub"]
        key = next((k for k, v in records.items()
                    if v.get("subject") == sub and v.get("client_id") == issued), None)
        if reauth and key is None:
            raise AuthError("The selected ChatGPT registration changed during sign-in. Try again.")
        first = key is None
        if first:
            key = sub if sub not in records else uuid.uuid4().hex
        acct = records.setdefault(key, {})
        acct.update(subject=sub, email=claims.get("email"), issuer=claims.get("iss"),
                    client_id=issued, ext_agent_host_id=host_id)
        _apply_token_response(acct, token)
        # A completed sign-in can repair a stranded default. Never pick another registration on
        # logout, expiry or session startup, or override a usable default chosen while the browser was open.
        active = records.get(data["active"])
        if active is None or (_ready(acct) and (make_default or not _ready(active))):
            store._set_default(data, key)
        store.save(data)
    return {**acct, "id": _account_id(key, acct)}, first


def logout(store: Store) -> bool:
    """Revoke the refresh token, then clear the tokens. Keeps the issued client ID and the host ID.
    Returns whether revocation was confirmed."""
    with store._locked():
        data = store.load()
        acct = data["accounts"].get(store._key(data, store.account))
        if not acct or not acct.get("refresh_token"):
            return True
        revoked = _revoke(acct)
        _clear_tokens(acct)
        store.save(data)
        return revoked


def _revoke(acct: dict[str, Any]) -> bool:
    revoked = False
    for attempt in range(3):
        try:
            endpoint = get_json(f"{auth_base()}/.well-known/openid-configuration")["revocation_endpoint"]
            post_form(endpoint, {"token": acct["refresh_token"], "token_type_hint": "refresh_token",
                                 "client_id": acct["client_id"]})
            revoked = True
            break
        except urllib.error.HTTPError as exc:
            if exc.code < 500:
                break
        except (urllib.error.URLError, TimeoutError, ConnectionError, ValueError, KeyError):
            pass
        time.sleep(1.0 * (attempt + 1))
    return revoked


def list_models(token: str, api_base: str = RESOURCE, timeout: float = 5) -> list[dict[str, Any]]:
    """Models this credential may use, in the server's order. Plan sign-in returns {"models": [...]} with slug,
    display_name and visibility (show only "list"); an API key returns the standard {"data": [{"id": ...}]}."""
    data = get_json(f"{api_base.rstrip('/')}/models", token, timeout=timeout)
    if isinstance(data.get("models"), list):
        return [{"slug": m.get("slug"), "name": m.get("display_name") or m.get("slug")}
                for m in data["models"] if m.get("visibility", "list") == "list" and m.get("slug")]
    return [{"slug": m.get("id"), "name": m.get("id")} for m in data.get("data") or [] if m.get("id")]


# ---- Google Cloud (Vertex AI) -------------------------------------------------------------------------------------- #
# Vertex AI takes no API key: requests carry an access token from the person's Google sign-in (Application Default
# Credentials: `gcloud auth application-default login`, a service account's file, or the metadata server of a Google
# machine). Google's own library reads and refreshes it; it is an optional dependency, imported only here, so that
# this module still imports with nothing but the standard library.
GOOGLE_INSTALL = "Vertex AI needs Google's sign-in library: pip install 'freehand-ai[vertex]'"
GOOGLE_LOGIN = "Not signed in to Google Cloud. Run `gcloud auth application-default login`."
GOOGLE_SCOPES = ("https://www.googleapis.com/auth/cloud-platform",)
_google: dict[str, Any] = {}
_google_lock = threading.Lock()


def google_credentials_file() -> Path | None:
    """Where Application Default Credentials are kept on this machine, when they are; None on a Google machine that
    has only its metadata server."""
    named = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    if named:
        return Path(named).expanduser()
    if os.environ.get("CLOUDSDK_CONFIG"):                 # as google-auth does: named first, on Windows too
        root = Path(os.environ["CLOUDSDK_CONFIG"])
    elif os.name == "nt":
        root = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "gcloud"
    else:
        root = Path.home() / ".config" / "gcloud"
    found = root / "application_default_credentials.json"
    return found if found.is_file() else None


def google_installed() -> bool:
    """Whether Google's sign-in library is there to import (`freehand-ai[vertex]`), without importing it."""
    try:
        return importlib.util.find_spec("google.auth") is not None
    except (ImportError, ValueError):       # no "google" package at all, or one without a spec
        return False


def google_problem() -> str | None:
    """Why there is no Google sign-in to use, in words for the person; None when there seems to be one. Reads files
    only: whether the sign-in still works is learned when a token is asked for."""
    if not google_installed():
        return GOOGLE_INSTALL
    if os.environ.get("GOOGLE_APPLICATION_CREDENTIALS") and not google_credentials_file().is_file():
        return f"GOOGLE_APPLICATION_CREDENTIALS names {google_credentials_file()}, which does not exist."
    return None if google_credentials_file() else GOOGLE_LOGIN


def google_token(force_refresh: bool = False) -> str:
    """An access token from the Google sign-in, refreshed when it is about to expire (they last an hour) or when
    *force_refresh* (the service refused the last one). NeedLogin when there is none to use; AuthError when Google
    could not be reached, which is worth retrying."""
    try:
        import google.auth
        import google.auth.exceptions
        import google.auth.transport.requests
    except ImportError:
        raise NeedLogin(GOOGLE_INSTALL) from None
    with _google_lock:
        try:
            creds = _google.get("credentials")
            if creds is None:
                creds, _ = google.auth.default(scopes=list(GOOGLE_SCOPES))
                _google["credentials"] = creds
            if force_refresh or not creds.valid or not creds.token:
                creds.refresh(google.auth.transport.requests.Request())
        except google.auth.exceptions.DefaultCredentialsError:
            raise NeedLogin(GOOGLE_LOGIN) from None
        except google.auth.exceptions.RefreshError as exc:
            _google.clear()                 # a revoked or expired sign-in: read it again once the person renews it
            raise NeedLogin(f"The Google sign-in could not be refreshed ({exc}). Run "
                            "`gcloud auth application-default login`.") from None
        except google.auth.exceptions.TransportError as exc:
            raise AuthError(f"Google's sign-in service could not be reached: {exc}") from None
        return str(creds.token)
