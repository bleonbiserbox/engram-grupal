"""engram serve propio y lo que se hereda de su API: errores, forma pública de una memoria y búsqueda."""
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener


HERE = Path(__file__).resolve().parent
TYPES = ("decision", "architecture", "bugfix", "pattern", "config", "discovery", "learning", "manual")
MAX_BODY = 65536
NAME = re.compile(r"[a-z0-9_-]{1,64}")


class ApiError(Exception):
    def __init__(self, status, message, retry_after=None):
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


class Engram:
    """Arranca un `engram serve` propio, en un puerto libre y con su propia base."""

    def __init__(self, data):
        binary = os.environ.get("ENGRAM_BIN") or shutil.which("engram")
        if not binary:
            raise RuntimeError("no encuentro engram; define ENGRAM_BIN")
        home = data / "engram"
        home.mkdir(parents=True, exist_ok=True)
        self.binary, self.home = binary, home
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        # Sin variables ENGRAM_* heredadas: nada de sincronizar esta base con otro lado.
        env = {k: v for k, v in os.environ.items() if not k.startswith("ENGRAM_")}
        env["ENGRAM_DATA_DIR"] = str(home)
        # A propósito: con este token engram exige `Authorization: Bearer` en DELETE /sessions|observations|prompts,
        # GET /export y POST /import. La pasarela nunca lo envía, así que esas rutas quedan cerradas para todos y el
        # borrado solo pasa por el puente MCP (con sus permisos y su registro). No lo quites. Ver test.py.
        env["ENGRAM_HTTP_TOKEN"] = secrets.token_urlsafe(32)
        self.base = f"http://127.0.0.1:{port}"
        self.opener = build_opener(ProxyHandler({}))
        self.process = subprocess.Popen([binary, "serve", str(port)], env=env, cwd=str(home))
        for _ in range(150):
            if self.process.poll() is not None:
                break
            try:
                self.opener.open(self.base + "/health", timeout=1).close()
                return
            except (URLError, OSError):
                time.sleep(0.1)
        self.close()
        raise RuntimeError("engram serve no arrancó")

    def call(self, method, path, params=None, body=None):
        url = self.base + path + ("?" + urlencode(params) if params else "")
        payload = None if body is None else json.dumps(body).encode()
        request = Request(url, data=payload, method=method, headers={"Content-Type": "application/json"})
        try:
            with self.opener.open(request, timeout=30) as response:
                return json.loads(response.read() or b"null")
        except HTTPError as error:
            try:
                detail = json.loads(error.read())
            except ValueError:
                detail = {}
            if detail.get("code") == "unknown_project":
                raise ApiError(404, "proyecto sin memorias todavía") from None
            raise ApiError(error.code, detail.get("error", "engram rechazó la petición")) from None
        except (URLError, OSError):
            raise ApiError(503, "engram no responde") from None

    def close(self):
        self.process.terminate()
        try:
            self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.process.kill()


def public(observation, preview=True):
    content = observation.get("content", "")
    if preview and len(content) > 300:
        content = content[:300] + "…"
    author = observation.get("tool_name") or ""
    return {
        "id": observation.get("id"),
        "title": observation.get("title"),
        "type": observation.get("type"),
        "project": observation.get("project"),
        "author": author[len("autor:"):] if author.startswith("autor:") else None,
        "created_at": observation.get("created_at"),
        "updated_at": observation.get("updated_at"),
        "content": content,
    }


def singular(query):
    """Quita el plural a cada palabra (facturas -> factura, acciones -> accion). Aproximado: solo es un reintento."""
    def one(word):
        if len(word) > 4 and re.search(r"[nrldz]es$", word):
            return word[:-2]
        return word[:-1] if len(word) > 3 and word.endswith("s") else word
    return " ".join(one(w) for w in query.split())


def scope_params(project, limit):
    try:
        limit = max(1, min(int(limit or 20), 100))
    except (TypeError, ValueError):
        raise ApiError(400, "limit debe ser un número") from None
    if not project:
        return {"all_projects": "true", "limit": limit}
    if not isinstance(project, str) or not NAME.fullmatch(project):
        raise ApiError(400, "proyecto inválido (a-z 0-9 _ -)")
    return {"project": project, "limit": limit}
