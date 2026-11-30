"""TLS del socket LAN: gen-certs (CA con restricciones), listener HTTPS real y /ca.crt."""

import asyncio
import json
import shutil
import socket
import ssl
import subprocess
import threading
import time
from pathlib import Path

import pytest

from couchcode_hub import __main__ as cli
from couchcode_hub.tlsutil import TlsError, find_openssl, fingerprint, generate, server_context

IP = "192.168.1.50"
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)

try:
    OPENSSL = find_openssl()
except TlsError:
    OPENSSL = None
pytestmark = pytest.mark.skipif(OPENSSL is None, reason="openssl no disponible")


@pytest.fixture(scope="module")
def certs(tmp_path_factory):
    d = tmp_path_factory.mktemp("tls")
    return generate(d, IP)


def x509_text(path: Path) -> str:
    return subprocess.run([OPENSSL, "x509", "-in", str(path), "-noout", "-text"], capture_output=True, text=True,
                          check=True, creationflags=NOWIN).stdout


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


# ---------------------------------------------------------------- certificados
def test_ca_has_constraints(certs):
    t = x509_text(certs["ca.crt"])
    assert "CN=Couch Code Local CA" in t or "CN = Couch Code Local CA" in t
    assert "CA:TRUE, pathlen:0" in t
    assert "Certificate Sign, CRL Sign" in t
    assert "X509v3 Name Constraints: critical" in t
    assert "IP:192.168.1.0/255.255.255.0" in t and "DNS:localhost" in t
    assert "ASN1 OID: prime256v1" in t or "NIST CURVE: P-256" in t


def test_server_cert_san_and_usage(certs):
    t = x509_text(certs["server.crt"])
    assert "IP Address:192.168.1.50" in t
    assert "TLS Web Server Authentication" in t
    assert "CA:FALSE" in t
    decoded = ssl._ssl._test_decode_cert(str(certs["server.crt"]))
    assert decoded["subjectAltName"] == (("IP Address", IP),)
    # Schannel (Windows) aplica la restriccion DNS de la CA al CN: debe ser un nombre permitido
    assert decoded["subject"] == ((("commonName", "localhost"),),)
    # 825 dias de validez
    nb = ssl.cert_time_to_seconds(decoded["notBefore"])
    na = ssl.cert_time_to_seconds(decoded["notAfter"])
    assert round((na - nb) / 86400) == 825


def test_gen_certs_never_overwrites_ca(tmp_path):
    d = tmp_path / "tls"
    p = generate(d, IP)
    ca_fp, srv = fingerprint(p["ca.crt"]), p["server.crt"].read_bytes()
    with pytest.raises(TlsError, match="--force"):
        generate(d, IP)
    assert fingerprint(p["ca.crt"]) == ca_fp and p["server.crt"].read_bytes() == srv
    # --server-only: misma CA, certificado nuevo
    generate(d, IP, server_only=True)
    assert fingerprint(p["ca.crt"]) == ca_fp and p["server.crt"].read_bytes() != srv
    # --force: CA nueva
    generate(d, IP, force=True)
    assert fingerprint(p["ca.crt"]) != ca_fp
    assert not [x for x in d.iterdir() if x.name.startswith("gen-")]  # sin restos temporales


def test_gen_certs_rejects_bad_ip_and_server_only_without_ca(tmp_path):
    for bad in ("0.0.0.0", "8.8.8.8", "127.0.0.1", "nombre", "fe80::1"):
        with pytest.raises(TlsError):
            generate(tmp_path / "a", bad)
    with pytest.raises(TlsError, match="sin --server-only"):
        generate(tmp_path / "b", IP, server_only=True)


def test_gen_certs_cli(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("COUCHCODE_HOME", str(tmp_path / "home"))
    calls = []
    monkeypatch.setattr(cli, "lock_down_dir", lambda p: calls.append(Path(p)) or True)
    monkeypatch.setattr(cli, "reset_acl_tree", lambda p: calls.append(("reset", Path(p))) or True)
    assert cli.main(["gen-certs", "--ip", IP]) == 0
    out = capsys.readouterr().out
    ca = tmp_path / "home" / "tls" / "ca.crt"
    assert fingerprint(ca) in out and str(ca) in out
    assert calls == [tmp_path / "home", ("reset", tmp_path / "home" / "tls")]
    assert cli.main(["gen-certs", "--ip", IP]) == 2
    assert "--server-only" in capsys.readouterr().err
    assert cli.main(["gen-certs", "--ip", IP, "--server-only"]) == 0


def test_serve_refuses_when_tls_enabled_without_files(tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("COUCHCODE_HOME", str(home))
    (home / "config.json").write_text(json.dumps({"host": "127.0.0.1", "port": free_port(), "tls_enabled": True}))
    assert cli.main(["serve"]) == 2
    err = capsys.readouterr().err
    assert "gen-certs" in err and "server.crt" in err


def test_tls_auto_enabled_when_files_exist(tmp_path, monkeypatch, certs):
    from couchcode_hub.config import Config
    monkeypatch.setenv("COUCHCODE_HOME", str(tmp_path / "home"))
    cfg = Config()
    assert not cfg.tls_active()
    shutil.copytree(certs["ca.crt"].parent, cfg.tls_dir)
    assert cfg.tls_active()
    cfg.tls_enabled = False
    assert not cfg.tls_active()


# ---------------------------------------------------------------- listener HTTPS real
class DualHub:
    """Hub real como en ``serve``: socket TLS (LAN) + socket HTTP en claro (loopback), mismo app."""

    def __init__(self, env, certs):
        self.lan_port, self.loop_port = free_port(), free_port()
        ctx = server_context(certs["server.crt"], certs["server.key"])
        self.servers = [
            (cli._make_server(env.app, ctx, lifespan="on", primary=True), [cli._bind("127.0.0.1", self.lan_port)]),
            (cli._make_server(env.app, None, lifespan="off", primary=False),
             [cli._bind("127.0.0.1", self.loop_port)]),
        ]
        self.thread = threading.Thread(target=lambda: asyncio.run(cli._serve_all(self.servers)), daemon=True)

    def __enter__(self):
        self.thread.start()
        for _ in range(200):
            if all(s.started for s, _ in self.servers):
                return self
            time.sleep(0.05)
        raise RuntimeError("el hub de prueba no arranco")

    def __exit__(self, *exc):
        self.servers[0][0].should_exit = True
        self.thread.join(10)


def raw_get(port, path, ctx=None, server_hostname=IP, host_header=IP):
    s = socket.create_connection(("127.0.0.1", port), timeout=5)
    if ctx is not None:
        s = ctx.wrap_socket(s, server_hostname=server_hostname)
    try:
        s.sendall(f"GET {path} HTTP/1.1\r\nHost: {host_header}\r\nConnection: close\r\n\r\n".encode())
        data = b""
        while chunk := s.recv(65536):
            data += chunk
        head, _, body = data.partition(b"\r\n\r\n")
        lines = head.decode("latin-1").split("\r\n")
        headers = {k.lower(): v.strip() for k, v in (ln.split(":", 1) for ln in lines[1:])}
        version = s.version() if ctx is not None else None
        return int(lines[0].split()[1]), headers, body, version
    finally:
        s.close()


@pytest.fixture
def tls_env(make_env, certs):
    return make_env(host=IP)


def test_https_with_pinned_ca_ok_and_default_client_fails(tls_env, certs):
    with DualHub(tls_env, certs) as hub:
        ctx = ssl.create_default_context(cafile=str(certs["ca.crt"]))
        status, headers, body, version = raw_get(hub.lan_port, "/v1/health", ctx)
        assert status == 200 and json.loads(body)["ok"] is True
        assert version == "TLSv1.3"
        assert headers["strict-transport-security"] == "max-age=31536000"
        # TLS 1.2 tambien se acepta
        ctx12 = ssl.create_default_context(cafile=str(certs["ca.crt"]))
        ctx12.maximum_version = ssl.TLSVersion.TLSv1_2
        assert raw_get(hub.lan_port, "/v1/health", ctx12)[3] == "TLSv1.2"
        # Cliente por defecto (almacen del sistema, sin nuestra CA): falla la verificacion
        with pytest.raises(ssl.SSLCertVerificationError):
            raw_get(hub.lan_port, "/v1/health", ssl.create_default_context())
        # Otra IP que no esta en el SAN: falla
        with pytest.raises(ssl.SSLCertVerificationError):
            raw_get(hub.lan_port, "/v1/health", ctx, server_hostname="192.168.1.51")
        # TLS 1.1 o menos: rechazado
        old = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        old.check_hostname, old.verify_mode = False, ssl.CERT_NONE
        with pytest.warns(DeprecationWarning):
            old.maximum_version = ssl.TLSVersion.TLSv1_1
        with pytest.raises(ssl.SSLError):
            raw_get(hub.lan_port, "/v1/health", old)


def test_loopback_listener_stays_plain_http(tls_env, certs):
    with DualHub(tls_env, certs) as hub:
        status, headers, body, _ = raw_get(hub.loop_port, "/v1/health", host_header="127.0.0.1")
        assert status == 200 and "strict-transport-security" not in headers
        # HTTP en claro contra el socket TLS no obtiene respuesta HTTP
        try:
            status, *_ = raw_get(hub.lan_port, "/v1/health")
        except (ConnectionError, OSError, ValueError, IndexError):
            status = None
        assert status != 200


def test_csp_uses_wss_over_tls(tls_env, certs):
    with DualHub(tls_env, certs) as hub:
        ctx = ssl.create_default_context(cafile=str(certs["ca.crt"]))
        _, headers, _, _ = raw_get(hub.lan_port, "/", ctx)
        assert f"connect-src 'self' wss://{IP}" in headers["content-security-policy"]
        _, headers, _, _ = raw_get(hub.loop_port, "/", host_header="127.0.0.1")
        assert "connect-src 'self' ws://127.0.0.1" in headers["content-security-policy"]


# ---------------------------------------------------------------- /ca.crt y /ca
def test_ca_endpoints(tmp_path, make_env, certs):
    shutil.copytree(certs["ca.crt"].parent, tmp_path / "home" / "tls")
    env = make_env()
    fp = fingerprint(certs["ca.crt"])
    with env.client() as c:
        r = c.get("/ca.crt")
        assert r.status_code == 200
        assert r.headers["content-type"] == "application/x-x509-ca-cert"
        assert r.content == certs["ca.crt"].read_bytes()
        assert b"PRIVATE KEY" not in r.content
        r = c.get("/ca")
        assert r.status_code == 200 and fp in r.text
        assert "Cifrado y credenciales" in r.text and "Ajustes de confianza de certificados" in r.text
        assert "script-src 'self'" in r.headers["content-security-policy"]


def test_ca_crt_404_without_ca(env):
    with env.client() as c:
        assert c.get("/ca.crt").status_code == 404
        assert "gen-certs" in c.get("/ca").text


@pytest.mark.parametrize("san", ["DNS:example.com", "IP:10.0.0.5", "IP:192.168.2.12"])
def test_ca_cannot_vouch_for_other_names(tmp_path, certs, san):
    """Aunque alguien robe ca.key, un certificado para otro sitio no valida (nameConstraints)."""
    from couchcode_hub import tlsutil
    tlsutil._genkey(OPENSSL, tmp_path / "k.key")
    tlsutil._write_conf(tmp_path / "x.cnf", "localhost", ["basicConstraints = critical,CA:FALSE",
                                                         "extendedKeyUsage = serverAuth", f"subjectAltName = {san}"])
    tlsutil._run(OPENSSL, ["req", "-x509", "-new", "-config", str(tmp_path / "x.cnf"), "-key", str(tmp_path / "k.key"),
                           "-CA", str(certs["ca.crt"]), "-CAkey", str(certs["ca.key"]), "-days", "30",
                           "-out", str(tmp_path / "x.crt")])
    r = subprocess.run([OPENSSL, "verify", "-CAfile", str(certs["ca.crt"]), str(tmp_path / "x.crt")],
                       capture_output=True, text=True, creationflags=NOWIN)
    assert r.returncode != 0 and "subtree" in (r.stdout + r.stderr)
