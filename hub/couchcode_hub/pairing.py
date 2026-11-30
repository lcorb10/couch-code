"""Codigo de emparejamiento de un solo uso.

- 6 digitos generados con ``secrets``.
- Caduca a los ``ttl_s`` segundos (300 por defecto).
- Maximo ``max_attempts`` intentos fallidos; despues el codigo queda invalidado.
- Un emparejamiento correcto consume el codigo.
Para obtener uno nuevo: reiniciar el hub o ``py -m couchcode_hub pair-code``.
"""

from __future__ import annotations

import hmac
import secrets
import threading
import time
from dataclasses import dataclass


@dataclass
class PairResult:
    ok: bool
    reason: str = ""  # "", "no_code", "expired", "locked", "invalid"


class PairingManager:
    def __init__(self, ttl_s: int = 300, max_attempts: int = 5, clock=time.monotonic) -> None:
        self.ttl_s = ttl_s
        self.max_attempts = max_attempts
        self._clock = clock
        self._lock = threading.Lock()
        self._code: str | None = None
        self._expires = 0.0
        self._failures = 0

    def new_code(self) -> str:
        with self._lock:
            self._code = f"{secrets.randbelow(1_000_000):06d}"
            self._expires = self._clock() + self.ttl_s
            self._failures = 0
            return self._code

    def seconds_left(self) -> int:
        with self._lock:
            if not self._code:
                return 0
            return max(0, int(self._expires - self._clock()))

    def try_consume(self, code: object) -> PairResult:
        with self._lock:
            if not self._code:
                return PairResult(False, "no_code")
            if self._clock() > self._expires:
                self._code = None
                return PairResult(False, "expired")
            given = code if isinstance(code, str) else ""
            if hmac.compare_digest(given.encode(), self._code.encode()):
                self._code = None
                return PairResult(True)
            self._failures += 1
            if self._failures >= self.max_attempts:
                self._code = None
                return PairResult(False, "locked")
            return PairResult(False, "invalid")
