"""Claves por persona: alta, rotación, vencimiento y proyectos (keys.json guarda solo hashes)."""
import hashlib
import json
import os
import re
import secrets
from datetime import date, timedelta

from bridge import ROLES
from engram import NAME


def digest(key):
    return hashlib.sha256(key.encode()).hexdigest()


def load_keys(data):
    try:
        return json.loads((data / "keys.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def save_keys(data, keys):
    data.mkdir(parents=True, exist_ok=True)
    tmp = data / "keys.json.tmp"
    tmp.write_text(json.dumps(keys, indent=2), encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, data / "keys.json")


def parse_projects(projects, role):
    """Lista de proyectos permitidos. Sin lista explícita no hay acceso; solo admin puede omitirla (= todos)."""
    if isinstance(projects, str):
        projects = projects.split(",")
    projects = [p.strip() for p in projects or [] if p and p.strip()]
    if not projects:
        if role == "admin":
            return ["*"]
        raise ValueError("indica los proyectos: --projects a,b (o --projects '*' para todos)")
    if "*" in projects and len(projects) > 1:
        raise ValueError("'*' va solo: significa todos los proyectos")
    if projects != ["*"] and not all(NAME.fullmatch(p) for p in projects):
        raise ValueError("proyectos: a-z 0-9 _ - separados por comas, o * para todos")
    return projects


def parse_expires(text, role):
    """Fecha de vencimiento (ISO) a partir de `90d`; `never` (None) solo para admin."""
    if text == "never":
        if role != "admin":
            raise ValueError("solo una clave admin puede no vencer")
        return None
    match = re.fullmatch(r"(\d{1,4})d", text or "")
    if not match or not 0 < int(match[1]) <= 3650:
        raise ValueError("vencimiento: un plazo como 90d (1 a 3650 días)" + (", o never para admin" if role == "admin" else ""))
    return (date.today() + timedelta(days=int(match[1]))).isoformat()


def days_left(entry):
    """Días que le quedan a la clave; None si no vence. Negativo = vencida."""
    expires = entry.get("expires")
    return None if not expires else (date.fromisoformat(expires) - date.today()).days


def add_key(data, name, role, projects=None, expires="90d"):
    """`projects` es obligatorio salvo para admin; ["*"] solo si se pide de forma explícita."""
    if not NAME.fullmatch(name) or role not in ROLES:
        raise ValueError("nombre: a-z 0-9 _ - ; rol: " + ", ".join(ROLES))
    projects = parse_projects(projects, role)
    expires = parse_expires(expires, role)
    keys = load_keys(data)
    if name in keys:
        raise ValueError(f"ya existe la clave de {name}; revócala primero")
    key = secrets.token_urlsafe(32)
    keys[name] = {"hash": digest(key), "role": role, "projects": projects,
                  "created": date.today().isoformat(), "expires": expires}
    save_keys(data, keys)
    return key


def rotate_key(data, name, expires="90d"):
    """Clave nueva con el mismo rol y proyectos; la anterior deja de servir al instante."""
    keys = load_keys(data)
    if name not in keys:
        raise ValueError(f"no existe la clave de {name}")
    entry = keys[name]
    key = secrets.token_urlsafe(32)
    keys[name] = {**entry, "hash": digest(key), "created": date.today().isoformat(),
                  "expires": parse_expires(expires, entry["role"])}
    save_keys(data, keys)
    return key


def set_projects(data, name, projects):
    """Cambia los proyectos de una clave existente sin revocarla (migración de claves antiguas)."""
    keys = load_keys(data)
    if name not in keys:
        raise ValueError(f"no existe la clave de {name}")
    keys[name]["projects"] = parse_projects(projects, keys[name]["role"])
    save_keys(data, keys)
