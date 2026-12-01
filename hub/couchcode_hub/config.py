"""Configuracion y rutas de datos del hub.

Todo lo que es estado de ejecucion (config, secreto de hooks, base de datos, cache de
miniaturas, logs) vive fuera del repositorio, en ``%APPDATA%\\CouchCode`` por defecto.
La variable de entorno ``COUCHCODE_HOME`` permite usar otra carpeta (pruebas, humo).

Migracion: las versiones anteriores (nombre provisional "Claude TV") guardaban todo en
``%APPDATA%\\ClaudeTV``. La primera vez que se pide la carpeta de datos, si existe la antigua y no la
nueva, se copia entera (config, secreto, hash del PIN, CA y certificados, base de datos) y se vuelve
a aplicar la ACL. La carpeta antigua no se borra.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import secrets
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

# Sin IP fija: en el primer arranque se detecta la IPv4 privada del PC y se guarda en config.json.
DEFAULT_HOST = ""
DEFAULT_PORT = 8765
SECRET_HEADER = "X-CouchCode-Secret"

PRIORITIES = ("informativa", "requiere_atencion", "bloqueante")

DEFAULT_PRIORITY_POLICY: dict = {
    # notification_type de los eventos Notification
    "notification": {
        "permission_prompt": "bloqueante",
        "elicitation_dialog": "bloqueante",
        "elicitation_url_dialog": "bloqueante",
        "idle_prompt": "requiere_atencion",
        "agent_needs_input": "requiere_atencion",
        "agent_completed": "informativa",
    },
    # hook_event_name de otros eventos que crean registro
    "event": {
        "PermissionRequest": "bloqueante",
        "Stop": "informativa",
        "MediaReview": "requiere_atencion",
    },
    "default": "informativa",
}


class ConfigError(Exception):
    """Configuracion invalida o insegura."""


LEGACY_DIR_NAME = "ClaudeTV"
LEGACY_DB_NAME = "claudetv.db"
DIR_NAME = "CouchCode"
DB_NAME = "couchcode.db"

_migrate_log = logging.getLogger("couchcode.migrate")
_migration_checked = False


def data_dir() -> Path:
    global _migration_checked
    env = os.environ.get("COUCHCODE_HOME")
    if env:
        base = Path(env)
    else:
        appdata = os.environ.get("APPDATA")
        base = Path(appdata) / DIR_NAME if appdata else Path.home() / ".couchcode"
        if not _migration_checked:
            _migration_checked = True
            legacy = Path(appdata) / LEGACY_DIR_NAME if appdata else Path.home() / ".claudetv"
            migrate_legacy_dir(legacy, base)
    base.mkdir(parents=True, exist_ok=True)
    return base


def migrate_legacy_dir(old: Path, new: Path) -> bool:
    """Copia una sola vez la carpeta de datos antigua a la nueva. Nunca lanza.

    Se copia a una carpeta temporal y luego se renombra, asi un fallo a medias no deja una carpeta
    nueva incompleta. La base SQLite se copia con la API de backup (coherente aunque haya WAL) y se
    renombra a ``couchcode.db``. Despues se vuelve a dejar la carpeta solo para el usuario y SYSTEM.
    Devuelve True si migro algo.
    """
    import shutil
    import sqlite3

    try:
        if new.exists() or not old.is_dir():
            return False
        tmp = new.with_name(new.name + ".migrando")
        if tmp.exists():
            shutil.rmtree(tmp)
        skip = {LEGACY_DB_NAME, LEGACY_DB_NAME + "-wal", LEGACY_DB_NAME + "-shm"}
        shutil.copytree(old, tmp, ignore=lambda d, names: [n for n in names if Path(d) == old and n in skip])
        old_db = old / LEGACY_DB_NAME
        if old_db.exists():
            src = sqlite3.connect(str(old_db), timeout=10)
            dst = sqlite3.connect(str(tmp / DB_NAME))
            try:
                src.backup(dst)
            finally:
                dst.close()
                src.close()
        (tmp / "MIGRADO_DESDE.txt").write_text(f"Copiado desde {old}\n", encoding="utf-8")
        tmp.rename(new)
    except Exception as exc:  # noqa: BLE001 - sin migracion el hub arranca vacio, nunca se rompe
        _migrate_log.warning("no se pudo migrar %s a %s: %s", old, new, exc)
        return False
    lock_down_dir(new)
    reset_acl_tree(new)
    _migrate_log.warning("datos migrados de %s a %s (la carpeta antigua se puede borrar)", old, new)
    return True


def detect_lan_ip() -> str | None:
    """IPv4 privada de la interfaz con la ruta por defecto, o None.

    Un socket UDP ``connect`` no envia ningun paquete: solo le pide al sistema la IP de origen.
    """
    import socket

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))  # TEST-NET-1: nunca se usa en la LAN
            ip = ipaddress.ip_address(s.getsockname()[0])
    except (OSError, ValueError):
        return None
    if ip.is_private and not ip.is_loopback and not ip.is_link_local:
        return str(ip)
    return None


def default_media_roots() -> list[str]:
    videos = Path.home() / "Videos"
    return [str(videos)]


@dataclass
class Config:
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    # Ademas del host LAN, el hub escucha en 127.0.0.1 para los hooks.
    loopback_listener: bool = True
    media_roots: list[str] = field(default_factory=default_media_roots)
    priority_policy: dict = field(default_factory=lambda: json.loads(json.dumps(DEFAULT_PRIORITY_POLICY)))
    hook_max_bytes: int = 256 * 1024
    api_max_bytes: int = 16 * 1024
    hook_rate_per_sec: float = 20.0
    hook_rate_burst: int = 60
    device_rate_per_sec: float = 10.0
    device_rate_burst: int = 40
    ws_max_message_bytes: int = 4096
    ws_msgs_per_sec: float = 5.0
    ws_auth_timeout_s: float = 5.0
    event_retention: int = 1000
    request_retention: int = 1000
    message_max_chars: int = 2000
    ws_message_max_chars: int = 280
    pairing_ttl_s: int = 300
    pairing_max_attempts: int = 5
    postpone_default_min: int = 10
    postpone_max_min: int = 240
    # Aprobacion remota de permisos (una sola vez): espera del hook, PIN de la TV y limites.
    remote_approval_wait_s: int = 110
    pin_max_attempts: int = 3
    pin_lockout_s: int = 600
    decision_rate_per_sec: float = 0.5
    decision_rate_burst: int = 6
    ffmpeg: str = "ffmpeg"
    ffprobe: str = "ffprobe"
    # Revision de medios con `show` (D20): tope de la cache de proxies (LRU) y NVENC si esta disponible.
    cache_max_mb: int = 2048
    proxy_hw_encoder: bool = True
    # Celulares desactivados por defecto: para el movil se recomienda Remote Control, la funcion oficial de Claude.
    # Con false no se emparejan celulares, sus tokens no valen y la pagina movil muestra un aviso.
    phone_devices_enabled: bool = False
    # Los tokens de dispositivo sin uso durante este numero de dias dejan de valer (hay que reemparejar).
    device_idle_expiry_days: int = 30
    # TLS del socket LAN (D12). None = automatico: activo si existen los certificados de gen-certs.
    tls_enabled: bool | None = None
    tls_certfile: str | None = None  # por defecto <datos>/tls/server.crt
    tls_keyfile: str | None = None  # por defecto <datos>/tls/server.key

    @property
    def home(self) -> Path:
        return data_dir()

    @property
    def db_path(self) -> Path:
        return self.home / DB_NAME

    @property
    def secret_path(self) -> Path:
        return self.home / "hook_secret"

    @property
    def pin_path(self) -> Path:
        return self.home / "approval_pin.json"

    @property
    def tls_dir(self) -> Path:
        return self.home / "tls"

    @property
    def ca_cert_path(self) -> Path:
        return self.tls_dir / "ca.crt"

    @property
    def server_cert_path(self) -> Path:
        return Path(self.tls_certfile) if self.tls_certfile else self.tls_dir / "server.crt"

    @property
    def server_key_path(self) -> Path:
        return Path(self.tls_keyfile) if self.tls_keyfile else self.tls_dir / "server.key"

    def tls_active(self) -> bool:
        """TLS en el socket LAN: explicito en config.json o, si no se indica, cuando hay certificados."""
        if self.tls_enabled is None:
            return self.server_cert_path.exists() and self.server_key_path.exists()
        return bool(self.tls_enabled)

    @property
    def cache_dir(self) -> Path:
        p = self.home / "cache"
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def log_dir(self) -> Path:
        p = self.home / "logs"
        p.mkdir(parents=True, exist_ok=True)
        return p


_CONFIG_KEYS = set(Config.__dataclass_fields__)


def load_config(path: Path | None = None) -> Config:
    """Carga ``config.json`` (lo crea con valores por defecto si no existe)."""
    path = path or (data_dir() / "config.json")
    cfg = Config()
    if path.exists():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ConfigError(f"No se pudo leer {path}: {exc}") from exc
        if not isinstance(raw, dict):
            raise ConfigError(f"{path} debe contener un objeto JSON")
        unknown = set(raw) - _CONFIG_KEYS
        if unknown:
            raise ConfigError(f"Claves desconocidas en {path}: {sorted(unknown)}")
        for k, v in raw.items():
            setattr(cfg, k, v)
    else:
        cfg.host = detect_lan_ip() or "127.0.0.1"
        out = {k: getattr(cfg, k) for k in ("host", "port", "media_roots", "priority_policy")}
        path.write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
    if not cfg.host:
        cfg.host = detect_lan_ip() or "127.0.0.1"
    validate_priority_policy(cfg.priority_policy)
    validate_limits(cfg)
    return cfg


def validate_limits(cfg: Config) -> None:
    w = cfg.remote_approval_wait_s
    # El hook de PermissionRequest tiene "timeout": 130 en settings.json; la espera debe caber holgada.
    if not isinstance(w, int) or isinstance(w, bool) or not 5 <= w <= 120:
        raise ConfigError("remote_approval_wait_s debe ser un entero entre 5 y 120")
    if not isinstance(cfg.pin_max_attempts, int) or not 1 <= cfg.pin_max_attempts <= 10:
        raise ConfigError("pin_max_attempts debe estar entre 1 y 10")
    if not isinstance(cfg.pin_lockout_s, int) or not 60 <= cfg.pin_lockout_s <= 86400:
        raise ConfigError("pin_lockout_s debe estar entre 60 y 86400")
    d = cfg.device_idle_expiry_days
    if not isinstance(d, int) or isinstance(d, bool) or not 1 <= d <= 3650:
        raise ConfigError("device_idle_expiry_days debe ser un entero entre 1 y 3650")
    if not isinstance(cfg.phone_devices_enabled, bool):
        raise ConfigError("phone_devices_enabled debe ser true o false")
    c = cfg.cache_max_mb
    if not isinstance(c, int) or isinstance(c, bool) or not 64 <= c <= 1_000_000:
        raise ConfigError("cache_max_mb debe ser un entero entre 64 y 1000000")
    if not isinstance(cfg.proxy_hw_encoder, bool):
        raise ConfigError("proxy_hw_encoder debe ser true o false")
    if cfg.tls_enabled not in (None, True, False):
        raise ConfigError("tls_enabled debe ser true, false o null (automatico)")


def validate_priority_policy(policy: dict) -> None:
    if not isinstance(policy, dict):
        raise ConfigError("priority_policy debe ser un objeto")
    for section in ("notification", "event"):
        for k, v in (policy.get(section) or {}).items():
            if v not in PRIORITIES:
                raise ConfigError(f"Prioridad invalida para {section}.{k}: {v!r}")
    if policy.get("default", "informativa") not in PRIORITIES:
        raise ConfigError("priority_policy.default invalida")


def check_bind_host(host: str, allow_all_interfaces: bool) -> None:
    """Rechaza binds peligrosos: todas las interfaces sin flag explicito, o IPs publicas."""
    if not host:
        raise ConfigError("Falta la IP del hub: pon \"host\" en config.json o usa serve --host <IP-del-PC>")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError as exc:
        raise ConfigError(f"host debe ser una IP literal, no {host!r}") from exc
    if ip.is_unspecified:
        if not allow_all_interfaces:
            raise ConfigError(
                f"Negado: {host} escucha en todas las interfaces. "
                "Usa la IP LAN del PC (p. ej. 192.168.1.50) o pasa --allow-all-interfaces si de verdad lo quieres."
            )
        return
    if not (ip.is_private or ip.is_loopback or ip.is_link_local):
        raise ConfigError(f"Negado: {host} no es una IP privada/LAN. El hub nunca se expone a Internet.")


def get_or_create_secret(cfg: Config) -> str:
    """Secreto compartido entre el script de hooks y el hub (solo localhost)."""
    p = cfg.secret_path
    if p.exists():
        value = p.read_text(encoding="utf-8").strip()
        if len(value) >= 32:
            return value
    value = secrets.token_urlsafe(32)
    p.write_text(value, encoding="utf-8")
    try:
        os.chmod(p, 0o600)  # En Windows solo afecta a solo-lectura; la ACL de %APPDATA% ya es del usuario.
    except OSError:
        pass
    return value


_acl_log = logging.getLogger("couchcode.acl")


def _icacls(args: list[str], what: Path) -> bool:
    try:
        res = subprocess.run(["icacls", *args], capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as exc:
        _acl_log.warning("no se pudo proteger %s con icacls: %s", what, exc)
        return False
    if res.returncode != 0:
        _acl_log.warning("icacls fallo (%s) al proteger %s: %s", res.returncode, what,
                         (res.stderr or res.stdout).strip()[:300])
        return False
    return True


def reset_acl_tree(path: Path) -> bool:
    """Hace que ``path`` y todo lo de dentro vuelvan a heredar la ACL del padre (``icacls /reset /T``).

    OpenSSL crea las claves privadas con una ACL propia (incluye Administradores); tras esto heredan la
    de la carpeta de datos (solo el usuario y SYSTEM). Nunca lanza.
    """
    if os.name != "nt":
        return True
    return _icacls([str(path), "/reset", "/T", "/C", "/Q"], path)


def lock_down_dir(path: Path) -> bool:
    """Deja la carpeta de datos solo para el usuario actual y SYSTEM (Windows, idempotente).

    Quita la herencia (``/inheritance:r``) y reemplaza los permisos (``/grant:r``) por control total
    heredable para el usuario y SYSTEM (por SID, ``*S-1-5-18``, para no depender del idioma de
    Windows). Los archivos de dentro heredan esa ACL. Nunca lanza: si falla, registra un aviso.
    """
    if os.name != "nt":
        try:
            os.chmod(path, 0o700)
            return True
        except OSError:
            return False
    user = os.environ.get("USERNAME")
    if not user:
        _acl_log.warning("no se pudo proteger %s: falta USERNAME", path)
        return False
    domain = os.environ.get("USERDOMAIN")
    principal = f"{domain}\\{user}" if domain else user
    return _icacls([str(path), "/inheritance:r", "/grant:r", f"{principal}:(OI)(CI)F", "*S-1-5-18:(OI)(CI)F"], path)
