"""Quién es cada clave y hasta dónde llega: rol, proyectos, propiedad de las memorias y filtro previo."""
import hashlib
import hmac
import json
import os
import sys
import time

from bridge import allowed
from engram import ApiError
from keys import days_left, digest, load_keys
from sensitive import disabled, find_secret, strings


SESSION_TOOLS = {"mem_capture_passive", "mem_save_prompt"}


# Herramientas que no se pueden acotar a unos proyectos (ids opacos, listados globales, diagnóstico)
UNSCOPABLE = {"mem_list_projects", "mem_judge", "mem_judge_many", "mem_review", "mem_doctor", "mem_merge_projects"}


OBSERVATION_TOOLS = {"mem_update", "mem_pin", "mem_unpin", "mem_delete", "mem_timeline", "mem_compare"}


OBSERVATION_ARGS = ("id", "observation_id", "memory_id_a", "memory_id_b")  # `id` es de observación en estas herramientas


# Estas ya resuelven el proyecto por sí mismas (o por el id), no hace falta mirar el de la instancia
OWN_SCOPE = OBSERVATION_TOOLS | {"mem_session_start", "mem_search", "mem_context", "mem_get_observation", "mem_save"}


# El filtro revisa todo el texto que llega; solo se salta lo que no se guarda o no es texto libre.
EXEMPT_ARGS = {"id", "observation_id", "memory_id_a", "memory_id_b", "ids", "ids_to_delete", "limit",
               "project", "expected_project", "session_id", "query"}


class AclMixin:
    """Autenticación y permisos de la pasarela."""

    def user(self, header):
        scheme, _, key = (header or "").partition(" ")
        if scheme.lower() == "bearer" and key:
            hashed = digest(key.strip())
            for name, entry in load_keys(self.data).items():  # se relee: revocar no exige reiniciar
                if hmac.compare_digest(hashed, entry["hash"]):
                    left = days_left(entry)
                    if left is not None and left < 0:
                        raise ApiError(401, f"clave vencida; pide a un admin que ejecute `key rotate {name}`")
                    self.touch(name)
                    return name, entry["role"]
        raise ApiError(401, "clave inválida o ausente")

    def touch(self, name):
        self.used[name] = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())
        if time.time() - self.flushed > 300:
            self.flush_usage()

    def flush_usage(self):
        self.flushed = time.time()
        path = self.data / "keys-usage.json"
        try:
            known = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            known = {}
        tmp = path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps({**known, **self.used}, indent=2), encoding="utf-8")
            os.chmod(tmp, 0o600)
            os.replace(tmp, path)
        except OSError as error:  # un fallo aquí no debe tumbar la petición
            print(f"aviso: no se pudo guardar keys-usage.json: {error}", file=sys.stderr, flush=True)

    def permits(self, role, name):
        return allowed(role, name) and name not in self.deny

    def scope(self, user):
        """Proyectos que puede ver la clave; None = todos. Sin lista, un rol que no es admin no ve ninguno."""
        entry = load_keys(self.data).get(user)
        if entry is None:
            raise ApiError(401, "clave inválida o ausente")
        projects = entry.get("projects") or []
        if "*" in projects or (not projects and entry["role"] == "admin"):
            return None
        if not projects:
            raise ApiError(403, "tu clave no tiene proyectos asignados; pide a un admin que ejecute "
                                f"`key projects {user} a,b`")
        return set(projects)

    def own_topic(self, user, role, topic):
        """Una clave que no es admin solo actualiza lo suyo: su tema lleva el prefijo `usuario/`."""
        if role == "admin" or not topic or topic.startswith(f"{user}/"):
            return topic
        topic = f"{user}/{topic}"
        if len(topic) > 120:
            raise ApiError(400, "topic_key inválido (máximo 120 caracteres, contando el prefijo de tu usuario)")
        return topic

    def check_project(self, user, project):
        scope = self.scope(user)
        if scope is not None and project not in scope:
            raise ApiError(403, f"tu clave no tiene acceso al proyecto {project}")

    def check_visible(self, user, memory):
        scope = self.scope(user)
        if scope is not None and memory["project"] not in scope:
            raise ApiError(404, f"no existe la memoria #{memory['id']}")

    def reject_secrets(self, *texts):
        try:
            off = disabled(self.data)  # se relee: cambiar rules.json no exige reiniciar
        except ValueError:
            off = ()  # archivo roto: se bloquea todo
        for text in texts:
            found = isinstance(text, str) and find_secret(text, off)
            if found:
                error = ApiError(422, f"no se guardó: el texto parece contener {found}. Quítalo y vuelve a intentar")
                error.category = found
                raise error

    def guard(self, user, role, name, args):
        """Comprueba proyecto, propiedad y contenido antes de ejecutar. Devuelve la copia previa si se edita o borra."""
        scope = self.scope(user)
        if scope is not None and name in UNSCOPABLE:
            raise ApiError(403, f"{name} no está disponible con una clave limitada a proyectos")
        for field, value in args.items():
            if field not in EXEMPT_ARGS:
                self.reject_secrets(*strings(value))
        if scope is not None:
            for field in ("project", "expected_project"):
                if args.get(field):
                    self.check_project(user, args[field])
            if not args.get("project") and (name not in OWN_SCOPE or name == "mem_session_start"):
                self.check_project(user, self.default_project)  # sin proyecto, engram usa el de la instancia
        if name == "mem_update" and isinstance(args.get("topic_key"), str):
            args["topic_key"] = self.own_topic(user, role, args["topic_key"])
        before = None
        if name in OBSERVATION_TOOLS:
            ids = [args[k] for k in OBSERVATION_ARGS if args.get(k) is not None]
            for ident in ids:
                memory = self.get(ident, user)  # 404 si no existe o es de otro proyecto
                if name == "mem_update" and role != "admin" and memory["author"] != user:
                    raise ApiError(403, "solo puedes editar tus propias memorias")
                if name in ("mem_update", "mem_delete"):
                    text = memory["title"] + "\n" + memory["content"]  # solo el hash: el contenido está en engram
                    before = {"id": memory["id"], "project": memory["project"], "author": memory["author"],
                              "sha256": hashlib.sha256(text.encode()).hexdigest(), "len": len(text)}
        if name == "mem_consolidate":
            for ident in args.get("ids_to_delete") or []:
                self.get(ident, user)
        return before
