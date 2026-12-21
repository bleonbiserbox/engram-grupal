"""HTTP: rutas, cabeceras y respuestas."""
import ipaddress
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from bridge import KNOWN
from engram import HERE, MAX_BODY, ApiError
from keys import days_left, load_keys


class Handler(BaseHTTPRequestHandler):
    timeout = 30

    def send(self, status, body=None, content_type="application/json; charset=utf-8", extra=()):
        if body is None:
            payload = b""
        elif isinstance(body, bytes):
            payload = body
        else:
            payload = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if getattr(self, "key_days", None) is not None and self.key_days <= 7:
            self.send_header("X-Key-Days-Left", str(self.key_days))
        for header, value in extra:
            self.send_header(header, value)
        self.end_headers()
        self.wfile.write(payload)

    def body(self):
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            raise ApiError(400, "falta Content-Length") from None
        if not 0 <= length <= MAX_BODY:
            raise ApiError(413, "petición demasiado grande")
        try:
            return json.loads(self.rfile.read(length))
        except ValueError:
            raise ApiError(400, "JSON inválido") from None

    def client_ip(self):
        """IP del socket; `X-Forwarded-For` solo se cree si la petición viene de un proxy de confianza (Caddy)."""
        peer = self.client_address[0]
        forwarded = self.headers.get("X-Forwarded-For", "").split(",")[-1].strip()
        try:
            if forwarded and any(ipaddress.ip_address(peer) in net for net in self.server.app.trusted):
                return str(ipaddress.ip_address(forwarded))
        except ValueError:
            pass
        return peer

    def read(self, user, role, name, query, fetch):
        """Una lectura por REST (CLI y dashboard): queda quién, qué proyecto y qué ids devolvió; nunca el texto."""
        app = self.server.app
        shown = {"project": query.get("project")}
        try:
            result = fetch()
        except ApiError as error:
            app.audit_after(user, role, name, shown, f"rechazada {error.status}")
            raise
        rows = result if isinstance(result, list) else [result]
        app.audit_after(user, role, name, shown, "ok", ids=[r.get("id") for r in rows if isinstance(r, dict)])
        return self.send(200, result)

    def route(self, method):
        app = self.server.app
        url = urlsplit(self.path)
        path = url.path
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        if method == "GET" and path == "/health":
            problems = app.health()
            return self.send(503, {"status": "error", "problemas": problems}) if problems \
                else self.send(200, {"status": "ok"})
        if method == "GET" and path == "/cli-auth":  # página de `engram-cli auth`; no da acceso por sí sola
            csp = ("default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                   "form-action http://127.0.0.1:*; frame-ancestors 'none'")
            return self.send(200, (HERE / "cli-auth.html").read_bytes(), "text/html; charset=utf-8",
                             [("Content-Security-Policy", csp), ("Referrer-Policy", "no-referrer")])
        if method == "GET" and app.dashboard and path in ("/", "/dashboard"):
            csp = "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; frame-ancestors 'none'"
            return self.send(200, (HERE / "dashboard.html").read_bytes(), "text/html; charset=utf-8",
                             [("Content-Security-Policy", csp)])
        is_mcp = app.mcp and path == "/mcp"
        if not (is_mcp or path.startswith("/api/")):
            raise ApiError(404, "no existe")
        ip = self.client_ip()
        wait = app.limits.blocked(ip)
        if wait:
            raise ApiError(429, "demasiados intentos con clave inválida; espera un momento", wait)
        try:
            user, role = app.user(self.headers.get("Authorization"))
        except ApiError:
            app.limits.fail(ip)
            raise
        self.key_days = days_left(load_keys(app.data).get(user, {}))
        wait = app.limits.take(user)
        if wait:
            app.audit_after(user, role, "limite", {}, "rechazada 429")
            raise ApiError(429, "demasiadas peticiones con esta clave; espera un momento", wait)
        if is_mcp:
            if method != "POST":
                return self.send(405, {"error": "usa POST"}, extra=[("Allow", "POST")])
            reply = app.rpc(user, role, self.body())
            return self.send(202) if reply is None else self.send(200, reply)
        if method == "POST" and path == "/api/observations":
            args = self.body()
            if not isinstance(args, dict):
                raise ApiError(400, "se esperaba un objeto JSON")
            app.audit(user, role, "mem_save", args, "intento")
            try:
                saved = app.save(user, role, args)
            except ApiError as error:
                app.audit_after(user, role, "mem_save", args, f"rechazada {error.status}",
                                category=getattr(error, "category", None))
                raise
            app.audit_after(user, role, "mem_save", args, "ok", ids=[saved["id"]])
            return self.send(201, saved)
        if method == "POST" and path.startswith("/api/tools/"):
            args = self.body()
            name = path.rsplit("/", 1)[1]
            if not isinstance(args, dict):
                raise ApiError(400, "se esperaba un objeto JSON")
            if name not in KNOWN:
                raise ApiError(404, "herramienta desconocida")
            output, failed = app.call_tool(user, role, name, args)
            try:
                result = json.loads(output)
            except ValueError:
                result = output
            return self.send(200, {"is_error": failed, "result": result})
        if method == "GET":
            if path == "/api/tools":
                return self.send(200, [{"name": t["name"], "description": t.get("description", ""),
                                        "input_schema": t["inputSchema"]} for t in app.tools(user, role)])
            if path == "/api/me":
                return self.send(200, {"name": user, "role": role})
            if path == "/api/search":
                return self.read(user, role, "api_search", query,
                                 lambda: app.search(user, query.get("q"), query.get("project"), query.get("limit")))
            if path == "/api/recent":
                return self.read(user, role, "api_recent", query,
                                 lambda: app.recent(user, query.get("project"), query.get("limit")))
            if path == "/api/stats":
                return self.read(user, role, "api_stats", query, lambda: app.stats(user))
            if path.startswith("/api/observations/"):
                return self.read(user, role, "api_get", query,
                                 lambda: app.get(path.rsplit("/", 1)[1], user))
        raise ApiError(404, "no existe")

    def handle_method(self, method):
        try:
            self.route(method)
        except ApiError as error:
            extra = [("WWW-Authenticate", "Bearer")] if error.status == 401 else []
            if error.retry_after:
                extra.append(("Retry-After", str(error.retry_after)))
            self.send(error.status, {"error": str(error)}, extra=extra)
        except Exception as error:  # sin detalles internos hacia el cliente
            self.log_error("error interno: %r", error)
            self.send(500, {"error": "error interno"})

    def do_GET(self):
        self.handle_method("GET")

    def do_POST(self):
        self.handle_method("POST")


def make_server(app, host, port):
    server = ThreadingHTTPServer((host, port), Handler)
    server.app = app
    return server
