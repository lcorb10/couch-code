"""CLI del hub: ``py -m couchcode_hub <comando>``.

Comandos:
  serve [--host IP] [--port N] [--allow-all-interfaces] [--no-loopback] [--no-tls]
  gen-certs [--ip IP] [--server-only] [--force]   (CA propia + certificado TLS del socket LAN)
  devices list
  devices revoke <id>
  media add <ruta> [--start 00:00:38] [--end 00:00:48] [--note "..."]
  media list
  show <ruta> [<ruta> ...] [--start T] [--end T] [--note "..."] [--ask "..."] [--priority P] [--wait S] [--json]
                       (ensena fotos/videos en la TV y espera la opinion del usuario, D20)
  feedback <solicitud> [--wait S] [--json]   (consulta la opinion de una revision enviada con show)
  pair-code            (pide un codigo nuevo al hub en marcha)
  set-pin [PIN]        (PIN para aprobar desde la TV; sin argumento se lee de stdin)
  info                 (rutas de datos y configuracion)
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import ipaddress
import json
import logging
import logging.handlers
import socket
import sys
import time
import urllib.error
import urllib.request

from .approval import PinError, save_pin
from .config import (SECRET_HEADER, ConfigError, check_bind_host, get_or_create_secret, load_config, lock_down_dir,
                     reset_acl_tree)
from .media import MediaError
from .services import compact_request, public_media, register_media
from .show import add_parsers as show_parsers
from .store import Store
from .tlsutil import TlsError, fingerprint, generate, server_context


def _setup_logging(cfg) -> None:
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fh = logging.handlers.RotatingFileHandler(cfg.log_dir / "hub.log", maxBytes=1_000_000, backupCount=3,
                                              encoding="utf-8")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler(sys.stderr)
    sh.setFormatter(fmt)
    root.addHandler(fh)
    root.addHandler(sh)


def _bind(host: str, port: int) -> socket.socket:
    fam = socket.AF_INET6 if ":" in host else socket.AF_INET
    s = socket.socket(fam, socket.SOCK_STREAM)
    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):  # Windows: impide que otro proceso secuestre el puerto
        s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    else:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind((host, port))
    s.set_inheritable(True)
    return s


def cmd_serve(args) -> int:
    from .app import create_app

    cfg = load_config()
    if args.host:
        cfg.host = args.host
    if args.port:
        cfg.port = args.port
    if args.no_loopback:
        cfg.loopback_listener = False
    check_bind_host(cfg.host, args.allow_all_interfaces)
    if args.no_tls:
        cfg.tls_enabled = False
    tls_ctx = None
    if cfg.tls_active():
        missing = [p for p in (cfg.server_cert_path, cfg.server_key_path) if not p.exists()]
        if missing:
            raise ConfigError(
                f"tls_enabled es true pero faltan {', '.join(str(p) for p in missing)}. "
                f"Crea los certificados con: py -m couchcode_hub gen-certs --ip {cfg.host}")
        try:
            tls_ctx = server_context(cfg.server_cert_path, cfg.server_key_path)
        except TlsError as exc:
            raise ConfigError(str(exc)) from exc
    _setup_logging(cfg)
    lock_down_dir(cfg.home)
    secret = get_or_create_secret(cfg)
    store = Store(cfg.db_path)
    app = create_app(cfg, store, secret)

    ip = ipaddress.ip_address(cfg.host)
    lan_host = cfg.host
    loop_host = "127.0.0.1" if cfg.loopback_listener and not ip.is_loopback and not ip.is_unspecified else None
    try:
        lan_sock = _bind(lan_host, cfg.port)
        loop_sock = _bind(loop_host, cfg.port) if loop_host else None
    except OSError as exc:
        print(f"ERROR: no se pudo abrir {lan_host} / {loop_host} puerto {cfg.port}: {exc}\n"
              "Comprueba que la IP existe en este PC (ipconfig) y que el puerto esta libre.", file=sys.stderr)
        return 2

    hub = app.state.hub
    code = hub.pairing.new_code()
    scheme = "https" if tls_ctx else "http"
    print("=" * 60)
    print(" Couch Code hub en marcha (solo LAN; aprobaciones remotas solo de una vez)")
    print(f"   {scheme}://{lan_host}:{cfg.port}/   (TV{' y telefono' if cfg.phone_devices_enabled else ''})")
    if loop_host:
        print(f"   http://{loop_host}:{cfg.port}/   (hooks y CLI, solo este PC)")
    if tls_ctx:
        print(" TLS activo (TLS 1.2+). Huella SHA-256 de la CA:")
        print(f"   {hub.ca_fingerprint or '(no se encontro ca.crt)'}")
        print(f"   Certificado de la CA para el telefono: {scheme}://{lan_host}:{cfg.port}/ca")
    else:
        print(" AVISO: sin TLS, los tokens y el PIN viajan en claro por la LAN (gen-certs lo activa).")
    if not cfg.phone_devices_enabled:
        print(" Celulares desactivados (phone_devices_enabled=false): solo se empareja la TV.")
    print(f" Codigo de emparejamiento: {code}   (un solo uso, caduca en {cfg.pairing_ttl_s // 60} min,")
    print(f"   maximo {cfg.pairing_max_attempts} intentos). Nuevo codigo: py -m couchcode_hub pair-code")
    print(f" Datos: {cfg.home}")
    print("=" * 60, flush=True)

    servers = [(_make_server(app, tls_ctx, lifespan="on", primary=True), [lan_sock])]
    if loop_sock is not None:
        # El socket loopback va en un segundo servidor sin TLS (el script de hooks no cambia).
        servers.append((_make_server(app, None, lifespan="off", primary=False), [loop_sock]))
    try:
        asyncio.run(_serve_all(servers))
    except KeyboardInterrupt:
        pass
    finally:
        store.close()
    return 0


def _make_server(app, ssl_ctx, *, lifespan: str, primary: bool):
    import uvicorn

    kw = {}
    if ssl_ctx is not None:
        kw["ssl_context_factory"] = lambda _config, _default: ssl_ctx
    config = uvicorn.Config(app, proxy_headers=False, ws_max_size=16 * 1024, ws_per_message_deflate=False,
                            access_log=False, server_header=False, lifespan=lifespan, log_config=None,
                            timeout_graceful_shutdown=3, limit_concurrency=100, **kw)
    if primary:
        return uvicorn.Server(config)

    class Quiet(uvicorn.Server):  # las senales (Ctrl+C) las captura solo el servidor primario
        @contextlib.contextmanager
        def capture_signals(self):
            yield

    return Quiet(config)


async def _serve_all(servers) -> None:
    """Ejecuta los servidores en el mismo bucle; si uno termina (Ctrl+C o fallo), se paran todos."""
    tasks = [asyncio.create_task(srv.serve(sockets=socks)) for srv, socks in servers]
    try:
        while True:
            if any(t.done() for t in tasks) or any(srv.should_exit for srv, _ in servers):
                break
            await asyncio.sleep(0.2)
    finally:
        for srv, _ in servers:
            srv.should_exit = True
        await asyncio.gather(*tasks, return_exceptions=True)


def _local_post(cfg, path: str, body: dict, timeout: float = 5.0) -> dict:
    secret = get_or_create_secret(cfg)
    req = urllib.request.Request(
        f"http://127.0.0.1:{cfg.port}{path}", data=json.dumps(body).encode(), method="POST",
        headers={"Content-Type": "application/json", SECRET_HEADER: secret})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read() or b"{}")


def cmd_devices(args) -> int:
    cfg = load_config()
    store = Store(cfg.db_path)
    try:
        if args.action == "list":
            devs = store.list_devices()
            if not devs:
                print("No hay dispositivos emparejados.")
            for d in devs:
                if d["revoked_at"]:
                    state = "REVOCADO"
                elif d.get("expired_at") or store.is_idle(d, cfg.device_idle_expiry_days * 86400):
                    state = "CADUCADO"
                elif d["kind"] == "phone" and not cfg.phone_devices_enabled:
                    state = "DESACT."
                else:
                    state = "activo"
                seen = time.strftime("%Y-%m-%d %H:%M", time.localtime(d["last_seen"])) if d["last_seen"] else "-"
                print(f"{d['id']}  {d['kind']:<5}  {state:<8}  ultimo uso {seen}  {d['name']}")
            return 0
        if not args.id:
            print("Falta el id: py -m couchcode_hub devices revoke <id>", file=sys.stderr)
            return 2
        if store.revoke_device(args.id):
            print(f"Dispositivo {args.id} revocado. Sus conexiones se cierran en menos de 10 s.")
            return 0
        print(f"No existe un dispositivo activo con id {args.id}.", file=sys.stderr)
        return 1
    finally:
        store.close()


def cmd_media(args) -> int:
    cfg = load_config()
    if args.action == "list":
        store = Store(cfg.db_path)
        try:
            for m in store.list_media():
                pm = public_media(m)
                meta = pm.get("meta") or {}
                print(f"{pm['id']}  {meta.get('kind', '?'):<5}  {pm['name']}  {pm['note']}")
        finally:
            store.close()
        return 0
    if not args.path:
        print("Falta la ruta: py -m couchcode_hub media add <ruta>", file=sys.stderr)
        return 2
    from pathlib import Path
    path = str(Path(args.path).expanduser().absolute())
    body = {"path": path, "start": args.start, "end": args.end, "note": args.note or ""}
    try:
        res = _local_post(cfg, "/v1/admin/media", body, timeout=60)
        print(f"Registrado en el hub: medio {res['media']['id']}, solicitud {res['request_id']}")
        return 0
    except urllib.error.HTTPError as exc:
        print(f"El hub rechazo el medio: {exc.read().decode('utf-8', 'replace')}", file=sys.stderr)
        return 1
    except (urllib.error.URLError, OSError):
        pass  # hub apagado: registro directo en la base
    store = Store(cfg.db_path)
    try:
        media, changes = register_media(cfg, store, path, args.start, args.end, args.note or "")
        for kind, rec in changes:
            store.add_event(kind, compact_request(rec, cfg.ws_message_max_chars))
        print(f"Hub apagado; registrado en la base: medio {media['id']} (se vera al reconectar).")
        return 0
    except MediaError as exc:
        print(f"Medio rechazado: {exc}", file=sys.stderr)
        return 1
    finally:
        store.close()


def cmd_pair_code(args) -> int:
    cfg = load_config()
    try:
        res = _local_post(cfg, "/v1/admin/pairing-code", {})
    except (urllib.error.URLError, OSError) as exc:
        print(f"No se pudo contactar al hub en 127.0.0.1:{cfg.port}: {exc}", file=sys.stderr)
        return 1
    print(f"Codigo de emparejamiento: {res['code']} (caduca en {res['expires_in'] // 60} min)")
    return 0


def cmd_set_pin(args) -> int:
    """Guarda solo el hash PBKDF2 del PIN. El PIN nunca se imprime ni se registra en logs."""
    cfg = load_config()
    pin = args.pin
    if pin is None:
        if sys.stdin.isatty():
            import getpass
            pin = getpass.getpass("PIN para aprobar desde la TV (4-8 digitos): ")
            if getpass.getpass("Repite el PIN: ") != pin:
                print("Los PIN no coinciden. No se cambio nada.", file=sys.stderr)
                return 1
        else:
            pin = sys.stdin.readline()
    pin = pin.strip()
    lock_down_dir(cfg.home)
    try:
        save_pin(cfg.pin_path, pin)
    except PinError as exc:
        print(f"PIN rechazado: {exc}. No se cambio nada.", file=sys.stderr)
        return 2
    print(f"PIN guardado como hash PBKDF2-SHA256 en {cfg.pin_path}. El hub lo usa sin reiniciar.")
    return 0


def cmd_gen_certs(args) -> int:
    """CA propia + certificado del servidor en <datos>/tls. Nunca pisa una CA sin --force."""
    cfg = load_config()
    ip = args.ip or cfg.host
    lock_down_dir(cfg.home)
    try:
        paths = generate(cfg.tls_dir, ip, force=args.force, server_only=args.server_only)
    except TlsError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    reset_acl_tree(cfg.tls_dir)  # las claves heredan la ACL de la carpeta (solo usuario y SYSTEM)
    print(("Certificado del servidor re-emitido" if args.server_only else "CA y certificado del servidor creados")
          + f" en {cfg.tls_dir}")
    print(f"  CA (publica, para instalar/fijar): {paths['ca.crt']}")
    print(f"  Huella SHA-256 de la CA: {fingerprint(paths['ca.crt'])}")
    print(f"  Servidor: {paths['server.crt']} (IP {ip}, 825 dias)")
    print("  Las claves privadas (ca.key, server.key) no salen de este PC ni van a git.")
    if args.force:
        print("  AVISO: CA nueva. La app de TV y el telefono deben recibir el nuevo ca.crt.")
    print("Reinicia el hub para usar TLS en el socket LAN.")
    return 0


def cmd_info(args) -> int:
    cfg = load_config()
    print(f"Datos:     {cfg.home}")
    print(f"Config:    {cfg.home / 'config.json'}")
    print(f"Secreto:   {cfg.secret_path} (no lo compartas)")
    print(f"PIN TV:    {'configurado' if cfg.pin_path.exists() else 'sin configurar'} ({cfg.pin_path})")
    print(f"Base:      {cfg.db_path}")
    print(f"Host:      {cfg.host}:{cfg.port}")
    from .show import hub_running
    print(f"Estado:    {'en marcha' if hub_running(cfg) else 'apagado'} (127.0.0.1:{cfg.port})")
    if cfg.tls_active():
        fp = fingerprint(cfg.ca_cert_path) if cfg.ca_cert_path.exists() else "(sin ca.crt)"
        print(f"TLS:       activo; CA {cfg.ca_cert_path}")
        print(f"Huella CA: {fp}")
    else:
        print("TLS:       desactivado (py -m couchcode_hub gen-certs)")
    print(f"Celulares: {'activados' if cfg.phone_devices_enabled else 'desactivados'}")
    print(f"Caducidad: tokens sin uso {cfg.device_idle_expiry_days} dias")
    print(f"Medios:    {cfg.media_roots}")
    print(f"Proxies:   {cfg.cache_dir / 'proxies'} (tope {cfg.cache_max_mb} MB)")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="couchcode_hub", description="Hub local de Couch Code (solo LAN)")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="inicia el hub")
    s.add_argument("--host")
    s.add_argument("--port", type=int)
    s.add_argument("--allow-all-interfaces", action="store_true",
                   help="permite 0.0.0.0 (no recomendado)")
    s.add_argument("--no-loopback", action="store_true", help="no abrir 127.0.0.1 para hooks")
    s.add_argument("--no-tls", action="store_true", help="socket LAN en HTTP aunque haya certificados")
    s.set_defaults(fn=cmd_serve)
    g = sub.add_parser("gen-certs", help="crea la CA propia y el certificado TLS del socket LAN")
    g.add_argument("--ip", help="IP LAN del PC (por defecto host de config.json)")
    g.add_argument("--server-only", action="store_true", help="re-emite solo el certificado del servidor")
    g.add_argument("--force", action="store_true", help="regenera la CA (rompe la TV emparejada)")
    g.set_defaults(fn=cmd_gen_certs)
    d = sub.add_parser("devices", help="lista o revoca dispositivos")
    d.add_argument("action", choices=["list", "revoke"])
    d.add_argument("id", nargs="?")
    d.set_defaults(fn=cmd_devices)
    m = sub.add_parser("media", help="registra medios para revisar")
    m.add_argument("action", choices=["add", "list"])
    m.add_argument("path", nargs="?")
    m.add_argument("--start")
    m.add_argument("--end")
    m.add_argument("--note", default="")
    m.set_defaults(fn=cmd_media)
    show_parsers(sub)
    sub.add_parser("pair-code", help="nuevo codigo de emparejamiento").set_defaults(fn=cmd_pair_code)
    sp = sub.add_parser("set-pin", help="PIN para aprobar permisos desde la TV (solo se guarda su hash)")
    sp.add_argument("pin", nargs="?", help="4-8 digitos; si se omite se lee de stdin")
    sp.set_defaults(fn=cmd_set_pin)
    sub.add_parser("info", help="rutas y configuracion").set_defaults(fn=cmd_info)
    args = p.parse_args(argv)
    try:
        return args.fn(args)
    except ConfigError as exc:
        print(f"ERROR de configuracion: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
