#!/usr/bin/env python3
"""Pasarela sobre engram: claves por persona, API REST, MCP por HTTP y dashboard.

Solo biblioteca estándar. engram queda escuchando en 127.0.0.1 y nunca se publica.
"""
import argparse
import json
import os
import signal
import sys
import threading
import time
from datetime import date
from pathlib import Path
from urllib.error import URLError

from acl import AclMixin
from audit import AuditMixin
from backup import backup, restore
from bridge import Bridge, KNOWN
from engram import TYPES, ApiError, Engram, NAME, public, scope_params, singular
from keys import add_key, digest, load_keys, rotate_key, save_keys, set_projects  # noqa: F401 (test.py usa digest desde aquí)
from limits import Limiter, parse_networks, parse_rate
from sensitive import disabled, scan as scan_data
from tools import ToolsMixin
from web import make_server


class App(AclMixin, AuditMixin, ToolsMixin):
    def __init__(self, data, default_project="general", mcp=False, dashboard=False, deny=(),
                 rate_limit="60/min", trusted_proxies=()):
        self.data = Path(data).resolve()
        self.deny = set(deny)  # herramientas que esta instancia no ofrece a nadie
        self.audit_lock = threading.Lock()
        self.limits = Limiter(parse_rate(rate_limit), 20)
        self.trusted = parse_networks(",".join(trusted_proxies)) if trusted_proxies else []
        self.used = {}  # último uso por clave; se vuelca a keys-usage.json cada 5 minutos, no en cada petición
        self.flushed = 0.0
        self.default_project = default_project
        self.mcp = mcp
        self.dashboard = dashboard
        self.engram = Engram(self.data)
        self.bridge = Bridge(self.engram.binary, self.engram.home, default_project)

    def close(self):
        self.bridge.close()
        self.engram.close()

    def health(self):
        """Problemas que impiden servir. El puente MCP no cuenta: se relanza solo en la siguiente llamada."""
        if self.engram.process.poll() is not None:
            return ["engram serve terminó"]
        try:
            self.engram.opener.open(self.engram.base + "/health", timeout=2).close()
        except (URLError, OSError):
            return ["engram serve no responde"]
        return []

    def session(self, user, project):
        """Registra el proyecto (engram solo acepta proyectos con contexto conocido) y devuelve la sesión del día."""
        session = f"api-{user}-{project}-{date.today():%Y%m%d}"
        try:
            self.engram.call("POST", "/sessions", body={"id": session, "project": project})
        except ApiError as error:
            if error.status != 409:
                raise
        return session

    def _list(self, path, params):
        try:
            return [public(o) for o in self.engram.call("GET", path, params) or []]
        except ApiError as error:
            if error.status == 404:
                return []
            raise

    def _scoped(self, user, project, limit, fetch):
        """Sin proyecto, una clave acotada consulta solo los suyos y junta los resultados."""
        scope = self.scope(user)
        if project:
            self.check_project(user, project)
        if project or scope is None:
            return fetch(project)
        merged = [m for p in sorted(scope) for m in fetch(p)]
        merged.sort(key=lambda m: m["id"] or 0, reverse=True)
        return merged[:scope_params(None, limit)["limit"]]

    def search(self, user, query, project=None, limit=None):
        if not isinstance(query, str) or not query.strip():
            raise ApiError(400, "falta el texto a buscar")
        for text in dict.fromkeys((query, singular(query))):  # FTS5 no reconoce plurales: si no hay nada, sin ellos
            found = self._search(user, text, project, limit)
            if found:
                return found
        return []

    def _search(self, user, text, project, limit):
        scope = self.scope(user)
        if project:
            self.check_project(user, project)
        if project or scope is None:
            return self._list("/search", dict(scope_params(project, limit), q=text))
        hits = []
        for p in sorted(scope):  # una consulta por proyecto del alcance, y se ordena por la relevancia de engram
            try:
                hits += self.engram.call("GET", "/search", dict(scope_params(p, limit), q=text)) or []
            except ApiError as error:
                if error.status != 404:
                    raise
        hits.sort(key=lambda o: o.get("rank") or 0)  # bm25: menor es más relevante
        return [public(o) for o in hits[:scope_params(None, limit)["limit"]]]

    def recent(self, user, project=None, limit=None):
        return self._scoped(user, project, limit,
                            lambda p: self._list("/observations/recent", scope_params(p, limit)))

    def get(self, ident, user=None):
        if not str(ident).isdigit():
            raise ApiError(400, "id inválido")
        try:
            memory = public(self.engram.call("GET", f"/observations/{int(ident)}"), preview=False)
        except ApiError as error:
            if error.status == 404:
                raise ApiError(404, f"no existe la memoria #{int(ident)}") from None
            raise
        if user is not None:
            self.check_visible(user, memory)
        return memory

    def stats(self, user):
        stats = self.engram.call("GET", "/stats", {"all_projects": "true"})
        scope = self.scope(user)
        if scope is None:
            return stats
        return {"projects": [p for p in stats.get("projects") or [] if p in scope]}

    def save(self, user, role, args):
        if not self.permits(role, "mem_save"):
            raise ApiError(403, "tu clave no permite guardar")
        title, content = args.get("title"), args.get("content")
        kind = args.get("type") or "manual"
        project = args.get("project") or self.default_project
        topic = args.get("topic_key") or ""
        if not isinstance(title, str) or not 0 < len(title.strip()) <= 200:
            raise ApiError(400, "title es obligatorio (máximo 200 caracteres)")
        if not isinstance(content, str) or not 0 < len(content.strip()) <= 20000:
            raise ApiError(400, "content es obligatorio (máximo 20000 caracteres)")
        if kind not in TYPES:
            raise ApiError(400, "type debe ser uno de: " + ", ".join(TYPES))
        if not isinstance(project, str) or not NAME.fullmatch(project):
            raise ApiError(400, "proyecto inválido (a-z 0-9 _ -)")
        if not isinstance(topic, str) or len(topic) > 120:
            raise ApiError(400, "topic_key inválido")
        self.check_project(user, project)
        self.reject_secrets(title, content, topic)
        topic = self.own_topic(user, role, topic)
        session = self.session(user, project)
        # El autor lo pone el servidor según la clave; el cliente no puede elegirlo.
        result = self.engram.call("POST", "/observations", body={
            "session_id": session, "project": project, "scope": "project", "type": kind,
            "title": title.strip(), "content": content.strip(), "topic_key": topic,
            "tool_name": f"autor:{user}", "capture_prompt": False,
        })
        return {"id": result.get("id"), "project": project, "author": user}


def watch_engram(app):
    """Si engram serve muere, la pasarela sale: Docker (restart: unless-stopped) levanta el contenedor entero."""
    while True:
        time.sleep(10)
        if app.engram.process.poll() is not None:
            print("engram serve terminó; salgo para que me reinicien", file=sys.stderr, flush=True)
            os._exit(1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve", help="arrancar una instancia")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, required=True)
    serve.add_argument("--default-project", default="general")
    serve.add_argument("--mcp", action="store_true")
    serve.add_argument("--dashboard", action="store_true")
    serve.add_argument("--deny", default="", help="herramientas que no se ofrecen, separadas por comas")
    serve.add_argument("--rate-limit", default="60/min", help="peticiones por clave, con ráfagas de hasta 20")
    serve.add_argument("--trusted-proxy", default="",
                       help="redes (CIDR, separadas por comas) cuyo X-Forwarded-For se acepta, p. ej. la de Caddy")
    key = commands.add_parser("key", help="gestionar claves")
    key.add_argument("action", choices=("add", "revoke", "list", "projects", "rotate"))
    key.add_argument("name", nargs="?")
    key.add_argument("role", nargs="?", default="read",
                     help="rol; con `key projects NOMBRE a,b` aquí van los proyectos")
    key.add_argument("--projects", help="proyectos permitidos, separados por comas, o * para todos "
                                        "(obligatorio salvo en admin)")
    key.add_argument("--expires", default="90d",
                     help="vencimiento de la clave: 90d, 180d... o never (solo admin); por defecto 90d")
    copy = commands.add_parser("backup", help="respaldar base, claves y registro en un .tar.gz")
    copy.add_argument("target", type=Path)
    back = commands.add_parser("restore", help="restaurar un respaldo en una carpeta de datos vacía")
    back.add_argument("archive", type=Path)
    scan = commands.add_parser("scan", help="listar (id y categoría, sin contenido) lo sensible que ya está guardado")
    for sub in (serve, key, copy, back, scan):
        sub.add_argument("--data", type=Path, required=True)
    args = parser.parse_args()

    try:
        if args.command == "backup":
            backup(args.data, args.target)
        elif args.command == "scan":
            found = scan_data(args.data)
            for kind, ident, category in found:
                print(kind, ident, category)
            print(f"{len(found)} con datos sensibles", file=sys.stderr)
        elif args.command == "restore":
            restore(args.archive, args.data)
        elif args.command == "key":
            keys = load_keys(args.data)
            if args.action == "list":
                try:
                    usage = json.loads((args.data / "keys-usage.json").read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    usage = {}
                for name, entry in keys.items():
                    print(name, entry["role"], ",".join(entry.get("projects") or ["(ninguno)"]),
                          "vence " + (entry.get("expires") or "nunca"),
                          "último uso " + usage.get(name, "sin registro"))
            elif not args.name:
                parser.error("falta el nombre")
            elif args.action == "add":
                print(add_key(args.data, args.name, args.role, args.projects, args.expires))
            elif args.action == "rotate":
                print(rotate_key(args.data, args.name, args.expires))
            elif args.action == "projects":
                set_projects(args.data, args.name, args.role)
            elif keys.pop(args.name, None):
                save_keys(args.data, keys)
            else:
                raise ValueError(f"no existe la clave de {args.name}")
        else:
            deny = [t for t in args.deny.split(",") if t]
            unknown = [t for t in deny if t not in KNOWN]
            if unknown:
                raise ValueError("--deny: herramientas desconocidas: " + ", ".join(unknown))
            if disabled(args.data):  # ValueError si rules.json está roto: el servidor no arranca a medias
                print("aviso: categorías que se dejan pasar (rules.json): " + ", ".join(sorted(disabled(args.data))),
                      file=sys.stderr, flush=True)
            sin = [n for n, e in load_keys(args.data).items() if e["role"] != "admin" and not e.get("projects")]
            if sin:
                print("aviso: claves sin proyectos (no ven nada hasta `key projects NOMBRE a,b`): "
                      + ", ".join(sin), file=sys.stderr, flush=True)
            sin = [n for n, e in load_keys(args.data).items() if e["role"] != "admin" and not e.get("expires")]
            if sin:
                print("aviso: claves sin vencimiento (`key rotate NOMBRE` les pone uno): " + ", ".join(sin),
                      file=sys.stderr, flush=True)
            app = App(args.data, args.default_project, args.mcp, args.dashboard, deny, args.rate_limit,
                      [n for n in args.trusted_proxy.split(",") if n.strip()])
            signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
            threading.Thread(target=watch_engram, args=(app,), daemon=True).start()
            try:
                server = make_server(app, args.host, args.port)
                print(f"escuchando en http://{args.host}:{args.port}", flush=True)
                server.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                app.close()
    except (ValueError, RuntimeError) as error:
        sys.exit(f"error: {error}")


if __name__ == "__main__":
    main()
