"""Puente hacia `engram mcp` (stdio): ofrece por HTTP las herramientas oficiales de engram, con permisos por rol.

Solo biblioteca estándar. Comparte la base con `engram serve` (el uso normal de engram: MCP más daemon).
"""
import json
import os
import queue
import subprocess
import threading

# Herramientas por nivel mínimo de clave: read < write < admin. Las 27 de `engram mcp` 3.7 y 3.8 (mismo inventario por defecto).
READ = {"mem_search", "mem_context", "mem_get_observation", "mem_timeline", "mem_stats",
        "mem_list_projects", "mem_search_prompts", "mem_suggest_topic_key", "mem_current_project"}
WRITE = {"mem_save", "mem_update", "mem_pin", "mem_unpin", "mem_save_prompt", "mem_session_start",
         "mem_session_end", "mem_session_summary", "mem_session_finalize", "mem_capture_passive",
         "mem_review", "mem_judge", "mem_judge_many", "mem_compare"}
ADMIN = {"mem_delete", "mem_consolidate", "mem_merge_projects", "mem_doctor"}  # borran, fusionan o miran el servidor
KNOWN = READ | WRITE | ADMIN
RANK = {"read": 0, "write": 1, "admin": 2}
LOCAL_ONLY = ("cwd", "directory")  # rutas del servidor: no significan nada para un cliente remoto


def level(name):
    return "read" if name in READ else "write" if name in WRITE else "admin"


# Rol mínimo para personas no técnicas: buscar, leer, guardar y corregir lo propio.
CONTRIBUIR = {"mem_search", "mem_context", "mem_get_observation", "mem_save", "mem_update"}
ROLES = ("read", "write", "admin", "contribuir")


def allowed(role, name):
    if name not in KNOWN:
        return False
    if role == "contribuir":
        return name in CONTRIBUIR
    return RANK.get(role, -1) >= RANK[level(name)]


def clean_schema(tool):
    schema = json.loads(json.dumps(tool.get("inputSchema") or {"type": "object"}))
    for field in LOCAL_ONLY:
        schema.get("properties", {}).pop(field, None)
    schema["required"] = [r for r in schema.get("required", []) if r not in LOCAL_ONLY]
    return {**tool, "inputSchema": schema}


class Bridge:
    """Un proceso `engram mcp` de larga vida; las llamadas se serializan con un candado."""

    def __init__(self, binary, home, project):
        self.cmd = [binary, "mcp", "--project", project]
        self.home = str(home)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("ENGRAM_")}
        self.env["ENGRAM_DATA_DIR"] = self.home
        self.lock = threading.Lock()
        self.process = None
        self.lines = None
        self.counter = 0
        self.catalog = None

    @staticmethod
    def _pump(process, lines):
        for line in process.stdout:
            lines.put(line)
        lines.put(None)

    def _kill(self):
        if self.process and self.process.poll() is None:
            self.process.kill()
        self.process = None

    def _send(self, message):
        self.process.stdin.write((json.dumps(message) + "\n").encode())
        self.process.stdin.flush()

    def _request(self, method, params=None, timeout=60):
        self.counter += 1
        wanted = self.counter
        message = {"jsonrpc": "2.0", "id": wanted, "method": method}
        if params is not None:
            message["params"] = params
        self._send(message)
        while True:
            try:
                line = self.lines.get(timeout=timeout)
            except queue.Empty:
                self._kill()  # la siguiente llamada arranca uno limpio
                raise RuntimeError("engram mcp no respondió a tiempo") from None
            if line is None:
                self.process = None
                raise RuntimeError("engram mcp se cerró")
            try:
                reply = json.loads(line)
            except ValueError:
                continue  # texto suelto en stdout: no es una respuesta
            if isinstance(reply, dict) and reply.get("id") == wanted:
                return reply

    def _ready(self):
        if self.process and self.process.poll() is None:
            return
        self.process = subprocess.Popen(self.cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, env=self.env, cwd=self.home)
        self.lines = queue.Queue()
        threading.Thread(target=self._pump, args=(self.process, self.lines), daemon=True).start()
        self._request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                     "clientInfo": {"name": "engram-equipo", "version": "1.0.0"}}, timeout=30)
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def tools(self):
        """Herramientas oficiales (sin las rutas del servidor), en caché tras la primera lectura."""
        with self.lock:
            if self.catalog is None:
                self._ready()
                listed = self._request("tools/list", timeout=30)["result"]["tools"]
                self.catalog = {t["name"]: clean_schema(t) for t in listed if t["name"] in KNOWN}
            return self.catalog

    def call(self, name, arguments):
        """Devuelve (texto, falló). La respuesta se corta si pasa de 1 MiB."""
        with self.lock:
            self._ready()
            reply = self._request("tools/call", {"name": name, "arguments": arguments})
        if "error" in reply:
            return reply["error"].get("message", "error de engram"), True
        result = reply["result"]
        text = "".join(part.get("text", "") for part in result.get("content", []))
        return text[:1 << 20], bool(result.get("isError"))

    def close(self):
        with self.lock:
            if self.process and self.process.poll() is None:
                try:
                    self.process.stdin.close()
                    self.process.wait(timeout=5)
                except (OSError, subprocess.TimeoutExpired):
                    self.process.kill()
            self.process = None
