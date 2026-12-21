"""Filtro de secretos y datos sensibles: nada de esto debe entrar en una memoria que lee todo el equipo."""
import re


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
    ("cédula o NIT", re.compile(r"(?i)\b(?:c[eé]dula|nit|c\.c\.?)\b\W{0,3}\d[\d.\-]{5,}")),
)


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


def find_secret(text):
    """Devuelve el nombre de lo que parece un secreto o dato sensible, o None."""
    for name, pattern in SECRETS:
        if pattern.search(text):
            return name
    for match in re.finditer(r"\b\d(?:[ -]?\d){12,18}\b", text):
        digits = re.sub(r"\D", "", match.group())
        if 13 <= len(digits) <= 19 and luhn(digits):
            return "número de tarjeta"
    return None
