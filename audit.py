"""Registro de auditoría: quién hizo qué y cuándo, nunca el contenido."""
import json
import os
import sys
import time

from acl import OBSERVATION_ARGS
from engram import ApiError


class AuditMixin:
    """Registro de auditoría de la pasarela (un archivo por día, 0600)."""

    def audit(self, user, role, name, args, outcome, before=None, ids=(), category=None):
        """Registro de solo anexado (un archivo por día, 0600): quién hizo qué. Nunca guarda contenido:
        ni lo nuevo ni lo anterior (de eso solo el hash), ni el texto de una búsqueda."""
        found = [args.get(k) for k in OBSERVATION_ARGS if isinstance(args.get(k), int)]
        found += [i for i in (args.get("ids_to_delete") or []) + (args.get("ids") or []) if isinstance(i, int)]
        found += [i for i in ids if isinstance(i, int)]
        now = time.gmtime()
        line = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", now), "user": user, "role": role,
                "tool": name, "project": args.get("project") or args.get("expected_project"),
                "ids": found, "outcome": outcome}
        if before:
            line["before"] = before
        if category:
            line["category"] = category  # qué tipo de dato sensible frenó el filtro, nunca el valor
        try:
            with self.audit_lock:
                folder = self.data / "audit"
                folder.mkdir(exist_ok=True)
                descriptor = os.open(folder / (time.strftime("%Y-%m-%d", now) + ".jsonl"),
                                     os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
                with os.fdopen(descriptor, "a", encoding="utf-8") as log:
                    log.write(json.dumps(line, ensure_ascii=False) + "\n")
        except OSError:
            raise ApiError(503, "no se pudo escribir el registro de auditoría") from None

    def audit_after(self, *args, **kwargs):
        """Registra el resultado de algo que ya ocurrió: si falla el registro, no se le inventa un error al cliente."""
        try:
            self.audit(*args, **kwargs)
        except ApiError as error:
            print(f"aviso: {error}", file=sys.stderr, flush=True)
