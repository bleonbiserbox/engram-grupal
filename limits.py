"""Límites de peticiones: por clave (cubo de fichas) y por IP para autenticaciones fallidas."""
import ipaddress
import re
import threading
import time
from collections import deque


def parse_rate(text):
    """'60/min' -> 60 peticiones por minuto."""
    match = re.fullmatch(r"(\d{1,7})/min", text.strip())
    if not match or not int(match.group(1)):
        raise ValueError("--rate-limit: usa N/min, por ejemplo 60/min")
    return int(match.group(1))


def parse_networks(text):
    try:
        return [ipaddress.ip_network(item.strip(), strict=False) for item in text.split(",") if item.strip()]
    except ValueError as error:
        raise ValueError(f"--trusted-proxy: {error}") from None


class Limiter:
    FAILS_PER_MINUTE = 20

    def __init__(self, per_minute=60, burst=20, fails=FAILS_PER_MINUTE, clock=time.monotonic):
        self.rate, self.burst, self.fails, self.clock = per_minute / 60, max(1, min(burst, per_minute)), fails, clock
        self.lock = threading.Lock()
        self.buckets = {}   # clave -> (fichas, instante)
        self.failures = {}  # ip -> instantes de los fallos de la última ventana

    def take(self, key):
        """0 si la petición pasa; si no, los segundos que faltan para la siguiente ficha."""
        with self.lock:
            now = self.clock()
            tokens, last = self.buckets.get(key, (self.burst, now))
            tokens = min(self.burst, tokens + (now - last) * self.rate)
            if tokens >= 1:
                self.buckets[key] = (tokens - 1, now)
                return 0
            self.buckets[key] = (tokens, now)
            return max(1, int((1 - tokens) / self.rate) + 1)

    def blocked(self, ip):
        """Segundos de espera si esa IP acumuló demasiados fallos de autenticación; si no, 0."""
        with self.lock:
            window = self._window(ip)
            return max(1, int(60 - (self.clock() - window[0])) + 1) if len(window) >= self.fails else 0

    def fail(self, ip):
        with self.lock:
            self._window(ip).append(self.clock())

    def _window(self, ip):
        if len(self.failures) > 10000:  # no crece sin límite con IPs que no vuelven
            self.failures = {k: v for k, v in self.failures.items() if v and self.clock() - v[-1] < 60}
        window = self.failures.setdefault(ip, deque())
        while window and self.clock() - window[0] >= 60:
            window.popleft()
        return window
