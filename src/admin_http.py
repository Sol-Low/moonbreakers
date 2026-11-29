"""Shared HTTP plumbing for the s72 admin + monitoring APIs (docs/ADMIN_API.md).

Two servers use it:
  - ubernet_stub's /api/v1 gateway (LAN-facing): GETs are open, anything else needs the admin token;
  - each gs_stub's control port (127.0.0.1 only): every call needs the token.

Token: MB_ADMIN_TOKEN, else <MB_DATA_DIR>/admin.token, created (mode 0600) by whichever process needs
it first. Clients send "Authorization: Bearer <token>". Requests served here are never header-logged;
admin writes get a one-line audit entry without the token.

Routes are exact patterns with typed segments ("/players/{id:int}/items"), so an API path can never
fall through to ubernet_stub's substring-matched game routes. Errors: ApiError(status),
mbdata.NotFound -> 404, other mbdata errors and bad input -> 400, anything unexpected -> 500.
"""
import hmac
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import mbdata

TOKEN_ENV = "MB_ADMIN_TOKEN"
TOKEN_FILE = "admin.token"
MAX_BODY = 1 << 20


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


class Raw:
    """A handler result sent as-is (a proxied response)."""
    def __init__(self, status: int, body: bytes):
        self.status = status
        self.body = body


# ── token ─────────────────────────────────────────────────────────────────────────────────
def _read_token(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read().strip() or None
    except OSError:
        return None


def load_token(data_dir, env=None, create=True):
    """The admin token: $MB_ADMIN_TOKEN, else <data_dir>/admin.token (created when `create`)."""
    env = os.environ if env is None else env
    tok = (env.get(TOKEN_ENV) or "").strip()
    if tok:
        return tok
    path = os.path.join(data_dir, TOKEN_FILE)
    tok = _read_token(path)
    if tok or not create:
        return tok
    os.makedirs(data_dir, exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        for _ in range(100):               # another stub won the race and is still writing it
            tok = _read_token(path)
            if tok:
                return tok
            time.sleep(0.02)
        raise ApiError(500, f"{path} exists but is empty")
    tok = secrets.token_urlsafe(24)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(tok + "\n")
    return tok


def token_ok(header, token):
    """True when an Authorization header carries `token` (constant-time compare)."""
    if not token or not header:
        return False
    scheme, _, value = header.partition(" ")
    return scheme.lower() == "bearer" and hmac.compare_digest(value.strip().encode(), token.encode())


# ── requests ──────────────────────────────────────────────────────────────────────────────
_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


def convert(value, typ, name):
    """Coerce a JSON / query value to `typ` (bool, int, float, str); ApiError 400 when it can't."""
    try:
        if typ is bool:
            if isinstance(value, bool):
                return value
            if isinstance(value, (int, float)) and value in (0, 1):
                return bool(value)
            s = str(value).strip().lower()
            if s in _TRUE:
                return True
            if s in _FALSE:
                return False
            raise ValueError(value)
        if typ is int:
            if isinstance(value, bool):
                raise ValueError(value)
            if isinstance(value, float):
                if not value.is_integer():
                    raise ValueError(value)
                return int(value)
            return int(str(value).strip())
        if typ is float:
            if isinstance(value, bool):
                raise ValueError(value)
            return float(value)
        if typ is str:
            if isinstance(value, (dict, list)):
                raise ValueError(value)
            return str(value)
        return value
    except (TypeError, ValueError):
        raise ApiError(400, f"{name}: expected {getattr(typ, '__name__', typ)}, got {value!r}")


_MISSING = object()


class Request:
    def __init__(self, method, path, params, query, body, ip, admin):
        self.method, self.path, self.params = method, path, params
        self.query, self.body, self.ip, self.admin = query, body, ip, admin

    def get(self, name, default=None, typ=None):
        """Optional body field (None / absent -> default)."""
        v = self.body.get(name, _MISSING)
        if v is _MISSING or v is None:
            return default
        return convert(v, typ, name) if typ else v

    def need(self, name, typ=None):
        """Required body field."""
        v = self.body.get(name, _MISSING)
        if v is _MISSING or v is None:
            raise ApiError(400, f"missing field {name!r}")
        return convert(v, typ, name) if typ else v

    def arg(self, name, default=None, typ=str):
        """Optional query-string parameter."""
        v = self.query.get(name)
        if v is None or v == "":
            return default
        return convert(v, typ, name)


# ── routing ───────────────────────────────────────────────────────────────────────────────
_SEG = re.compile(r"\{(\w+)(?::(int|str|path))?\}")
_SEG_RX = {"int": r"-?\d+", "str": r"[^/]+", "path": r".+"}


def _unquote(v):
    return urllib.parse.unquote(v)


class Router:
    """Exact routes: router.get("/players/{id:int}")(handler). handler(req) returns a JSON-able
    value, (status, value), or Raw. admin=None -> token needed for non-GET (or every call when the
    server runs with all_admin)."""

    def __init__(self):
        self._routes = []

    def add(self, method, pattern, fn, admin=None):
        rx, conv, pos = "", {}, 0
        for m in _SEG.finditer(pattern):
            rx += re.escape(pattern[pos:m.start()])
            name, kind = m.group(1), m.group(2) or "str"
            rx += f"(?P<{name}>{_SEG_RX[kind]})"
            conv[name] = int if kind == "int" else _unquote
            pos = m.end()
        rx += re.escape(pattern[pos:])
        self._routes.append((method, re.compile(f"^{rx}$"), conv, fn, admin, pattern))
        return fn

    def route(self, method, pattern, admin=None):
        return lambda fn: self.add(method, pattern, fn, admin)

    def get(self, pattern, admin=None):
        return self.route("GET", pattern, admin)

    def post(self, pattern, admin=None):
        return self.route("POST", pattern, admin)

    def put(self, pattern, admin=None):
        return self.route("PUT", pattern, admin)

    def delete(self, pattern, admin=None):
        return self.route("DELETE", pattern, admin)

    def match(self, method, path):
        other_method = False
        for m, rx, conv, fn, admin, _ in self._routes:
            mo = rx.match(path)
            if not mo:
                continue
            if m != method:
                other_method = True
                continue
            return fn, {k: conv[k](v) for k, v in mo.groupdict().items()}, admin
        if other_method:
            raise ApiError(405, f"{method} not allowed on {path}")
        raise ApiError(404, f"no route {path}")

    def patterns(self):
        return [(m, p, admin) for m, _, _, _, admin, p in self._routes]


# ── serving ───────────────────────────────────────────────────────────────────────────────
def send_json(h, status, obj):
    if isinstance(obj, Raw):
        status, body = obj.status, obj.body
    else:
        body = json.dumps({"ok": True} if obj is None else obj, separators=(",", ":"),
                          default=str).encode()
    h.send_response(status)
    h.send_header("Content-Type", "application/json")
    h.send_header("Content-Length", str(len(body)))
    h.send_header("Cache-Control", "no-store")
    h.end_headers()
    h.wfile.write(body)


def serve(h, router, token, *, prefix="", all_admin=False, audit=None):
    """Answer the request on BaseHTTPRequestHandler `h` (path starting with `prefix`)."""
    status, payload = 200, None
    try:
        parts = urllib.parse.urlsplit(h.path)
        path = parts.path[len(prefix):] if prefix and parts.path.startswith(prefix) else parts.path
        path = path.rstrip("/") or "/"
        length = int(h.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            raise ApiError(413, "request body too large")
        raw = h.rfile.read(length) if length > 0 else b""
        fn, params, admin = router.match(h.command, path)
        if admin is None:
            admin = all_admin or h.command != "GET"
        if admin and not token_ok(h.headers.get("Authorization"), token):
            raise ApiError(401, "admin token required" if token else "admin API disabled: no token")
        body = {}
        if raw.strip():
            try:
                body = json.loads(raw)
            except ValueError:
                raise ApiError(400, "body is not JSON")
            if not isinstance(body, dict):
                raise ApiError(400, "body must be a JSON object")
        query = {k: v[-1] for k, v in urllib.parse.parse_qs(parts.query).items()}
        req = Request(h.command, path, params, query, body, h.client_address[0], admin)
        if audit and h.command != "GET":
            audit(f"[admin] {req.ip} {h.command} {parts.path} {sorted(body)}")
        result = fn(req)
        if isinstance(result, tuple) and len(result) == 2 and isinstance(result[0], int):
            status, payload = result
        else:
            payload = result
    except ApiError as e:
        status, payload = e.status, {"error": e.message}
    except mbdata.NotFound as e:
        status, payload = 404, {"error": f"not found: {e}"}
    except (mbdata.MbDataError, ValueError) as e:
        status, payload = 400, {"error": str(e)}
    except Exception as e:
        status, payload = 500, {"error": f"{type(e).__name__}: {e}"}
        if audit:
            audit(f"[admin] {h.command} {h.path} failed: {type(e).__name__}: {e}")
    try:
        send_json(h, status, payload)
    except OSError:
        pass                                   # client went away


def forward(url, method="GET", body=None, token=None, timeout=5.0):
    """Proxy one call to another API server; its status + body come back as Raw."""
    data = None
    if method != "GET" and body is not None:
        data = body if isinstance(body, (bytes, bytearray)) else json.dumps(body).encode()
    rq = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        rq.add_header("Content-Type", "application/json")
    if token:
        rq.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(rq, timeout=timeout) as r:
            return Raw(r.status, r.read())
    except urllib.error.HTTPError as e:
        try:
            return Raw(e.code, e.read())
        finally:
            e.close()
    except (urllib.error.URLError, OSError) as e:
        raise ApiError(502, f"unreachable: {getattr(e, 'reason', e)}")


def start_server(host, port, router, token, *, all_admin=True, audit=None, name="admin-http",
                 prefix=""):
    """Serve `router` on host:port (under `prefix`) from a daemon thread; returns the server."""
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _serve(self):
            serve(self, router, token, prefix=prefix, all_admin=all_admin, audit=audit)

        do_GET = do_POST = do_PUT = do_DELETE = _serve

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer((host, port), Handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, name=name, daemon=True).start()
    return srv
