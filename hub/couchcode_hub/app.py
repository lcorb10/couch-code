"""Aplicacion FastAPI del hub. Ver ``docs/api.md`` para la referencia de interfaces."""

from __future__ import annotations

import asyncio
import contextlib
import hmac
from html import escape as html_escape
import ipaddress
import json
import logging
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError

from . import __version__
from .approval import PinGuard, load_pin, verify_pin
from .config import SECRET_HEADER, Config
from .intake import CORR_RE, AnswerError, HookError, process_hook, validate_answers
from .media import MIME, MediaError, thumbnail, validate_media_path
from .pairing import PairingManager
from .ratelimit import TokenBucket
from .proxy import PROXY_MIME, proxy_path, touch
from .services import (SHOW_PRIORITIES, VERDICTS, ShowError, compact_request, create_show_request, feedback_state,
                       public_media, public_request, register_media)
from .store import DECIDABLE_TYPES, OPEN_STATUSES, STATUSES, Store
from .textutil import clean, short_id
from .tlsutil import fingerprint

log = logging.getLogger("couchcode.hub")
audit = logging.getLogger("couchcode.audit")

STATIC_DIR = Path(__file__).parent / "static"
HOOK_PATH = "/v1/hooks/claude"
LOOPBACK = {"127.0.0.1", "::1"}
TOUCH_INTERVAL_S = 60  # last_seen se escribe como mucho una vez por minuto y dispositivo


@dataclass
class Hub:
    cfg: Config
    store: Store
    secret: str
    pairing: PairingManager
    hook_bucket: TokenBucket
    device_bucket: TokenBucket
    pair_bucket: TokenBucket
    allowed_hosts: set[str]
    decision_bucket: TokenBucket
    pin_guard: PinGuard
    ws_conns: dict = field(default_factory=dict)  # WebSocket -> device_id
    waiters: dict = field(default_factory=dict)  # corr -> asyncio.Event (long poll del hook)
    fb_waiters: dict = field(default_factory=dict)  # request_id -> asyncio.Event (long poll de `show`)
    ca_fingerprint: str | None = None

    def authenticate(self, token: str) -> dict | None:
        """Token -> dispositivo activo. Rechaza revocados, caducados por inactividad y celulares desactivados."""
        if not token:
            return None
        dev = self.store.device_by_token(token, idle_expiry_s=self.cfg.device_idle_expiry_days * 86400)
        if dev is None:
            return None
        if dev["kind"] == "phone" and not self.cfg.phone_devices_enabled:
            return None
        self.store.touch_device(dev["id"], dev.get("last_seen"), TOUCH_INTERVAL_S)
        return dev

    def wake(self, corr: str | None) -> None:
        ev = self.waiters.pop(corr, None) if corr else None
        if ev is not None:
            ev.set()

    async def publish(self, changes: list[tuple[str, dict]]) -> None:
        for kind, rec in changes:
            self.wake(rec.get("corr"))
            ev = self.fb_waiters.pop(rec.get("id"), None)
            if ev is not None:
                ev.set()
            payload = compact_request(rec, self.cfg.ws_message_max_chars)
            eid = self.store.add_event(kind, payload)
            msg = json.dumps({"type": "event", "id": eid, "kind": kind, "request": payload},
                             ensure_ascii=False, separators=(",", ":"))
            for ws in list(self.ws_conns):
                try:
                    await ws.send_text(msg)
                except Exception:  # conexion rota: se limpia en su propio bucle
                    self.ws_conns.pop(ws, None)


# ---------------------------------------------------------------- middleware ASGI
class GuardMiddleware:
    """Valida Host/Origin (anti DNS-rebinding), limita el cuerpo y agrega cabeceras de seguridad."""

    def __init__(self, app, hub_getter):
        self.app = app
        self.hub_getter = hub_getter

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        hub: Hub = self.hub_getter()
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        host = _strip_port(headers.get("host", ""))
        if not _host_allowed(host, hub):
            return await _reject(scope, receive, send, 400, "host_no_permitido")
        origin = headers.get("origin")
        if origin and not _origin_allowed(origin, hub):
            return await _reject(scope, receive, send, 403, "origen_no_permitido")
        if scope["type"] == "websocket":
            return await self.app(scope, receive, send)

        limit = hub.cfg.hook_max_bytes if scope["path"] == HOOK_PATH else hub.cfg.api_max_bytes
        clen = headers.get("content-length")
        if clen is not None:
            try:
                if int(clen) > limit:
                    return await _reject(scope, receive, send, 413, "cuerpo_demasiado_grande")
            except ValueError:
                return await _reject(scope, receive, send, 400, "content_length_invalido")
        # Lee el cuerpo completo con tope y luego lo reinyecta.
        body = b""
        more = True
        while more:
            msg = await receive()
            if msg["type"] == "http.disconnect":
                return
            body += msg.get("body", b"")
            if len(body) > limit:
                return await _reject(scope, receive, send, 413, "cuerpo_demasiado_grande")
            more = msg.get("more_body", False)
        replayed = False

        async def replay():
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        host_hdr = headers.get("host", "")
        secure = scope.get("scheme") == "https"
        ws_scheme = "wss" if secure else "ws"

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                hdrs = list(message.get("headers", []))
                extra = {
                    b"x-content-type-options": b"nosniff",
                    b"referrer-policy": b"no-referrer",
                    b"x-frame-options": b"DENY",
                    b"cross-origin-resource-policy": b"same-origin",
                    b"content-security-policy": (
                        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' blob:; "
                        f"media-src 'self' blob:; connect-src 'self' {ws_scheme}://{host_hdr}; base-uri 'none'; "
                        "form-action 'none'; frame-ancestors 'none'"
                    ).encode("latin-1"),
                }
                if secure:  # solo en respuestas TLS; el socket loopback sigue en HTTP
                    extra[b"strict-transport-security"] = b"max-age=31536000"
                if scope["path"].startswith("/v1/") and not scope["path"].startswith("/v1/media/"):
                    extra[b"cache-control"] = b"no-store"
                present = {k.lower() for k, _ in hdrs}
                hdrs += [(k, v) for k, v in extra.items() if k not in present]
                message = {**message, "headers": hdrs}
            await send(message)

        return await self.app(scope, replay, send_wrapper)


def _strip_port(host: str) -> str:
    host = host.strip().lower()
    if host.startswith("["):
        return host[1: host.find("]")] if "]" in host else host
    return host.rsplit(":", 1)[0] if host.count(":") == 1 else host


def _host_allowed(host: str, hub: Hub) -> bool:
    if host in hub.allowed_hosts:
        return True
    if "*private*" in hub.allowed_hosts:
        try:
            ip = ipaddress.ip_address(host)
            return ip.is_private or ip.is_loopback
        except ValueError:
            return False
    return False


def _origin_allowed(origin: str, hub: Hub) -> bool:
    for scheme in ("http://", "https://"):
        if origin.lower().startswith(scheme):
            return _host_allowed(_strip_port(origin[len(scheme):].split("/", 1)[0]), hub)
    return False


async def _reject(scope, receive, send, status: int, code: str):
    if scope["type"] == "websocket":
        await send({"type": "websocket.close", "code": 1008})
        return
    body = json.dumps({"error": code}).encode()
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})


# ---------------------------------------------------------------- modelos
class PairBody(BaseModel):
    code: str = Field(min_length=6, max_length=6, pattern=r"^\d{6}$")
    device_name: str = Field(min_length=1, max_length=40)
    kind: Literal["tv", "phone"]


class PostponeBody(BaseModel):
    minutes: int | None = Field(default=None, ge=1, le=1440)


class DecisionBody(BaseModel):
    behavior: Literal["allow", "deny"]
    pin: str | None = Field(default=None, max_length=16)
    # Solo para registros "question": {"<texto de la pregunta>": "<etiqueta o texto libre>"}.
    # Se valida a mano (422 respuesta_invalida) para dar un motivo claro a la TV.
    answers: object | None = None


# Resolucion segun tipo de registro, decision y lugar ("tv" / "celular").
RESOLUTIONS = {
    ("permission", "allow"): "aprobada_en_", ("permission", "deny"): "denegada_en_",
    ("question", "allow"): "respondida_en_", ("question", "deny"): "denegada_en_",
    ("plan", "allow"): "plan_aprobado_en_", ("plan", "deny"): "plan_rechazado_en_",
}


class MediaBody(BaseModel):
    path: str = Field(min_length=1, max_length=1024)
    start: str | None = Field(default=None, max_length=16)
    end: str | None = Field(default=None, max_length=16)
    note: str = Field(default="", max_length=500)


class MediaShowBody(BaseModel):
    media_ids: list[str] = Field(min_length=1, max_length=20)
    note: str = Field(default="", max_length=2000)
    ask: str | None = Field(default=None, max_length=1000)
    priority: str = "requiere_atencion"
    project: str = Field(default="", max_length=260)


FEEDBACK_MAX_CHARS = 1000


def validate_feedback(raw: bytes) -> tuple[str, str]:
    """Cuerpo de ``POST /v1/requests/{id}/feedback`` -> (veredicto, texto limpio). Lanza ValueError con el motivo."""
    try:
        body = json.loads(raw or b"")
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise ValueError("el cuerpo no es JSON")
    if not isinstance(body, dict):
        raise ValueError("el cuerpo debe ser un objeto")
    verdict = body.get("verdict")
    if verdict not in VERDICTS:
        raise ValueError("verdict debe ser ok, problema o comentario")
    text = body.get("text")
    if text is None:
        text = ""
    if not isinstance(text, str):
        raise ValueError("text debe ser texto")
    if len(text) > FEEDBACK_MAX_CHARS * 2:
        raise ValueError(f"el texto supera {FEEDBACK_MAX_CHARS} caracteres")
    if any(unicodedata.category(ch) == "Cc" for ch in text):
        raise ValueError("el texto no puede tener caracteres de control ni saltos de linea")
    cleaned = clean(text, FEEDBACK_MAX_CHARS + 1)
    if len(cleaned) > FEEDBACK_MAX_CHARS:
        raise ValueError(f"el texto supera {FEEDBACK_MAX_CHARS} caracteres")
    if verdict == "comentario" and not cleaned:
        raise ValueError("un comentario necesita texto")
    return verdict, cleaned


# ---------------------------------------------------------------- fabrica
def create_app(cfg: Config, store: Store, secret: str, allowed_hosts: set[str] | None = None) -> FastAPI:
    if allowed_hosts is None:
        allowed_hosts = {"127.0.0.1", "localhost", "::1"}
        try:
            if ipaddress.ip_address(cfg.host).is_unspecified:
                allowed_hosts.add("*private*")
            else:
                allowed_hosts.add(cfg.host)
        except ValueError:
            pass

    hub = Hub(
        cfg=cfg, store=store, secret=secret,
        pairing=PairingManager(cfg.pairing_ttl_s, cfg.pairing_max_attempts),
        hook_bucket=TokenBucket(cfg.hook_rate_per_sec, cfg.hook_rate_burst),
        device_bucket=TokenBucket(cfg.device_rate_per_sec, cfg.device_rate_burst),
        pair_bucket=TokenBucket(10 / 60, 10),
        allowed_hosts=allowed_hosts,
        decision_bucket=TokenBucket(cfg.decision_rate_per_sec, cfg.decision_rate_burst),
        pin_guard=PinGuard(cfg.pin_max_attempts, cfg.pin_lockout_s),
    )
    if cfg.ca_cert_path.exists():
        try:
            hub.ca_fingerprint = fingerprint(cfg.ca_cert_path)
        except (OSError, ValueError):
            log.warning("no se pudo leer %s", cfg.ca_cert_path)
    stale = store.clear_stale_awaiting()
    if stale:
        log.info("%s permisos dejaron de esperar decision remota (reinicio del hub)", stale)

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        task = asyncio.create_task(_housekeeping(hub))
        try:
            yield
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    app = FastAPI(title="Couch Code hub", version=__version__, docs_url=None, redoc_url=None,
                  openapi_url=None, lifespan=lifespan)
    app.state.hub = hub
    app.add_middleware(GuardMiddleware, hub_getter=lambda: hub)

    # ------------------------------------------------ dependencias
    def client_ip(request: Request) -> str:
        return request.client.host if request.client else ""

    def require_local_secret(request: Request) -> None:
        if client_ip(request) not in LOOPBACK:
            raise HTTPException(403, "solo_localhost")
        given = request.headers.get(SECRET_HEADER, "")
        if not hmac.compare_digest(given.encode(), hub.secret.encode()):
            raise HTTPException(401, "secreto_invalido")

    def require_device(request: Request) -> dict:
        auth = request.headers.get("authorization", "")
        token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        dev = hub.authenticate(token)
        if not dev:
            raise HTTPException(401, "no_autorizado", headers={"WWW-Authenticate": "Bearer"})
        if not hub.device_bucket.allow(dev["id"]):
            raise HTTPException(429, "demasiadas_peticiones")
        return dev

    # ------------------------------------------------ manejo de errores
    @app.exception_handler(HTTPException)
    async def http_exc(request: Request, exc: HTTPException):
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code, headers=exc.headers)

    @app.exception_handler(Exception)
    async def any_exc(request: Request, exc: Exception):
        log.exception("error no controlado en %s", request.url.path)
        return JSONResponse({"error": "error_interno"}, status_code=500)

    # ------------------------------------------------ paginas
    @app.get("/", include_in_schema=False)
    async def index():
        page = "index.html" if hub.cfg.phone_devices_enabled else "phone_disabled.html"
        return FileResponse(STATIC_DIR / page, media_type="text/html; charset=utf-8",
                            headers={"Cache-Control": "no-store"})

    # ------------------------------------------------ CA publica (no es secreta)
    @app.get("/ca.crt", include_in_schema=False)
    async def ca_cert():
        if not hub.cfg.ca_cert_path.exists():
            raise HTTPException(404, "ca_no_disponible")
        return FileResponse(hub.cfg.ca_cert_path, media_type="application/x-x509-ca-cert",
                            filename="couch-code-ca.crt", headers={"Cache-Control": "no-store"})

    @app.get("/ca", include_in_schema=False)
    async def ca_page():
        fp = hub.ca_fingerprint or "(todavia no hay CA: ejecuta gen-certs en el PC)"
        html = CA_PAGE.replace("{{FINGERPRINT}}", html_escape(fp))
        return HTMLResponse(html, headers={"Cache-Control": "no-store"})

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/v1/health")
    async def health():
        return {"ok": True, "version": __version__}

    # ------------------------------------------------ hooks (solo localhost + secreto)
    @app.post(HOOK_PATH, status_code=204, dependencies=[Depends(require_local_secret)])
    async def hook_intake(request: Request):
        if not hub.hook_bucket.allow("hooks"):
            raise HTTPException(429, "demasiados_hooks")
        raw = await request.body()
        try:
            payload = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise HTTPException(400, "json_invalido")
        try:
            changes = process_hook(payload, hub.store, hub.cfg)
        except HookError as exc:
            raise HTTPException(400, str(exc))
        await hub.publish(changes)
        # 204 sin cuerpo: un hook http de Claude Code nunca recibe aqui una decision.
        return Response(status_code=204)

    # ------------------------------------------------ administracion local
    @app.post("/v1/admin/pairing-code", dependencies=[Depends(require_local_secret)])
    async def admin_pairing_code():
        code = hub.pairing.new_code()
        log.info("nuevo codigo de emparejamiento generado (caduca en %ss)", hub.cfg.pairing_ttl_s)
        return {"code": code, "expires_in": hub.cfg.pairing_ttl_s}

    def _decision_state(rec: dict | None) -> dict:
        decision = rec.get("decision") if rec else None
        if decision not in ("allow", "deny"):
            decision = None
        by = rec.get("decided_by") if decision else None
        answers = rec.get("answers") if decision == "allow" and rec.get("type") == "question" else None
        return {"decision": decision, "by": by if by in ("tv", "phone") else None,
                "answers": answers if isinstance(answers, dict) else None,
                "wait_s": hub.cfg.remote_approval_wait_s,
                # closed: nadie puede decidir ya (caducado, atendido en el PC o desconocido).
                "closed": decision is None and not (rec and rec.get("awaiting_decision"))}

    def _check_corr(corr: str) -> None:
        if not CORR_RE.match(corr):
            raise HTTPException(400, "corr_invalida")

    @app.get("/v1/admin/decisions/{corr}", dependencies=[Depends(require_local_secret)])
    async def admin_decision_poll(corr: str, timeout: float = 25.0):
        _check_corr(corr)
        timeout = max(0.0, min(float(timeout), 30.0))
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            ev = hub.waiters.setdefault(corr, asyncio.Event())  # antes de leer: no se pierde un aviso
            state = _decision_state(hub.store.get_request_by_corr(corr))
            left = deadline - loop.time()
            if state["decision"] or state["closed"] or left <= 0:
                return state
            # Se re-lee la base al menos cada 5 s por si otro proceso cambio el registro.
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(ev.wait(), timeout=min(left, 5.0))

    @app.post("/v1/admin/decisions/{corr}/expire", dependencies=[Depends(require_local_secret)])
    async def admin_decision_expire(corr: str):
        _check_corr(corr)
        upd = hub.store.expire_decision(corr)
        if upd:
            log.info("permiso %s sin respuesta remota a tiempo; sigue en la terminal del PC", upd["id"])
            await hub.publish([("request.updated", upd)])
        else:
            hub.wake(corr)
        return _decision_state(hub.store.get_request_by_corr(corr))

    @app.post("/v1/admin/media", dependencies=[Depends(require_local_secret)])
    async def admin_media(body: MediaBody):
        try:
            media, changes = await asyncio.to_thread(
                register_media, hub.cfg, hub.store, body.path, body.start, body.end, body.note)
        except MediaError as exc:
            raise HTTPException(400, f"medio_rechazado: {exc}")
        await hub.publish(changes)
        return {"media": public_media(media), "request_id": changes[0][1]["id"]}

    @app.post("/v1/admin/media/show", dependencies=[Depends(require_local_secret)])
    async def admin_media_show(body: MediaShowBody):
        """La CLI `show` ya genero los proxies; aqui se crea la solicitud y se avisa a la TV (D20)."""
        if body.priority not in SHOW_PRIORITIES:
            raise HTTPException(400, "prioridad_invalida")
        try:
            rec = create_show_request(hub.cfg, hub.store, body.media_ids, body.note, body.ask, body.priority,
                                      body.project)
        except ShowError as exc:
            raise HTTPException(400, f"show_rechazado: {exc}")
        await hub.publish([("request.created", rec)])
        log.info("revision de medios %s creada con %s elemento(s)", rec["id"], len(rec["detail"]["items"]))
        return {"request_id": rec["id"], "items": rec["detail"]["items"]}

    @app.get("/v1/admin/feedback/{req_id}", dependencies=[Depends(require_local_secret)])
    async def admin_feedback_poll(req_id: str, timeout: float = 25.0):
        req_id = req_id[:40]
        timeout = max(0.0, min(float(timeout), 30.0))
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            ev = hub.fb_waiters.setdefault(req_id, asyncio.Event())  # antes de leer: no se pierde un aviso
            rec = hub.store.get_request(req_id)
            if not rec or rec["type"] != "media_review":
                hub.fb_waiters.pop(req_id, None)
                raise HTTPException(404, "no_encontrada")
            state = feedback_state(rec)
            left = deadline - loop.time()
            if state["status"] in ("respondida", "descartada") or left <= 0:
                return state
            # Se re-lee la base al menos cada 5 s por si otro proceso cambio el registro.
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(ev.wait(), timeout=min(left, 5.0))

    # ------------------------------------------------ emparejamiento
    @app.post("/v1/pair")
    async def pair(body: PairBody, request: Request):
        ip = client_ip(request)
        if not hub.pair_bucket.allow(ip):
            raise HTTPException(429, "demasiados_intentos")
        if body.kind == "phone" and not hub.cfg.phone_devices_enabled:
            log.warning("emparejamiento de celular rechazado (desactivados) ip=%s", ip)
            raise HTTPException(403, "celulares_desactivados")
        name = clean(body.device_name, 40)
        if not name:
            raise HTTPException(422, "nombre_invalido")
        res = hub.pairing.try_consume(body.code)
        if not res.ok:
            log.warning("emparejamiento fallido ip=%s motivo=%s", ip, res.reason)
            raise HTTPException(401 if res.reason == "invalid" else 410, f"codigo_{res.reason}")
        dev, token = hub.store.add_device(name, body.kind)
        log.info("dispositivo emparejado id=%s tipo=%s ip=%s", dev["id"], dev["kind"], ip)
        return {"device_id": dev["id"], "device_name": dev["name"], "kind": dev["kind"], "token": token}

    @app.get("/v1/me")
    async def me(dev: dict = Depends(require_device)):
        return {"device_id": dev["id"], "device_name": dev["name"], "kind": dev["kind"]}

    # ------------------------------------------------ solicitudes
    @app.get("/v1/requests")
    async def list_requests(status: str | None = "open", limit: int = 50, dev: dict = Depends(require_device)):
        if status not in (None, "open", "all") + STATUSES:
            raise HTTPException(400, "estado_invalido")
        items = hub.store.list_requests(None if status == "all" else status, limit)
        _, hi = hub.store.event_bounds()
        return {"last_event_id": hi, "requests": [public_request(r, 500) for r in items]}

    @app.get("/v1/requests/{req_id}")
    async def get_request(req_id: str, dev: dict = Depends(require_device)):
        rec = hub.store.get_request(req_id[:40])
        if not rec:
            raise HTTPException(404, "no_encontrada")
        return public_request(rec)

    @app.post("/v1/requests/{req_id}/seen")
    async def mark_seen(req_id: str, dev: dict = Depends(require_device)):
        rec = hub.store.get_request(req_id[:40])
        if not rec:
            raise HTTPException(404, "no_encontrada")
        if rec["status"] not in OPEN_STATUSES:
            raise HTTPException(409, "ya_resuelta")
        upd = hub.store.update_request(rec["id"], status="seen", postponed_until=None)
        await hub.publish([("request.updated", upd)])
        log.info("solicitud %s marcada vista por %s", rec["id"], dev["id"])
        return public_request(upd)

    @app.post("/v1/requests/{req_id}/postpone")
    async def postpone(req_id: str, request: Request, dev: dict = Depends(require_device)):
        raw = await request.body()
        try:
            body = PostponeBody.model_validate_json(raw) if raw.strip() else PostponeBody()
        except ValidationError:
            raise HTTPException(422, "cuerpo_invalido")
        rec = hub.store.get_request(req_id[:40])
        if not rec:
            raise HTTPException(404, "no_encontrada")
        if rec["status"] not in OPEN_STATUSES:
            raise HTTPException(409, "ya_resuelta")
        minutes = min(body.minutes or hub.cfg.postpone_default_min, hub.cfg.postpone_max_min)
        upd = hub.store.update_request(rec["id"], status="postponed", postponed_until=time.time() + minutes * 60)
        await hub.publish([("request.updated", upd)])
        log.info("solicitud %s pospuesta %s min por %s", rec["id"], minutes, dev["id"])
        return public_request(upd)

    @app.post("/v1/requests/{req_id}/decision")
    async def decide(req_id: str, request: Request, dev: dict = Depends(require_device)):
        """Aprobar UNA vez o denegar un permiso, responder una pregunta (AskUserQuestion) o aprobar o
        rechazar un plan (ExitPlanMode) mientras el hook espera. Ver docs/api.md y D14/D18."""
        req_id = req_id[:40]
        by = "tv" if dev["kind"] == "tv" else "phone"
        raw = await request.body()
        try:
            body = DecisionBody.model_validate_json(raw)
        except ValidationError:
            _audit(dev, by, req_id, None, "?", "cuerpo_invalido")
            raise HTTPException(422, "cuerpo_invalido")
        behavior = body.behavior

        kinds: list[str] = []

        def fail(status: int, code: str, rec: dict | None = None, **extra):
            _audit(dev, by, req_id, rec, behavior, code, kinds)
            return JSONResponse({"error": code, **extra}, status_code=status)

        if not hub.decision_bucket.allow(dev["id"]):
            return fail(429, "demasiadas_peticiones")
        rec = hub.store.get_request(req_id)
        if not rec:
            return fail(404, "no_encontrada")
        rtype = rec["type"]
        if rtype not in DECIDABLE_TYPES or rec["status"] == "resolved" or not rec["awaiting_decision"]:
            return fail(409, "no_esperando", rec)
        answers = None
        if rtype == "question" and behavior == "allow":
            # Responder no ejecuta nada: sin PIN. Solo se comprueba que encaje con las preguntas.
            try:
                answers, kinds = validate_answers(rec.get("detail") or {}, body.answers)
            except AnswerError as exc:
                return fail(422, "respuesta_invalida", rec, detalle=str(exc))
        elif behavior == "allow" and by == "tv":  # permiso o plan: PIN y bloqueo compartidos
            pin_rec = load_pin(hub.cfg.pin_path)
            if pin_rec is None:
                return fail(403, "pin_no_configurado", rec)
            retry = hub.pin_guard.retry_after()
            if retry:
                return fail(423, "pin_bloqueado", rec, retry_after=retry)
            if not body.pin:
                return fail(403, "pin_requerido", rec)
            ok = await asyncio.to_thread(verify_pin, pin_rec, body.pin)
            if not ok:
                remaining = hub.pin_guard.failure()
                return fail(403, "pin_incorrecto", rec, remaining=remaining)
            hub.pin_guard.success()
        place = "tv" if by == "tv" else "celular"
        resolution = RESOLUTIONS[(rtype, behavior)] + place
        upd = hub.store.claim_decision(rec["id"], behavior, by, resolution, answers)
        if upd is None:  # otro dispositivo decidio antes, o el hook caduco mientras tanto
            return fail(409, "no_esperando", rec)
        _audit(dev, by, rec["id"], rec, behavior, "decidida", kinds)
        await hub.publish([("request.updated", upd)])
        return {"status": "decidida", "behavior": behavior}

    @app.post("/v1/requests/{req_id}/feedback")
    async def feedback(req_id: str, request: Request, dev: dict = Depends(require_device)):
        """Opinion de la TV sobre una revision de medios (`show`, D20). Gana la primera."""
        req_id = req_id[:40]
        by = "tv" if dev["kind"] == "tv" else "phone"
        raw = await request.body()

        def fail(status: int, code: str, length: int | None = None, verdict: str = "?", **extra):
            _audit_feedback(dev, req_id, verdict, code, length)
            return JSONResponse({"error": code, **extra}, status_code=status)

        if not hub.decision_bucket.allow(dev["id"]):
            return fail(429, "demasiadas_peticiones")
        rec = hub.store.get_request(req_id)
        if not rec:
            return fail(404, "no_encontrada")
        if rec["type"] != "media_review" or rec["status"] == "resolved":
            return fail(409, "no_esperando")
        try:
            verdict, text = validate_feedback(raw)
        except ValueError as exc:
            return fail(422, "respuesta_invalida", detalle=str(exc))
        resolution = "revisado_en_tv" if by == "tv" else "revisado_en_celular"
        upd = hub.store.claim_feedback(rec["id"], verdict, text, by, resolution)
        if upd is None:  # otro dispositivo respondio antes
            return fail(409, "no_esperando", len(text), verdict)
        _audit_feedback(dev, rec["id"], verdict, "recibido", len(text))
        await hub.publish([("request.updated", upd)])
        return {"status": "recibido"}

    @app.get("/v1/sessions")
    async def sessions(dev: dict = Depends(require_device)):
        return {"sessions": [{"session": short_id(s["session_id"]), "project": s["project"],
                              "last_event": s["last_event"], "last_event_at": s["last_event_at"]}
                             for s in hub.store.list_sessions()]}

    # ------------------------------------------------ medios (solo lectura)
    def _media_or_404(mid: str) -> tuple[dict, Path]:
        m = hub.store.get_media(mid[:40])
        if not m:
            raise HTTPException(404, "medio_no_encontrado")
        try:  # se revalida en cada acceso: la lista blanca o el archivo pueden haber cambiado
            real = validate_media_path(m["path"], hub.cfg.media_roots)
        except MediaError:
            raise HTTPException(410, "medio_no_disponible")
        return m, real

    @app.get("/v1/media")
    async def list_media(dev: dict = Depends(require_device)):
        return {"media": [public_media(m) for m in hub.store.list_media()]}

    @app.get("/v1/media/{mid}/meta")
    async def media_meta(mid: str, dev: dict = Depends(require_device)):
        m, _ = _media_or_404(mid)
        return public_media(m)

    @app.get("/v1/media/{mid}/frame")
    async def media_frame(mid: str, t: float = 0.0, w: int = 640, dev: dict = Depends(require_device)):
        m, real = _media_or_404(mid)
        dur = (m.get("meta") or {}).get("duration")
        if t < 0 or (dur and t > dur):
            raise HTTPException(400, "tiempo_fuera_de_rango")
        try:
            out = await asyncio.to_thread(thumbnail, hub.cfg, m["id"], real, t, w)
        except MediaError as exc:
            raise HTTPException(422, f"fotograma_no_disponible: {exc}")
        return FileResponse(out, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})

    @app.get("/v1/media/{mid}/proxy")
    async def media_proxy(mid: str, dev: dict = Depends(require_device)):
        """Proxy ligero de `show` (MP4 H.264 o JPEG de max 1280x720) con Range. Ver D20."""
        m = hub.store.get_media(mid[:40])
        meta = (m or {}).get("meta") or {}
        if not m or meta.get("source") != "show" or meta.get("kind") not in PROXY_MIME:
            raise HTTPException(404, "medio_no_encontrado")
        out = proxy_path(hub.cfg, m["id"], meta["kind"])
        if not out.is_file():  # la limpieza LRU de la cache lo borro
            raise HTTPException(410, "medio_no_disponible")
        touch(out)
        return FileResponse(out, media_type=PROXY_MIME[meta["kind"]], content_disposition_type="inline",
                            filename=f"{m['id']}{out.suffix}", headers={"Cache-Control": "private, max-age=3600"})

    @app.get("/v1/media/{mid}")
    async def media_file(mid: str, dev: dict = Depends(require_device)):
        m, real = _media_or_404(mid)
        # FileResponse de Starlette atiende Range (206) y no expone la ruta del PC.
        return FileResponse(real, media_type=MIME.get(real.suffix.lower(), "application/octet-stream"),
                            content_disposition_type="inline", headers={"Cache-Control": "private, no-cache"})

    # ------------------------------------------------ tiempo real
    @app.websocket("/v1/ws")
    async def ws_endpoint(ws: WebSocket):
        await ws.accept()
        dev = None
        last_id = _int(ws.query_params.get("last_event_id"))
        auth = ws.headers.get("authorization", "")
        if auth.lower().startswith("bearer "):
            dev = hub.authenticate(auth[7:].strip())
        if dev is None:
            try:
                raw = await asyncio.wait_for(ws.receive_text(), timeout=hub.cfg.ws_auth_timeout_s)
                msg = json.loads(raw) if len(raw) <= hub.cfg.ws_max_message_bytes else {}
            except (asyncio.TimeoutError, json.JSONDecodeError, WebSocketDisconnect, KeyError, RuntimeError):
                msg = {}
            if isinstance(msg, dict) and msg.get("type") == "auth" and isinstance(msg.get("token"), str):
                dev = hub.authenticate(msg["token"])
                if "last_event_id" in msg:
                    last_id = _int(msg.get("last_event_id"))
        if dev is None:
            with contextlib.suppress(Exception):
                await ws.send_text(json.dumps({"type": "error", "code": "no_autorizado"}))
                await ws.close(code=4401)
            return

        hub.ws_conns[ws] = dev["id"]
        log.info("websocket conectado dispositivo=%s", dev["id"])
        bucket = TokenBucket(hub.cfg.ws_msgs_per_sec, int(hub.cfg.ws_msgs_per_sec * 4))
        try:
            lo, hi = hub.store.event_bounds()
            await ws.send_text(json.dumps({"type": "hello", "device_id": dev["id"], "last_event_id": hi,
                                           "oldest_event_id": lo}))
            if last_id is not None:
                await _replay(ws, hub, last_id)
            while True:
                raw = await ws.receive_text()
                if len(raw.encode("utf-8")) > hub.cfg.ws_max_message_bytes:
                    await ws.close(code=1009)
                    break
                if not bucket.allow("c"):
                    await ws.close(code=1008)
                    break
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    msg = None
                if not isinstance(msg, dict):
                    await ws.send_text('{"type":"error","code":"mensaje_invalido"}')
                    continue
                if msg.get("type") == "ping":
                    await ws.send_text('{"type":"pong"}')
                elif msg.get("type") == "resume":
                    await _replay(ws, hub, _int(msg.get("last_event_id")) or 0)
                else:
                    await ws.send_text('{"type":"error","code":"tipo_desconocido"}')
        except KeyError:  # llego un frame binario: no se admite
            with contextlib.suppress(Exception):
                await ws.close(code=1003)
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            hub.ws_conns.pop(ws, None)
            log.info("websocket desconectado dispositivo=%s", dev["id"])

    return app


def _audit(dev: dict, by: str, req_id: str, rec: dict | None, behavior: str, result: str,
           kinds: list[str] | None = None) -> None:
    """Auditoria de cada intento de decision. Nunca el comando, el PIN ni el texto de las respuestas:
    solo ids, el nombre de herramienta y, en preguntas, si cada respuesta fue opcion o texto libre (y su longitud)."""
    tool = ((rec or {}).get("detail") or {}).get("tool") or "-"
    audit.info("decision dispositivo=%s tipo=%s solicitud=%s herramienta=%s accion=%s resultado=%s respuestas=%s",
               dev["id"], by, clean(req_id, 40), clean(tool, 80), behavior, result, ",".join(kinds or []) or "-")


def _audit_feedback(dev: dict, req_id: str, verdict: str, result: str, length: int | None) -> None:
    """Auditoria de la opinion de la TV: nunca el texto, solo su longitud."""
    audit.info("feedback dispositivo=%s solicitud=%s veredicto=%s resultado=%s texto=%s", dev["id"],
               clean(req_id, 40), verdict if verdict in VERDICTS else "?", result,
               "-" if length is None else f"{length} caracteres")


def _int(v) -> int | None:
    try:
        i = int(v)
        return i if 0 <= i < 2**53 else None
    except (TypeError, ValueError):
        return None


async def _replay(ws: WebSocket, hub: Hub, last_id: int) -> None:
    lo, hi = hub.store.event_bounds()
    if hi and last_id < lo - 1:
        # Se perdieron eventos (retencion). El cliente debe recargar GET /v1/requests.
        await ws.send_text(json.dumps({"type": "resync", "last_event_id": hi}))
        return
    for ev in hub.store.events_after(last_id, limit=200):
        await ws.send_text(json.dumps({"type": "event", "id": ev["id"], "kind": ev["kind"],
                                       "request": ev["payload"], "replay": True},
                                      ensure_ascii=False, separators=(",", ":")))


async def _housekeeping(hub: Hub) -> None:
    """Reactiva pospuestas vencidas, cierra websockets de dispositivos revocados y poda la base."""
    ticks = 0
    while True:
        await asyncio.sleep(5)
        ticks += 1
        try:
            due = hub.store.due_postponed(time.time())
            changes = []
            for rec in due:
                upd = hub.store.update_request(rec["id"], status="pending", postponed_until=None)
                if upd:
                    changes.append(("request.updated", upd))
            if changes:
                await hub.publish(changes)
            ids = list(set(hub.ws_conns.values()))
            if ticks % 12 == 0:  # una conexion abierta cuenta como uso: la TV encendida no caduca
                for dev_id in ids:
                    hub.store.touch_device(dev_id)
            revoked = hub.store.revoked_ids(ids)
            for ws, dev_id in list(hub.ws_conns.items()):
                if dev_id in revoked:
                    hub.ws_conns.pop(ws, None)
                    log.info("cerrando websocket de dispositivo revocado o caducado %s", dev_id)
                    with contextlib.suppress(Exception):
                        await ws.close(code=4401)
            if ticks % 60 == 0:
                hub.store.prune(hub.cfg.request_retention, hub.cfg.event_retention)
        except Exception:
            log.exception("fallo en tareas periodicas")


CA_PAGE = """<!doctype html>
<html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Certificado de Couch Code</title><link rel="stylesheet" href="/static/app.css"></head>
<body><main class="info-page">
<h1>Certificado de Couch Code</h1>
<p>El hub cifra la conexion con una autoridad (CA) propia de este PC. Esta CA solo sirve para
direcciones de tu red local (la misma subred /24 que el PC) y <code>localhost</code>; no puede suplantar ningun otro sitio.</p>
<p>Antes de instalarla, comprueba que la huella SHA-256 coincide con la que imprime el hub al arrancar
en el PC (o <code>py -m couchcode_hub info</code>):</p>
<p class="fp"><code>{{FINGERPRINT}}</code></p>
<p><a class="btn" href="/ca.crt">Descargar certificado (couch-code-ca.crt)</a></p>
<h2>Android</h2>
<ol>
<li>Descarga el certificado con el boton de arriba.</li>
<li>Ajustes &gt; Seguridad &gt; Cifrado y credenciales &gt; Instalar un certificado &gt; Certificado de CA.</li>
<li>Acepta el aviso, elige <code>couch-code-ca.crt</code> en Descargas y confirma con tu bloqueo de pantalla.</li>
</ol>
<h2>iPhone</h2>
<ol>
<li>Abre esta pagina en Safari y pulsa el boton: iOS avisa de que se descargo un perfil.</li>
<li>Ajustes &gt; Perfil descargado &gt; Instalar (pide el codigo del iPhone).</li>
<li>Ajustes &gt; General &gt; Informacion &gt; Ajustes de confianza de certificados: activa
"Couch Code Local CA".</li>
</ol>
<p>La TV no necesita este paso: su app trae la CA fijada.</p>
</main></body></html>
"""
