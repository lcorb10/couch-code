"""TLS del socket LAN: CA propia, certificado de servidor y contexto ``ssl`` (solo biblioteca estandar).

Los certificados se generan con la CLI de OpenSSL que trae Git para Windows (sin dependencias de
Python nuevas). La CA esta limitada con ``nameConstraints`` a la subred local y a ``localhost``, con
``pathlen:0``, para que no sirva para suplantar ningun otro sitio aunque se instale en el telefono.

La app de TV fija (pinning) esta CA; por eso nunca se regenera sin ``--force``. Re-emitir solo el
certificado del servidor (``--server-only``) mantiene la CA y no rompe la TV emparejada.
"""

from __future__ import annotations

import hashlib
import ipaddress
import os
import secrets
import shutil
import ssl
import subprocess
import tempfile
from pathlib import Path

CA_CN = "Couch Code Local CA"
# Windows (CryptoAPI/Schannel) compara el CN del servidor con las restricciones DNS de la CA y rechaza
# cualquier CN fuera de ellas. "localhost" esta permitido; los clientes validan contra el SAN (la IP).
SERVER_CN = "localhost"
CA_DAYS = 3650
SERVER_DAYS = 825
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_OPENSSL_CANDIDATES = (
    r"C:\Program Files\Git\mingw64\bin\openssl.exe",
    r"C:\Program Files\Git\usr\bin\openssl.exe",
)


class TlsError(Exception):
    """Fallo al generar o cargar los certificados."""


def tls_paths(tls_dir: Path) -> dict[str, Path]:
    return {name: tls_dir / name for name in ("ca.crt", "ca.key", "server.crt", "server.key")}


def find_openssl() -> str:
    env = os.environ.get("COUCHCODE_OPENSSL")
    if env and Path(env).is_file():
        return env
    found = shutil.which("openssl")
    if found:
        return found
    for cand in _OPENSSL_CANDIDATES:
        if Path(cand).is_file():
            return cand
    raise TlsError("No se encontro openssl. Instala Git para Windows o define COUCHCODE_OPENSSL con la ruta a openssl.exe.")


def _run(openssl: str, args: list[str]) -> str:
    try:
        res = subprocess.run([openssl, *args], capture_output=True, text=True, timeout=60, creationflags=NOWIN,
                             stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as exc:
        raise TlsError(f"openssl no pudo ejecutarse: {exc}") from exc
    if res.returncode != 0:
        raise TlsError(f"openssl {args[0]} fallo: {(res.stderr or res.stdout).strip()[:500]}")
    return res.stdout


def _write_conf(path: Path, cn: str, ext: list[str]) -> None:
    path.write_text("\n".join([
        "[req]", "distinguished_name = dn", "prompt = no", "x509_extensions = ext", "",
        "[dn]", f"CN = {cn}", "", "[ext]", *ext, ""]), encoding="ascii")


def _genkey(openssl: str, out: Path) -> None:
    _run(openssl, ["genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256", "-out", str(out)])


def _lan_subnet(ip: ipaddress.IPv4Address) -> ipaddress.IPv4Network:
    return ipaddress.ip_network(f"{ip}/24", strict=False)


def check_server_ip(ip_text: str) -> ipaddress.IPv4Address:
    try:
        ip = ipaddress.ip_address(ip_text)
    except ValueError as exc:
        raise TlsError(f"--ip debe ser una IPv4 literal, no {ip_text!r}") from exc
    if ip.version != 4 or not ip.is_private or ip.is_unspecified or ip.is_loopback:
        raise TlsError(f"--ip debe ser la IPv4 privada del PC en la LAN (p. ej. 192.168.1.50), no {ip_text}")
    return ip


def generate(tls_dir: Path, ip_text: str, *, force: bool = False, server_only: bool = False,
             openssl: str | None = None) -> dict[str, Path]:
    """Crea la CA (si procede) y el certificado de servidor. Devuelve las rutas.

    - Sin opciones: crea CA + servidor; falla si ya hay una CA.
    - ``server_only``: re-emite solo el certificado del servidor con la CA existente.
    - ``force``: regenera la CA (rompe la TV y el telefono que la tengan instalada).
    """
    ip = check_server_ip(ip_text)
    if force and server_only:
        raise TlsError("--force y --server-only no se pueden combinar")
    openssl = openssl or find_openssl()
    tls_dir.mkdir(parents=True, exist_ok=True)
    paths = tls_paths(tls_dir)
    ca_exists = paths["ca.crt"].exists() or paths["ca.key"].exists()
    if server_only:
        if not (paths["ca.crt"].exists() and paths["ca.key"].exists()):
            raise TlsError(f"No hay CA en {tls_dir}; ejecuta gen-certs sin --server-only")
    elif ca_exists and not force:
        raise TlsError(
            f"Ya existe una CA en {tls_dir}. Regenerarla rompe la app de TV que la tiene fijada y el telefono "
            "que la instalo. Para renovar solo el certificado del servidor usa --server-only; para crear una "
            "CA nueva de todos modos usa --force.")

    subnet = _lan_subnet(ip)
    work = Path(tempfile.mkdtemp(prefix="gen-", dir=tls_dir))
    try:
        if server_only:
            ca_crt, ca_key = paths["ca.crt"], paths["ca.key"]
        else:
            ca_crt, ca_key = work / "ca.crt", work / "ca.key"
            _genkey(openssl, ca_key)
            _write_conf(work / "ca.cnf", CA_CN, [
                "basicConstraints = critical,CA:TRUE,pathlen:0",
                "keyUsage = critical,keyCertSign,cRLSign",
                "subjectKeyIdentifier = hash",
                f"nameConstraints = critical,permitted;IP:{subnet.network_address}/{subnet.netmask},"
                "permitted;DNS:localhost",
            ])
            _run(openssl, ["req", "-x509", "-new", "-config", str(work / "ca.cnf"), "-key", str(ca_key),
                           "-sha256", "-days", str(CA_DAYS), "-set_serial", "0x" + secrets.token_hex(16),
                           "-out", str(ca_crt)])
        _genkey(openssl, work / "server.key")
        _write_conf(work / "server.cnf", SERVER_CN, [
            "basicConstraints = critical,CA:FALSE",
            "keyUsage = critical,digitalSignature",
            "extendedKeyUsage = serverAuth",
            f"subjectAltName = IP:{ip}",
            "subjectKeyIdentifier = hash",
            "authorityKeyIdentifier = keyid",
        ])
        _run(openssl, ["req", "-x509", "-new", "-config", str(work / "server.cnf"), "-key", str(work / "server.key"),
                       "-CA", str(ca_crt), "-CAkey", str(ca_key), "-sha256", "-days", str(SERVER_DAYS),
                       "-set_serial", "0x" + secrets.token_hex(16), "-out", str(work / "server.crt")])
        _run(openssl, ["verify", "-CAfile", str(ca_crt), "-purpose", "sslserver", str(work / "server.crt")])
        # Solo al final, con todo verificado, se reemplazan los archivos.
        names = ["server.key", "server.crt"] + ([] if server_only else ["ca.key", "ca.crt"])
        for name in names:
            os.replace(work / name, paths[name])
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return paths


def fingerprint(cert_path: Path) -> str:
    """SHA-256 del certificado en DER, en el formato AA:BB:... que muestran Android, iOS y openssl."""
    der = ssl.PEM_cert_to_DER_cert(Path(cert_path).read_text(encoding="ascii"))
    digest = hashlib.sha256(der).hexdigest().upper()
    return ":".join(digest[i:i + 2] for i in range(0, len(digest), 2))


def server_context(certfile: Path, keyfile: Path) -> ssl.SSLContext:
    """Contexto de servidor: TLS 1.2 como minimo (1.3 se negocia si el cliente puede), solo ECDHE + AEAD."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.set_ciphers("ECDHE+AESGCM:ECDHE+CHACHA20")
    ctx.options |= ssl.OP_NO_COMPRESSION | ssl.OP_CIPHER_SERVER_PREFERENCE
    try:
        ctx.load_cert_chain(str(certfile), str(keyfile))
    except (OSError, ssl.SSLError) as exc:
        raise TlsError(f"No se pudo cargar {certfile} / {keyfile}: {exc}") from exc
    ctx.set_alpn_protocols(["http/1.1"])
    return ctx
