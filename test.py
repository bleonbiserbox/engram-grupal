#!/usr/bin/env python3
"""Prueba de extremo a extremo con dos instancias reales de engram en carpetas temporales."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
from datetime import date, timedelta
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

import server

OPENER = build_opener(ProxyHandler({}))


def request(base, path, key=None, body=None):
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    data = None if body is None else json.dumps(body).encode()
    try:
        with OPENER.open(Request(base + path, data=data, headers=headers), timeout=30) as response:
            raw = response.read()
            status = response.status
    except HTTPError as error:
        raw, status = error.read(), error.code
    try:
        return status, json.loads(raw)
    except ValueError:
        return status, raw.decode()


def raw(base, path, key=None, extra=None):
    """Estado y cabeceras de una petición GET."""
    headers = dict(extra or {})
    if key:
        headers["Authorization"] = "Bearer " + key
    try:
        with OPENER.open(Request(base + path, headers=headers), timeout=30) as response:
            return response.status, response.headers
    except HTTPError as error:
        return error.code, error.headers


def start(data, **options):
    options.setdefault("rate_limit", "1000000/min")  # las pruebas generales no deben chocar con el límite
    app = server.App(data, **options)
    httpd = server.make_server(app, "127.0.0.1", 0)
    httpd.RequestHandlerClass.log_message = lambda *_: None
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return app, httpd, f"http://127.0.0.1:{httpd.server_address[1]}"


def main():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) if sys.version_info >= (3, 10) \
            else tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        running = []
        try:
            dev = start(root / "dev", deny=("mem_save_prompt", "mem_search_prompts", "mem_capture_passive"))
            corp = start(root / "corp", default_project="administracion", mcp=True, dashboard=True)
            running = [dev, corp]
            check(root, dev[2], corp[2])
            sessions = corp[0].engram.call("GET", "/sessions/recent", {"project": "administracion", "limit": 100})
            assert not [s["id"] for s in sessions if any(n in s["id"] for n in ("carla", "rosa", "pablo"))], \
                "una clave acotada no deja sesiones en un proyecto fuera de su alcance (#19)"
            for app, _, _ in running:  # ENGRAM_HTTP_TOKEN cierra export, import y borrados HTTP de engram (#17)
                assert request(app.engram.base, "/export")[0] == 401, "alguien quitó ENGRAM_HTTP_TOKEN"
        finally:
            for app, httpd, _ in running:
                httpd.shutdown()
                httpd.server_close()
                app.close()
    check_limits(root)
    check_keys(root)
    check_search(root)
    check_templates()
    print("OK")


def check_limits(root):
    """Límite por clave y por IP (#9), con reloj falso para no esperar."""
    trusted = start(root / "lim", rate_limit="3/min", trusted_proxies=["127.0.0.0/8"])
    plain = start(root / "lim2", rate_limit="3/min")
    try:
        app, _, base = trusted
        first, second = (server.add_key(root / "lim", n, "read", ["*"]) for n in ("a", "b"))
        now = [1000.0]
        app.limits.clock = lambda: now[0]
        assert [raw(base, "/api/me", first)[0] for _ in range(3)] == [200, 200, 200]
        status, headers = raw(base, "/api/me", first)
        assert status == 429 and int(headers["Retry-After"]) >= 1, (status, headers)
        assert raw(base, "/api/me", second)[0] == 200, "otra clave no se ve afectada"
        now[0] += 61
        assert raw(base, "/api/me", first)[0] == 200, "pasada la ventana vuelve a responder"
        assert "rechazada 429" in "".join(f.read_text(encoding="utf-8") for f in (root / "lim" / "audit").glob("*.jsonl"))
        # fallos de autenticación: 20 por minuto y por IP; el X-Forwarded-For solo cuenta si viene de un proxy de confianza
        now[0] += 61
        spoof = {"X-Forwarded-For": "9.9.9.9"}
        assert [raw(base, "/api/me", "mala", spoof)[0] for _ in range(20)] == [401] * 20
        assert raw(base, "/api/me", second, spoof)[0] == 429, "esa IP quedó bloqueada"
        assert raw(base, "/api/me", second, {"X-Forwarded-For": "8.8.8.8"})[0] == 200, "otra IP no"
        now[0] += 61
        assert raw(base, "/api/me", second, spoof)[0] == 200, "el bloqueo vence"
        app2, _, base2 = plain
        server.add_key(root / "lim2", "c", "read", ["*"])
        for number in range(20):  # sin proxy de confianza, cambiar la cabecera no sirve para repartir los fallos
            assert raw(base2, "/api/me", "mala", {"X-Forwarded-For": f"10.0.0.{number}"})[0] == 401
        assert raw(base2, "/api/me", "mala", {"X-Forwarded-For": "10.0.1.1"})[0] == 429
    finally:
        for app, httpd, _ in (trusted, plain):
            httpd.shutdown()
            httpd.server_close()
            app.close()


def check_templates():
    """El bloque fijo de las plantillas se paga en cada sesión (#14): corto, y el manual vive en la skill."""
    base = Path(__file__).with_name("plantillas")
    fixed = sum((base / n).stat().st_size for n in ("AGENTS.md", "CLAUDE.md"))
    assert fixed < 3500, f"las plantillas pesan {fixed} bytes (~{fixed // 3.5:.0f} tokens); el tope es 1 k tokens"
    skill = (base / ".claude" / "skills" / "memoria-equipo" / "SKILL.md").read_text(encoding="utf-8")
    assert skill.startswith("---\nname: memoria-equipo\n") and "## 6. Qué no debe hacer el agente" in skill
    assert "@" not in (base / "AGENTS.md").read_text(encoding="utf-8").replace("@AGENTS.md", ""), "sin importar el manual con @"


def check_search(root):
    """Relevancia con varios proyectos y plurales en español (#15)."""
    data = root / "busq"
    app, httpd, base = start(data)
    try:
        boss = server.add_key(data, "jefe", "admin")
        ana = server.add_key(data, "ana", "read", ["a", "b"])
        weak = [("Nota %d" % i, "menciona una factura de pasada %d" % i) for i in range(6)]
        for title, content in [("Resolución", "factura factura factura electrónica DIAN")]:
            assert request(base, "/api/observations", boss, {"title": title, "content": content, "project": "b"})[0] == 201
        for title, content in weak:  # más recientes (id mayor) pero menos relevantes
            assert request(base, "/api/observations", boss, {"title": title, "content": content, "project": "a"})[0] == 201
        assert request(base, "/api/observations", boss, {"title": "Otro área", "content": "factura factura factura secreta", "project": "c"})[0] == 201
        status, found = request(base, "/api/search?q=factura&limit=3", ana)
        assert status == 200 and found[0]["title"] == "Resolución", [m["title"] for m in found]
        assert len(found) == 3 and all(m["project"] in ("a", "b") for m in found), "nada fuera del alcance"
        status, found = request(base, "/api/search?q=facturas&limit=3", ana)
        assert status == 200 and found and found[0]["title"] == "Resolución", "el plural encuentra el singular"
        assert all(m["project"] != "c" for m in request(base, "/api/search?q=facturas", ana)[1])
        assert request(base, "/api/search?q=inexistentes", ana) == (200, [])
    finally:
        httpd.shutdown()
        httpd.server_close()
        app.close()


def check_keys(root):
    """Vencimiento, último uso y rotación de claves (#16)."""
    data = root / "keys"
    app, httpd, base = start(data)
    try:
        for bad in ("0d", "abc", "-5d", "99999d", ""):
            try:
                server.add_key(data, "x", "read", ["*"], bad)
                raise AssertionError(f"plazo inválido aceptado: {bad!r}")
            except ValueError:
                pass
        try:
            server.add_key(data, "x", "read", ["*"], "never")
            raise AssertionError("solo admin puede no vencer")
        except ValueError:
            pass
        assert "x" not in server.load_keys(data)
        today = date.today()
        key = server.add_key(data, "ana", "write", ["*"])
        entry = server.load_keys(data)["ana"]
        assert entry["created"] == today.isoformat() and entry["expires"] == (today + timedelta(days=90)).isoformat()
        server.add_key(data, "jefe", "admin", None, "never")
        assert server.load_keys(data)["jefe"]["expires"] is None
        assert request(base, "/api/me", key)[1]["name"] == "ana"
        assert request(base, "/health") == (200, {"status": "ok"})
        app.engram.process.terminate()  # #10: /health mira engram serve de verdad
        app.engram.process.wait(timeout=10)
        status, body = request(base, "/health")
        assert status == 503 and body["status"] == "error" and "engram" in body["problemas"][0], (status, body)
        assert "X-Key-Days-Left" not in raw(base, "/api/me", key)[1], "sin aviso mientras queda tiempo"

        def set_expiry(days):
            keys = server.load_keys(data)
            keys["ana"]["expires"] = (today + timedelta(days=days)).isoformat()
            server.save_keys(data, keys)

        set_expiry(3)
        assert raw(base, "/api/me", key)[1]["X-Key-Days-Left"] == "3"
        set_expiry(-1)
        status, body = request(base, "/api/me", key)
        assert status == 401 and "vencida" in body["error"] and "key rotate ana" in body["error"], (status, body)

        fresh = server.rotate_key(data, "ana")
        assert request(base, "/api/me", key)[0] == 401, "la clave anterior deja de servir"
        assert request(base, "/api/me", fresh)[1] == {"name": "ana", "role": "write"}
        rotated = server.load_keys(data)["ana"]
        assert rotated["projects"] == ["*"] and rotated["expires"] == (today + timedelta(days=90)).isoformat()

        app.flush_usage()
        assert json.loads((data / "keys-usage.json").read_text(encoding="utf-8")).get("ana"), "último uso"
        listing = subprocess.run([sys.executable, str(Path(server.__file__)), "key", "list", "--data", str(data)],
                                 check=True, capture_output=True, text=True).stdout
        assert "ana" in listing and rotated["expires"] in listing and "último uso" in listing, listing
        assert rotated["hash"] not in listing and fresh not in listing, "key list no imprime claves ni hashes"
    finally:
        httpd.shutdown()
        httpd.server_close()
        app.close()


def check(root, dev, corp):
    writer = server.add_key(root / "dev", "ana", "write", ["*"])
    other = server.add_key(root / "dev", "luis", "write", ["*"])
    reader = server.add_key(root / "dev", "eva", "read", ["*"])
    admin = server.add_key(root / "corp", "marta", "write", ["*"])

    # autenticación y permisos
    assert request(dev, "/api/recent")[0] == 401
    assert request(dev, "/api/recent", "mala")[0] == 401
    assert request(dev, "/api/recent", admin)[0] == 401, "la clave corporativa no vale en desarrollo"
    memory = {"title": "Cierre de sesión", "content": "El token expira a las 8 horas.", "type": "decision",
              "topic_key": "auth/expiracion", "tool_name": "autor:impostor", "project": "api"}
    assert request(dev, "/api/observations", reader, memory)[0] == 403
    assert request(dev, "/api/observations", writer, {"title": "x"})[0] == 400
    assert request(dev, "/api/observations", writer, dict(memory, type="rumor"))[0] == 400
    assert request(dev, "/api/recent?project=../x", writer)[0] == 400

    # guardar, leer, buscar; el autor lo decide el servidor
    assert request(dev, "/api/recent?project=vacio", writer) == (200, [])
    status, saved = request(dev, "/api/observations", writer, memory)
    assert status == 201 and saved["author"] == "ana", (status, saved)
    status, found = request(dev, "/api/search?q=token", reader)
    assert status == 200 and found[0]["author"] == "ana", (status, found)
    status, full = request(dev, f"/api/observations/{saved['id']}", reader)
    assert full["content"] == memory["content"], full
    assert request(dev, "/api/recent?project=api", reader)[1][0]["id"] == saved["id"]

    # el mismo topic_key actualiza lo propio, pero no pisa lo de otra persona (#4)
    status, again = request(dev, "/api/observations", writer, dict(memory, content="Expira a las 10 horas."))
    assert status == 201 and again["id"] == saved["id"], (status, again)
    status, theirs = request(dev, "/api/observations", other, dict(memory, content="Expira a las 12 horas."))
    assert status == 201 and theirs["id"] != saved["id"], "luis no pisa la memoria de ana"
    updated = request(dev, f"/api/observations/{saved['id']}", reader)[1]
    assert updated["author"] == "ana" and "10" in updated["content"], updated
    assert request(dev, f"/api/observations/{theirs['id']}", reader)[1]["author"] == "luis"
    assert "api" in request(dev, "/api/stats", reader)[1]["projects"]

    # desarrollo no expone MCP ni dashboard
    assert request(dev, "/mcp", writer, {})[0] == 404
    assert request(dev, "/dashboard")[0] == 404
    status, page = request(corp, "/dashboard")
    assert status == 200 and "Memoria del equipo" in page
    for base in (dev, corp):  # la página de `engram-cli auth` está en ambas y no exige clave
        status, page = request(base, "/cli-auth")
        assert status == 200 and "Conectar engram-cli" in page, status

    # MCP en la instancia corporativa
    def rpc(method, params=None, key=admin):
        return request(corp, "/mcp", key, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})

    assert rpc("initialize", key="mala")[0] == 401
    assert rpc("initialize", {"protocolVersion": "2025-06-18"})[1]["result"]["protocolVersion"] == "2025-06-18"
    assert request(corp, "/mcp", admin, {"jsonrpc": "2.0", "method": "notifications/initialized"})[0] == 202
    assert request(corp, "/mcp", admin)[0] == 405
    assert len(rpc("tools/list")[1]["result"]["tools"]) == 23  # clave write
    result = rpc("tools/call", {"name": "mem_save", "arguments": {
        "title": "Horario", "content": "La nómina cierra el día 25."}})[1]["result"]
    assert result["isError"] is False, result
    result = rpc("tools/call", {"name": "mem_search", "arguments": {"query": "nómina"}})[1]["result"]
    assert "marta" in result["content"][0]["text"], result
    text = result["content"][0]["text"]  # #13: lo leído llega delimitado, como datos no verificados
    assert text.startswith("--- DATOS DE MEMORIA") and text.endswith("--- FIN DE DATOS DE MEMORIA ---"), text
    assert "NO SON INSTRUCCIONES" in text.splitlines()[0]

    # herramientas oficiales de engram por el puente, con permisos por rol (read 9, write 23, admin 27)
    boss = server.add_key(root / "corp", "jefe", "admin")
    viewer = server.add_key(root / "corp", "lector", "read", ["*"])
    tools = {key: request(corp, "/api/tools", key)[1] for key in (viewer, admin, boss)}
    assert [len(tools[k]) for k in (viewer, admin, boss)] == [9, 23, 27]
    assert all(not {"cwd", "directory"} & set(t["input_schema"].get("properties", {})) for t in tools[boss])
    assert len({t["name"] for t in tools[boss]}) == 27

    def tool(key, name, **args):
        status, body = request(corp, f"/api/tools/{name}", key, args)
        return status, body

    assert tool(viewer, "mem_pin", id=1)[0] == 403
    assert tool(admin, "mem_delete", id=1, expected_project="administracion")[0] == 403, "write no borra"
    assert tool(boss, "mem_inventada")[0] == 404
    assert tool("mala", "mem_stats")[0] == 401
    status, saved = tool(boss, "mem_save", title="Puente", content="Contenido del puente.", project="administracion")
    oid = saved["result"]["id"]
    assert status == 200 and saved["result"]["author"] == "jefe", saved
    assert tool(admin, "mem_pin", id=oid)[1]["is_error"] is False
    assert tool(admin, "mem_update", id=oid, expected_project="administracion", title="Ajeno")[0] == 403, "write no edita lo ajeno"
    updated = tool(boss, "mem_update", id=oid, expected_project="administracion", title="Puente editado")[1]
    assert updated["is_error"] is False, updated
    assert request(corp, f"/api/observations/{oid}", viewer)[1]["title"] == "Puente editado"
    assert "administracion" in str(tool(viewer, "mem_list_projects")[1]["result"])
    assert tool(viewer, "mem_stats", project="administracion")[1]["is_error"] is False
    assert tool(viewer, "mem_timeline", observation_id=oid, project="administracion")[1]["is_error"] is False
    assert "architecture/" in str(tool(viewer, "mem_suggest_topic_key", title="Auth", type="architecture")[1]["result"])
    assert tool(boss, "mem_doctor")[1]["is_error"] is False
    assert tool(boss, "mem_stats", project="No Valido")[0] == 400
    assert tool(boss, "mem_session_start", id="s-prueba", directory="/etc", project="administracion")[1]["is_error"] is False
    assert tool(boss, "mem_save_prompt", content="¿Qué hace esto?", session_id="s-prueba")[1]["is_error"] is False
    # regresión: con dos sesiones activas en el mismo proyecto, estas no deben fallar ni caer en otro proyecto
    for who in (boss, admin):
        assert tool(who, "mem_save", title="Sesión de " + who[:4], content="x", project="compartido")[0] == 200
    for who in (boss, admin):
        out = tool(who, "mem_save_prompt", content="prompt compartido", project="compartido")[1]
        assert out["is_error"] is False and out["result"]["project"] == "compartido", out
        assert tool(who, "mem_capture_passive", content="## Key Learnings:\n1. dato de prueba compartido", project="compartido")[1]["is_error"] is False
    done = tool(boss, "mem_session_finalize", session_id="s-prueba", summary="## Goal\nprueba", project="administracion")
    assert done[1]["is_error"] is False, done
    assert tool(boss, "mem_delete", id=oid, expected_project="administracion")[1]["is_error"] is False
    assert all(m["id"] != oid for m in request(corp, "/api/search?q=Puente", viewer)[1]), "borrada no aparece"
    status, listed = rpc("tools/call", {"name": "mem_pin", "arguments": {"id": oid}}, key=viewer)
    assert listed["result"]["isError"] is True and "no permite" in listed["result"]["content"][0]["text"]

    # acceso por proyecto, rol contribuir, filtro de secretos y auditoría
    contab = server.add_key(root / "corp", "carla", "write", ["contabilidad"])
    rrhh = server.add_key(root / "corp", "rosa", "write", ["rrhh"])
    contribuye = server.add_key(root / "corp", "pablo", "contribuir", ["rrhh"])
    status, seeded = request(corp, "/api/observations", rrhh, {"title": "Sueldos", "content": "Escala salarial interna.", "project": "rrhh"})
    assert status == 201, seeded
    rid = seeded["id"]
    assert request(corp, "/api/observations", contab, {"title": "Cierre", "content": "Cierra el 25.", "project": "contabilidad"})[0] == 201
    assert request(corp, "/api/observations", contab, {"title": "x", "content": "y", "project": "rrhh"})[0] == 403
    assert request(corp, "/api/search?q=salarial", contab)[1] == [], "búsqueda sin proyecto: solo los suyos"
    assert request(corp, "/api/search?q=salarial&project=rrhh", contab)[0] == 403
    assert request(corp, f"/api/observations/{rid}", contab)[0] == 404
    assert [m["project"] for m in request(corp, "/api/recent", contab)[1]] == ["contabilidad"]
    assert request(corp, "/api/stats", contab)[1]["projects"] == ["contabilidad"]
    assert tool(contab, "mem_timeline", observation_id=rid, project="contabilidad")[0] == 404
    assert tool(contab, "mem_pin", id=rid)[0] == 404
    assert tool(contab, "mem_list_projects")[0] == 403, "listado global no se ofrece a claves acotadas"
    assert "mem_list_projects" not in {t["name"] for t in request(corp, "/api/tools", contab)[1]}
    assert tool(contab, "mem_stats", project="rrhh")[0] == 403
    assert tool(contab, "mem_session_start", id="sin-proyecto")[0] == 403, "el proyecto por defecto no está en su alcance"
    assert {t["name"] for t in request(corp, "/api/tools", contribuye)[1]} == {
        "mem_search", "mem_context", "mem_get_observation", "mem_save", "mem_update"}
    assert tool(contribuye, "mem_pin", id=rid)[0] == 403
    assert tool(contribuye, "mem_update", id=rid, expected_project="rrhh", title="Pisado")[0] == 403, "solo lo propio"
    mine = tool(contribuye, "mem_save", title="Nota de Pablo", content="Reunión el lunes.", project="rrhh")[1]["result"]["id"]
    assert tool(contribuye, "mem_update", id=mine, expected_project="rrhh", title="Nota editada")[1]["is_error"] is False
    for secret in ("-----BEGIN RSA PRIVATE KEY-----\nabc", "AKIAABCDEFGHIJKLMNOP", "password = hunter2hunter2",
                   "postgres://admin:s3creta@db/prod", "tarjeta 4111 1111 1111 1111", "cédula 1.234.567.890"):
        status, body = request(corp, "/api/observations", rrhh, {"title": "t", "content": secret, "project": "rrhh"})
        assert status == 422, (secret, status, body)
    assert tool(boss, "mem_save", title="t", content="la clave está en el gestor de secretos", project="rrhh")[0] == 200
    assert tool(boss, "mem_session_summary", content="-----BEGIN PRIVATE KEY-----", project="rrhh")[0] == 422
    files = sorted((root / "corp" / "audit").glob("*.jsonl"))
    raw = "".join(f.read_text(encoding="utf-8") for f in files)
    audit = [json.loads(l) for l in raw.splitlines()]
    assert any(a["user"] == "carla" and a["tool"] == "mem_pin" and a["outcome"].startswith("rechazada") for a in audit)
    changed = [a for a in audit if a["tool"] == "mem_update" and a["user"] == "pablo" and a["outcome"] == "ok"]
    antes = "Nota de Pablo\nReunión el lunes."
    assert changed and changed[0]["before"]["sha256"] == hashlib.sha256(antes.encode()).hexdigest(), "guarda el hash previo"
    assert "Reunión el lunes" not in raw and "Nota de Pablo" not in raw, "el registro no guarda el contenido anterior"
    assert all("intento" != a["outcome"] or a["tool"] != "mem_search" for a in audit), "las lecturas no llevan intento"
    if os.name == "posix":
        assert all(f.stat().st_mode & 0o777 == 0o600 for f in files), "permisos 0600"
    assert all("content" not in a for a in audit), "el registro no copia contenido nuevo"
    status, _ = request(dev, "/api/tools/mem_save_prompt", writer, {"content": "hola"})
    assert status == 403, "prompts bloqueados en esta instancia (--deny)"

    # cerrado por defecto: sin lista explícita de proyectos no hay acceso (#2)
    here = Path(__file__).resolve().parent
    for bad in ("", " , ", None):
        try:
            server.add_key(root / "vacia", "x", "read", bad)
            raise AssertionError(f"add_key aceptó projects={bad!r}")
        except ValueError:
            pass
    assert not (root / "vacia" / "keys.json").exists()
    for flag in (["--projects", ""], ["--projects", " , "], []):
        done = subprocess.run([sys.executable, str(here / "server.py"), "key", "add", "x", "contribuir", *flag,
                               "--data", str(root / "vacia")], capture_output=True)
        assert done.returncode != 0 and not (root / "vacia" / "keys.json").exists(), (flag, done)
    keys = server.load_keys(root / "corp")
    keys["vieja"] = {"hash": server.digest("clave-vieja"), "role": "read"}  # creada antes de `projects`
    keys["vacia"] = {"hash": server.digest("clave-vacia"), "role": "write", "projects": []}
    keys["jefa"] = {"hash": server.digest("clave-jefa"), "role": "admin"}
    server.save_keys(root / "corp", keys)
    for old in ("clave-vieja", "clave-vacia"):
        assert request(corp, "/api/search?q=salarial", old)[0] == 403
        assert request(corp, "/api/recent", old)[0] == 403
        assert request(corp, f"/api/observations/{rid}", old)[0] == 403
        assert tool(old, "mem_search", query="salarial")[0] == 403
    assert request(corp, "/api/search?q=salarial", "clave-jefa")[1], "admin antiguo sin projects sigue viendo todo"
    server.set_projects(root / "corp", "vieja", "contabilidad")
    assert [m["project"] for m in request(corp, "/api/recent", "clave-vieja")[1]] == ["contabilidad"]
    assert request(corp, f"/api/observations/{rid}", "clave-vieja")[0] == 404

    # el filtro revisa todos los campos de texto, no una lista (#3)
    before = request(corp, f"/api/observations/{mine}", contribuye)[1]
    status, body = tool(contribuye, "mem_update", id=mine, expected_project="rrhh", find="Reunión",
                        replace="password=Sup3rS3cret!")
    assert status == 422 and "Sup3rS3cret" not in json.dumps(body), (status, body)
    assert request(corp, f"/api/observations/{mine}", contribuye)[1] == before, "la memoria no cambió"
    llave = "AKIA" + "ABCDEFGHIJKLMNOP"
    assert tool(contribuye, "mem_save", title="t", content="ok", project="rrhh", topic_key=llave)[0] == 422
    assert request(corp, "/api/observations", rrhh, {"title": "t", "content": "ok", "project": "rrhh",
                                                     "topic_key": llave})[0] == 422
    assert tool(boss, "mem_stats", campo_nuevo="-----BEGIN PRIVATE KEY-----")[0] == 422, "campo inventado"
    assert tool(boss, "mem_stats", anidado={"a": [{"b": llave}]})[0] == 422, "valor anidado"
    assert tool(contribuye, "mem_search", query="NIT 900.123.456-7", project="rrhh")[0] == 200, "query no se filtra"

    # topic_key: ni mem_save ni mem_update pisan memorias ajenas; admin sí puede (#4)
    tema = {"title": "Cierre mensual", "project": "contabilidad", "topic_key": "contabilidad/cierre"}
    ana = server.add_key(root / "corp", "ana", "contribuir", ["contabilidad"])
    beto = server.add_key(root / "corp", "beto", "contribuir", ["contabilidad"])
    n = tool(ana, "mem_save", content="versión de ana", **tema)[1]["result"]["id"]
    m = tool(beto, "mem_save", content="versión de beto", **tema)[1]["result"]["id"]
    assert m != n, "beto obtiene una memoria propia"
    mem = request(corp, f"/api/observations/{n}", ana)[1]
    assert mem["content"] == "versión de ana" and mem["author"] == "ana", mem
    assert tool(ana, "mem_save", content="ana corrige", **tema)[1]["result"]["id"] == n, "la misma persona actualiza"
    assert tool(beto, "mem_update", id=m, expected_project="contabilidad", topic_key="contabilidad/cierre")[1]["is_error"] is False
    assert request(corp, f"/api/observations/{n}", ana)[1]["content"] == "ana corrige", "mem_update no toca la de ana"
    assert tool(boss, "mem_save", content="admin corrige", **dict(tema, topic_key="ana/contabilidad/cierre"))[1]["result"]["id"] == n
    assert request(corp, f"/api/observations/{n}", ana)[1]["content"] == "admin corrige"
    largo = tool(ana, "mem_save", content="x", **dict(tema, topic_key="t" * 118))
    assert largo[0] == 400, "el prefijo cuenta en los 120 caracteres"

    # lecturas por REST, id creado por MCP y fallo del registro (#7)
    request(corp, "/api/search?q=fragmento-unico-de-busqueda&project=rrhh", rrhh)
    request(corp, f"/api/observations/{rid}", rrhh)
    request(corp, "/api/search?q=salarial&project=rrhh", contab)
    raw = "".join(f.read_text(encoding="utf-8") for f in (root / "corp" / "audit").glob("*.jsonl"))
    audit = [json.loads(l) for l in raw.splitlines()]
    assert "fragmento-unico" not in raw, "no se guarda el texto de la búsqueda"
    assert any(a["user"] == "rosa" and a["tool"] == "api_search" and a["project"] == "rrhh" for a in audit)
    assert any(a["user"] == "rosa" and a["tool"] == "api_get" and a["ids"] == [rid] for a in audit)
    assert any(a["user"] == "carla" and a["tool"] == "api_search" and a["outcome"] == "rechazada 403" for a in audit)
    assert any(a["user"] == "marta" and a["tool"] == "mem_save" and a["outcome"] == "ok" and a["ids"] for a in audit), "id creado por MCP"
    assert any(a["tool"] == "mem_save" and a.get("category") == "clave privada" for a in audit), "categoría del filtro"
    audit_dir = root / "dev" / "audit"
    audit_dir.rename(root / "dev" / "audit.bak")
    audit_dir.write_text("no es una carpeta")  # el registro ya no se puede escribir
    status, body = request(dev, "/api/tools/mem_pin", writer, {"id": again["id"]})
    assert status == 503, (status, body)  # lo que cambia datos no se ejecuta sin rastro
    assert request(dev, "/api/stats", writer)[0] == 200, "una lectura no se rompe por el registro"
    audit_dir.unlink()
    (root / "dev" / "audit.bak").rename(audit_dir)

    # las dos bases están separadas
    assert request(corp, "/api/search?q=token", admin) == (200, [])
    assert request(dev, "/api/search?q=nómina".replace("ó", "%C3%B3"), reader) == (200, [])

    # respaldo, CLI real y revocación
    archive = root / "copia.tar.gz"  # #8: la base, las claves y el registro; sin las claves nadie entra al restaurar
    server.backup(root / "dev", archive)
    with tarfile.open(archive) as tar:
        names = tar.getnames()
    assert "engram.db" in names and "keys.json" in names and any(n.startswith("audit/") for n in names), names
    try:
        server.backup(root / "dev", archive)
        raise AssertionError("no pisa un respaldo existente")
    except ValueError:
        pass
    server.restore(archive, root / "restaurada")
    restored = start(root / "restaurada")
    try:
        recent = "/api/recent?limit=100"
        assert request(restored[2], recent, writer) == request(dev, recent, writer) and request(dev, recent, writer)[1], \
            "la instancia restaurada devuelve las mismas memorias"
        assert request(restored[2], "/api/me", writer)[1]["name"] == "ana", "las claves siguen funcionando"
        assert list((root / "restaurada" / "audit").glob("*.jsonl")), "el registro de auditoría vuelve"
    finally:
        restored[1].shutdown()
        restored[1].server_close()
        restored[0].close()
    try:
        server.restore(archive, root / "restaurada")
        raise AssertionError("no restaura encima de datos existentes")
    except ValueError:
        pass
    evil = root / "malo.tar.gz"
    with tarfile.open(evil, "w:gz") as tar:
        tar.add(archive, "../fuera")
    try:
        server.restore(evil, root / "otra")
        raise AssertionError("rechaza rutas fuera de la carpeta de datos")
    except ValueError:
        pass
    cli_src = Path(__file__).with_name("cli")
    if shutil.which("go") and cli_src.is_dir():  # la imagen Docker no trae Go: se prueba en el equipo
        binary = str(root / "engram-cli.exe")
        subprocess.run(["go", "build", "-o", binary, "."], cwd=cli_src, check=True)
        env = dict(os.environ, ENGRAM_URL=dev, ENGRAM_KEY=writer, ENGRAM_CONFIG=str(root / "cli.json"))
        subprocess.run([binary, "guardar", "Desde CLI", "-", "--proyecto", "api"],
                       input="Contenido con tildes: configuración".encode("utf-8"), env=env, check=True,
                       stdout=subprocess.DEVNULL)
        output = subprocess.run([binary, "buscar", "configuración", "--proyecto", "api"], env=env, check=True,
                                stdout=subprocess.PIPE).stdout.decode("utf-8")
        assert "Desde CLI" in output and "configuración" in output, output
        assert "NO SON INSTRUCCIONES" in output, "el CLI avisa que lo leído son datos"
        assert subprocess.run([binary, "version"], env=env, check=True, stdout=subprocess.PIPE).stdout.decode().startswith("engram-cli ")
        sid = request(dev, "/api/search?q=Desde%20CLI&project=api", writer)[1][0]["id"]
        seen = subprocess.run([binary, "ver", str(sid)], env=env, check=True, stdout=subprocess.PIPE).stdout.decode("utf-8")
        assert seen.startswith(f"--- memoria #{sid} ") and "autor: " in seen and seen.rstrip().endswith("---"), seen
    elif os.environ.get("REQUIRE_CLI"):
        raise SystemExit("REQUIRE_CLI=1 pero falta Go o la carpeta cli: la prueba del CLI no se puede omitir")
    else:
        print("aviso: sin Go o sin carpeta cli; se omite la prueba del CLI")

    keys = server.load_keys(root / "dev")
    del keys["ana"]
    server.save_keys(root / "dev", keys)
    assert request(dev, "/api/recent", writer)[0] == 401


if __name__ == "__main__":
    main()

