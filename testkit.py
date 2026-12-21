"""Ayudas y comprobaciones sueltas de test.py: cliente HTTP, instancias de prueba, límites, claves, búsqueda y plantillas."""
import json
import subprocess
import sys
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


def check_sensitive(root):
    """Calibración del filtro (#6): corpus, falsos positivos de tarjeta, categorías configurables y `scan`."""
    import random
    from sensitive import find_secret
    corpus = Path(__file__).with_name("tests") / "datos_sensibles.jsonl"
    rows = [json.loads(line) for line in corpus.read_text(encoding="utf-8").splitlines()]
    wrong = [(r["text"], r["category"], find_secret(r["text"])) for r in rows if find_secret(r["text"]) != r["category"]]
    assert not wrong, wrong
    random.seed(1)
    numbers = ["".join(random.choice("0123456789") for _ in range(random.randint(13, 19))) for _ in range(10000)]
    false_cards = sum(find_secret(f"ref {n}") == "número de tarjeta" for n in numbers) / 100
    assert false_cards < 1, f"{false_cards} % de falsos positivos de tarjeta"
    assert find_secret("NIT 900.123.456-7", off={"NIT"}) is None, "el NIT se puede dejar pasar"
    assert find_secret("CC 1098765432", off={"NIT"}) == "cédula", "apagar el NIT no apaga la cédula"
    assert find_secret("password=Sup3rS3cret!", off={"cédula", "NIT", "número de tarjeta", "contraseña o secreto asignado"}), \
        "los secretos no se pueden desactivar"

    data = root / "sens"
    (data).mkdir()
    (data / "rules.json").write_text(json.dumps({"nit": False}), encoding="utf-8")
    app, httpd, base = start(data)
    try:
        boss = server.add_key(data, "jefe", "admin")
        post = lambda text: request(base, "/api/observations", boss, {"title": "t", "content": text, "project": "p"})[0]
        assert post("proveedor NIT 900.123.456-7") == 201, "rules.json deja pasar el NIT"
        assert post("empleado CC 1098765432") == 422, "y la cédula sigue bloqueada"
        # datos que entraron antes del filtro: se insertan directo en engram y `scan` los encuentra sin mostrar contenido
        app.engram.call("POST", "/sessions", body={"id": "s", "project": "q"})
        ids = [app.engram.call("POST", "/observations", body={"session_id": "s", "type": "note", "title": "Secreto de Ana",
               "content": text, "project": "q", "scope": "project"})["id"] for text in
               ("empleado CC 1098765432", "nada sensible aquí", "la clave del wifi es Sup3rS3cret!")]
        out = subprocess.run([sys.executable, str(Path(server.__file__)), "scan", "--data", str(data)],
                             check=True, capture_output=True, text=True).stdout
        assert f"observación {ids[0]} cédula" in out and f"observación {ids[2]} contraseña" in out, out
        assert f"observación {ids[1]} " not in out, "lo limpio no aparece"
        assert "1098765432" not in out and "Sup3r" not in out and "Secreto de Ana" not in out, "scan no muestra contenido"
    finally:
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
