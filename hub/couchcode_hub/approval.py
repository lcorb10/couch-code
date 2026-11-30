r"""Aprobacion remota de permisos: PIN de la TV y bloqueo por intentos fallidos.

- El PIN nunca se guarda: solo un hash PBKDF2-SHA256 con sal aleatoria en
  ``%APPDATA%\CouchCode\approval_pin.json``. Ni la TV ni los logs ven el PIN.
- La comparacion es de tiempo constante (``hmac.compare_digest``).
- Tras ``max_attempts`` PIN incorrectos seguidos, las aprobaciones desde la TV quedan
  bloqueadas ``lockout_s`` segundos (estado en memoria; un reinicio lo limpia).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import threading
import time
from pathlib import Path

log = logging.getLogger("couchcode.audit")

PIN_RE = re.compile(r"^\d{4,8}$")
ITERATIONS = 310_000
ALGO = "pbkdf2_sha256"


class PinError(ValueError):
    """PIN con formato invalido."""


def hash_pin(pin: str, salt: bytes | None = None, iterations: int = ITERATIONS) -> dict:
    if not isinstance(pin, str) or not PIN_RE.match(pin):
        raise PinError("el PIN debe tener entre 4 y 8 digitos")
    salt = salt or secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", pin.encode("ascii"), salt, iterations)
    return {"algo": ALGO, "iterations": iterations, "salt": salt.hex(), "hash": dk.hex()}


def save_pin(path: Path, pin: str) -> None:
    rec = hash_pin(pin)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(rec, indent=2), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def load_pin(path: Path) -> dict | None:
    try:
        rec = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(rec, dict) or rec.get("algo") != ALGO:
        return None
    try:
        bytes.fromhex(rec["salt"]), bytes.fromhex(rec["hash"])
        if int(rec["iterations"]) < 100_000:
            return None
    except (KeyError, TypeError, ValueError):
        return None
    return rec


def verify_pin(rec: dict, pin: object) -> bool:
    """Compara en tiempo constante. Un PIN con formato invalido tambien cuesta un PBKDF2."""
    candidate = pin if isinstance(pin, str) and PIN_RE.match(pin) else "0" * 9
    dk = hashlib.pbkdf2_hmac("sha256", candidate.encode("ascii"), bytes.fromhex(rec["salt"]),
                             int(rec["iterations"]))
    ok = hmac.compare_digest(dk, bytes.fromhex(rec["hash"]))
    return ok and candidate is pin


class PinGuard:
    """Cuenta fallos de PIN de la TV y bloquea temporalmente. ``clock`` se puede sustituir en pruebas."""

    def __init__(self, max_attempts: int, lockout_s: int, clock=time.monotonic) -> None:
        self.max_attempts = max_attempts
        self.lockout_s = lockout_s
        self.clock = clock
        self.failures = 0
        self.locked_until = 0.0
        self._lock = threading.Lock()

    def retry_after(self) -> int:
        """Segundos de bloqueo restantes (0 si no esta bloqueado)."""
        with self._lock:
            left = self.locked_until - self.clock()
            if left <= 0:
                if self.locked_until:
                    self.locked_until = 0.0
                    self.failures = 0
                return 0
            return max(1, int(left + 0.999))

    def failure(self) -> int:
        """Registra un fallo; devuelve los intentos que quedan antes del bloqueo."""
        with self._lock:
            self.failures += 1
            remaining = max(0, self.max_attempts - self.failures)
            if remaining == 0:
                self.locked_until = self.clock() + self.lockout_s
                log.warning("aprobaciones desde la TV bloqueadas %ss tras %s PIN incorrectos",
                            self.lockout_s, self.failures)
            return remaining

    def success(self) -> None:
        with self._lock:
            self.failures = 0
