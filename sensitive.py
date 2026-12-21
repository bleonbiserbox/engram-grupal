"""Filtro de secretos y datos sensibles: nada de esto debe entrar en una memoria que lee todo el equipo."""
import json
import re
import sqlite3


# Patrones de secretos y datos sensibles que no deben entrar en una memoria que lee todo el equipo.
SECRETS = (
    ("clave privada", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("clave de AWS", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("token de GitHub", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})\b")),
    ("token de Slack", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("clave de API de Google", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("JWT", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")),
    ("contraseña o secreto asignado", re.compile(
        r"(?i)\b(?:password|passwd|pwd|contraseña|secret|api[_-]?key|token)\b[\"']?\s*[:=]\s*[\"']?[^\s\"']{8,}")),
    ("cadena de conexión con contraseña", re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s/:@]+:[^\s/@]+@")),
)
# Datos personales y de empresa: la empresa decide si se bloquean (rules.json). Los secretos de arriba no se apagan.
CEDULA = re.compile(r"(?i)\b(?:c\.?\s?c\b|c[eé]dula(?:\s+de\s+ciudadan[ií]a)?|documento|identificaci[oó]n|t\.?\s?i\b|c\.?\s?e\b)"
                    r"\.?[^\w\n]{0,3}(?:n[o°º]\.?\s?)?(\d[\d. ]{4,14}\d)")
NIT = re.compile(r"(?i)\bn\.?\s?i\.?\s?t\b\.?\W{0,3}\d[\d.]{5,}(?:-\d)?")
PASSWORD_WORD = re.compile(r"(?i)\b(?:clave|contraseña|password|pass|pwd)\b")
CARD = re.compile(r"\b\d(?:[ -]?\d){12,18}\b")
CARD_ISSUER = re.compile(r"4|5[1-5]|2(?:2[2-9]\d|[3-6]\d\d|7[01]\d|720)|3[47]|6011|65")
CARD_WORD = re.compile(r"(?i)tarjeta|visa|master\s?card|amex|american express|cr[eé]dito|d[eé]bito|\bcard\b")
OPTIONAL = {"cedula": "cédula", "nit": "NIT", "tarjeta": "número de tarjeta"}  # claves de rules.json


def luhn(digits):
    total = 0
    for index, digit in enumerate(reversed(digits)):
        number = int(digit)
        if index % 2:
            number = number * 2 - 9 if number > 4 else number * 2
        total += number
    return total % 10 == 0


def strings(value):
    """Todos los textos dentro de un valor JSON, también en listas y objetos (sin recursión)."""
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, str):
            yield item
        elif isinstance(item, dict):
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)


def prose_password(text):
    """«la clave del wifi es Sup3rS3cret!»: un valor de 8+ caracteres con 3 de 4 clases (minúscula, mayúscula, dígito,
    símbolo) a menos de 20 caracteres de la palabra. Pide mezcla para no frenar «la clave es entender el flujo»."""
    for word in PASSWORD_WORD.finditer(text):
        window = text[word.end(): word.end() + 40]
        for token in re.finditer(r"\S{8,}", window):
            if token.start() > 20:
                break
            value = token.group().strip(".,;:")
            classes = sum(bool(re.search(p, value)) for p in (r"[a-z]", r"[A-Z]", r"\d", r"[!@#$%^&*()+=?¿¡]"))
            if len(value) >= 8 and classes >= 3:
                return True
    return False


def find_secret(text, off=()):
    """Devuelve el nombre de lo que parece un secreto o dato sensible, o None. `off`: categorías opcionales apagadas."""
    for name, pattern in SECRETS:
        if pattern.search(text):
            return name
    if prose_password(text):
        return "contraseña o secreto asignado"
    if "cédula" not in off:
        for match in CEDULA.finditer(text):
            if 6 <= len(re.sub(r"\D", "", match.group(1))) <= 10:
                return "cédula"
    if "NIT" not in off and NIT.search(text):
        return "NIT"
    if "número de tarjeta" not in off:
        for match in CARD.finditer(text):
            digits = re.sub(r"\D", "", match.group())
            if 13 <= len(digits) <= 19 and luhn(digits) and (
                    (len(digits) in (15, 16) and CARD_ISSUER.match(digits))
                    or CARD_WORD.search(text[max(0, match.start() - 25): match.start()])):
                return "número de tarjeta"
    return None


def disabled(data):
    """Categorías opcionales que `<data>/rules.json` deja pasar, p. ej. {"nit": false}. Un archivo roto es un error."""
    path = data / "rules.json"
    if not path.is_file():
        return set()
    try:
        rules = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(rules, dict) or set(rules) - set(OPTIONAL) or not all(isinstance(v, bool) for v in rules.values()):
            raise ValueError
    except ValueError:
        raise ValueError(f"{path}: debe ser un objeto con claves {', '.join(OPTIONAL)} y valores true/false") from None
    return {OPTIONAL[k] for k, v in rules.items() if not v}


def scan(data):
    """Recorre en solo lectura las memorias y los prompts que ya existen. Devuelve (tipo, id, categoría), sin contenido."""
    off = disabled(data)
    path = data / "engram" / "engram.db"
    if not path.is_file():
        raise ValueError(f"no hay base en {path}")
    db = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        found = []
        for kind, query in (("observación", "SELECT id, title || char(10) || content FROM observations WHERE deleted_at IS NULL"),
                            ("prompt", "SELECT id, content FROM user_prompts")):
            for ident, text in db.execute(query):
                category = find_secret(text or "", off)
                if category:
                    found.append((kind, ident, category))
        return found
    finally:
        db.close()
