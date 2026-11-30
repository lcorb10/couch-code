"""Convierte eventos de hooks de Claude Code en registros de solicitud para mostrar.

Interfaz: ``process_hook(payload, store, cfg) -> list[tuple[kind, request]]``. Devuelve los
cambios a difundir por WebSocket (``request.created`` / ``request.updated``). Nunca produce
una decision de permisos: las decisiones remotas (aprobar una vez / denegar) las toma un
dispositivo emparejado por ``POST /v1/requests/{id}/decision`` y el script de hook las recoge
por long poll (ver ``docs/api.md``).

Eventos soportados:
- ``Notification``: crea registro con prioridad segun ``notification_type``.
- ``PermissionRequest``: crea registro bloqueante con ``detail``. Si el hook espera respuesta
  (``_claudetv_wait`` + ``_claudetv_corr``), queda ``awaiting_decision`` hasta que alguien decida,
  el hook caduque o haya actividad en el PC.
  Dos herramientas interactivas tienen registro propio (D18): ``AskUserQuestion`` crea un
  registro ``question`` con las preguntas y opciones, y ``ExitPlanMode`` un registro ``plan`` con
  el plan en Markdown. La TV solo aporta las respuestas o la aprobacion; nunca las preguntas.
- ``Stop``: resuelve lo pendiente de la sesion y crea un aviso informativo.
- ``UserPromptSubmit`` / ``PostToolUse``: actividad en el PC; resuelve lo pendiente anterior.
- ``SessionStart`` / ``SessionEnd``: registran la sesion; ``SessionEnd`` cierra lo pendiente.
Cualquier otro evento se acepta y se ignora.
"""

from __future__ import annotations

import json
import logging
import re
import time
import unicodedata

from .config import Config
from .store import Store
from .textutil import clean, project_from_cwd, short_id

log = logging.getLogger("couchcode.intake")

SUPPORTED = {"Notification", "PermissionRequest", "Stop", "SessionStart", "SessionEnd",
             "UserPromptSubmit", "PostToolUse"}
RESOLVERS = {"PostToolUse": "atendida_en_pc", "UserPromptSubmit": "atendida_en_pc",
             "Stop": "atendida_en_pc", "SessionEnd": "sesion_terminada"}

NOTIFICATION_TYPES = {
    "permission_prompt": ("permission", "Claude necesita permiso"),
    "elicitation_dialog": ("elicitation", "Claude te hace una pregunta"),
    "elicitation_url_dialog": ("elicitation", "Un servidor MCP pide datos"),
    "idle_prompt": ("idle", "Claude espera tu respuesta"),
    "agent_needs_input": ("needs_input", "Claude necesita tu intervencion"),
    "agent_completed": ("completed", "Claude termino"),
}
DEDUP_WINDOW_S = 15.0
CORR_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
SUMMARY_KEYS = ("command", "file_path", "notebook_path", "url", "pattern", "path", "query")
# Herramientas interactivas (D18): la TV responde la pregunta o aprueba el plan.
INTERACTIVE = {"AskUserQuestion": "question", "ExitPlanMode": "plan"}
MAX_QUESTIONS = 4
MAX_OPTIONS = 8
QUESTION_MAX = 300
HEADER_MAX = 80
LABEL_MAX = 80
OPTION_DESC_MAX = 200
PLAN_MAX = 8000
FREE_TEXT_MAX = 500


class HookError(ValueError):
    """Payload de hook invalido."""


def _priority(cfg: Config, *, notification_type: str | None = None, event: str | None = None) -> str:
    pol = cfg.priority_policy
    default = pol.get("default", "informativa")
    if notification_type is not None:
        return (pol.get("notification") or {}).get(notification_type, default)
    return (pol.get("event") or {}).get(event or "", default)


def _event_ts(payload: dict) -> float:
    """Marca de tiempo del momento del evento (la pone el script de hook); acotada a valores sensatos."""
    now = time.time()
    ts = payload.get("_claudetv_ts")
    if isinstance(ts, (int, float)) and now - 600 <= ts <= now + 5:
        return float(ts)
    return now


def _tool_preview(tool_name: str, tool_input: object, max_chars: int) -> str:
    if not isinstance(tool_input, dict):
        return ""
    for key in ("command", "file_path", "notebook_path", "url", "pattern", "path", "description"):
        if isinstance(tool_input.get(key), str):
            return clean(f"{key}: {tool_input[key]}", max_chars)
    try:
        return clean(json.dumps(tool_input, ensure_ascii=False)[: max_chars * 2], max_chars)
    except (TypeError, ValueError):
        return ""


def tool_detail(tool: str, tool_input: object) -> dict:
    """Detalle exacto de lo que se aprueba: comando, ruta o URL completos (saneados, max 1000)."""
    summary = ""
    description = ""
    if isinstance(tool_input, dict):
        for key in SUMMARY_KEYS:
            if isinstance(tool_input.get(key), str):
                summary = clean(tool_input[key], 1000)
                break
        else:
            try:
                summary = clean(json.dumps(tool_input, ensure_ascii=False)[:4000], 1000)
            except (TypeError, ValueError):
                summary = ""
        if isinstance(tool_input.get("description"), str):
            description = clean(tool_input["description"], 300)
    return {"tool": tool, "summary": summary, "description": description}


def question_detail(tool_input: object) -> tuple[dict, bool]:
    """Preguntas de AskUserQuestion saneadas y si se pueden responder desde la TV.

    Las respuestas llegan a Claude Code con el texto de cada pregunta como clave, asi que solo
    se puede responder en remoto si el texto saneado coincide exactamente con el original, no hay
    textos repetidos y hay entre 1 y ``MAX_QUESTIONS`` preguntas. Si no, el registro se muestra
    pero se responde en la terminal.
    """
    raw = tool_input.get("questions") if isinstance(tool_input, dict) else None
    raw = raw if isinstance(raw, list) else []
    answerable = 0 < len(raw) <= MAX_QUESTIONS
    questions = []
    for q in raw[:MAX_QUESTIONS]:
        if not isinstance(q, dict) or not isinstance(q.get("question"), str):
            answerable = False
            continue
        text = clean(q["question"], QUESTION_MAX)
        if not text or text != q["question"]:
            answerable = False
        opts = q.get("options") if isinstance(q.get("options"), list) else []
        options = []
        for o in opts[:MAX_OPTIONS]:
            if isinstance(o, dict) and isinstance(o.get("label"), str) and clean(o["label"], LABEL_MAX):
                options.append({"label": clean(o["label"], LABEL_MAX),
                                "description": clean(o.get("description"), OPTION_DESC_MAX)})
        questions.append({"question": text, "header": clean(q.get("header"), HEADER_MAX),
                          "multiSelect": q.get("multiSelect") is True, "options": options})
    texts = [q["question"] for q in questions]
    if len(set(texts)) != len(texts):
        answerable = False
    return {"tool": "AskUserQuestion", "questions": questions}, answerable


class AnswerError(ValueError):
    """Respuestas de la TV que no encajan con las preguntas guardadas."""


def _has_control(text: str) -> bool:
    return any(unicodedata.category(ch).startswith("C") for ch in text)


def validate_answers(detail: dict, answers: object) -> tuple[dict, list[str]]:
    """Comprueba las respuestas a un registro ``question``.

    Devuelve ``(respuestas, clases)``: las respuestas tal como iran a Claude Code (clave = texto de
    la pregunta) y, para la auditoria, ``"opcion"`` o ``"libre:<longitud>"`` por pregunta (nunca
    el texto libre). Lanza ``AnswerError`` con un motivo en espanol si algo no cuadra.
    """
    questions = detail.get("questions") or []
    if not isinstance(answers, dict) or not answers:
        raise AnswerError("faltan las respuestas")
    texts = [q["question"] for q in questions]
    if set(answers) != set(texts) or len(answers) != len(texts):
        raise AnswerError("las claves deben ser exactamente los textos de las preguntas")
    out: dict[str, str] = {}
    kinds: list[str] = []
    for q in questions:
        value = answers[q["question"]]
        if not isinstance(value, str):
            raise AnswerError("cada respuesta debe ser texto")
        labels = {o["label"] for o in q.get("options") or []}
        parts = value.split(", ") if q.get("multiSelect") else [value]
        if value in labels or (parts and all(p in labels for p in parts) and len(set(parts)) == len(parts)):
            out[q["question"]] = value
            kinds.append("opcion")
            continue
        # Texto libre ("Otro"): sin caracteres de control y de 1 a FREE_TEXT_MAX tras limpiar.
        if _has_control(value) or len(value) > FREE_TEXT_MAX * 2:
            raise AnswerError("texto libre con caracteres no permitidos o demasiado largo")
        free = clean(value, FREE_TEXT_MAX * 2)
        if not 1 <= len(free) <= FREE_TEXT_MAX:
            raise AnswerError(f"el texto libre debe tener entre 1 y {FREE_TEXT_MAX} caracteres")
        out[q["question"]] = free
        kinds.append(f"libre:{len(free)}")
    return out, kinds


def plan_detail(tool_input: object) -> dict:
    """Plan de ExitPlanMode en Markdown saneado. Nunca ``planFilePath`` ni otras rutas del PC."""
    plan = tool_input.get("plan") if isinstance(tool_input, dict) else None
    return {"tool": "ExitPlanMode", "plan": clean(plan, PLAN_MAX) if isinstance(plan, str) else ""}


def _same_tool(rec: dict, payload: dict) -> bool:
    """Un PostToolUse solo resuelve un permiso en espera si es de esa misma herramienta."""
    tuid = payload.get("tool_use_id")
    if rec.get("tool_use_id") and isinstance(tuid, str) and tuid:
        return clean(tuid, 100) == rec["tool_use_id"]
    tool = clean(payload.get("tool_name"), 80) or "herramienta"
    d = rec.get("detail") or {}
    if tool in INTERACTIVE:  # sin resumen: basta el nombre de la herramienta
        return d.get("tool") == tool
    return d.get("tool") == tool and d.get("summary") == tool_detail(tool, payload.get("tool_input"))["summary"]


def process_hook(payload: object, store: Store, cfg: Config) -> list[tuple[str, dict]]:
    if not isinstance(payload, dict):
        raise HookError("el cuerpo debe ser un objeto JSON")
    event = payload.get("hook_event_name")
    if not isinstance(event, str) or not event or len(event) > 64:
        raise HookError("falta hook_event_name")
    if event not in SUPPORTED:
        log.info("hook ignorado event=%s", clean(event, 64))
        return []

    session_id = clean(payload.get("session_id"), 100) or "sin-sesion"
    project = project_from_cwd(payload.get("cwd"))
    ts = _event_ts(payload)
    mx = cfg.message_max_chars
    changes: list[tuple[str, dict]] = []

    store.touch_session(session_id, project, event, started=(event == "SessionStart"),
                        ended=(event == "SessionEnd"))

    # 1) Actividad en el PC: lo pendiente anterior de esta sesion ya se atendio alli.
    if event in RESOLVERS:
        for rec in store.open_requests_for_session(session_id, before_ts=ts):
            # Otra herramienta en paralelo (subagentes) no debe cerrar un permiso que espera respuesta remota.
            if rec.get("awaiting_decision") and event == "PostToolUse" and not _same_tool(rec, payload):
                continue
            upd = store.update_request(rec["id"], status="resolved", resolution=RESOLVERS[event],
                                       awaiting_decision=False)
            if upd:
                changes.append(("request.updated", upd))

    # 2) Eventos que generan un registro visible.
    base = {"session_id": session_id, "project": project, "event_ts": ts, "source": "claude_code"}
    rec: dict | None = None
    if event == "Notification":
        ntype = payload.get("notification_type")
        ntype = ntype if isinstance(ntype, str) else ""
        rtype, title = NOTIFICATION_TYPES.get(ntype, ("notification", "Aviso de Claude"))
        if isinstance(payload.get("title"), str) and payload["title"].strip() and rtype == "notification":
            title = clean(payload["title"], 120)
        message = clean(payload.get("message"), mx)
        if rtype == "permission":
            # Aunque la TV ya la marcara como vista, y mientras un hook espere decision,
            # el aviso generico nunca crea un segundo registro (bug real 2026-11-30).
            dup = (store.awaiting_in_session(session_id)
                   or store.recent_open_of_type(session_id, ("permission", "question", "plan"),
                                                ts - DEDUP_WINDOW_S))
            if dup:  # ya lo creo PermissionRequest, que trae mas contexto
                log.info("notificacion permission_prompt fusionada con %s", dup["id"])
                return changes
            message = (message + "\n" if message else "") + "Responde en la terminal del PC."
        rec = {**base, "type": rtype, "title": title, "message": message,
               "priority": _priority(cfg, notification_type=ntype)}
    elif event == "PermissionRequest":
        tool = clean(payload.get("tool_name"), 80) or "herramienta"
        tool_input = payload.get("tool_input")
        corr = payload.get("_claudetv_corr")
        waiting = payload.get("_claudetv_wait") is True and isinstance(corr, str) and bool(CORR_RE.match(corr))
        rtype = INTERACTIVE.get(tool, "permission")
        events = cfg.priority_policy.get("event") or {}
        if rtype == "question":
            detail, answerable = question_detail(tool_input)
            waiting = waiting and answerable
            title = "Claude te pregunta"
            first = detail["questions"][0]["question"] if detail["questions"] else ""
            message = (first + "\n" if first else "") + (
                "Puedes responder desde la TV o en la terminal del PC." if waiting
                else "Responde en la terminal del PC.")
            priority = events.get("AskUserQuestion", "bloqueante")
        elif rtype == "plan":
            detail = plan_detail(tool_input)
            title = "Claude quiere ejecutar un plan"
            message = "Claude termino de planificar y pide aprobar el plan.\n" + (
                "Puedes aprobarlo (con PIN) o rechazarlo desde la TV, o responder en la terminal del PC."
                if waiting else "Responde en la terminal del PC.")
            priority = events.get("ExitPlanMode", "bloqueante")
        else:
            detail = tool_detail(tool, tool_input)
            preview = _tool_preview(tool, tool_input, min(mx, 600))
            title = f"Claude pide permiso: {tool}"[:120]
            tail = ("\nPuedes aprobar una vez o denegar desde el celular o la TV (con PIN), o responder en la "
                    "terminal del PC." if waiting else "\nResponde en la terminal del PC.")
            message = f"Herramienta: {tool}" + (f"\n{preview}" if preview else "") + tail
            priority = _priority(cfg, event="PermissionRequest")
        if not waiting:
            corr = None
        tuid = clean(payload.get("tool_use_id"), 100) or None
        extra = {"detail": detail, "awaiting_decision": waiting, "corr": corr, "tool_use_id": tuid}
        dup = store.recent_open_of_type(session_id, ("permission",), ts - DEDUP_WINDOW_S)
        if dup and not dup.get("corr") and not (dup.get("detail") or {}).get("tool"):
            # Solo se fusiona con un aviso creado por Notification(permission_prompt); dos
            # PermissionRequest seguidos (herramientas en paralelo) son registros distintos.
            upd = store.update_request(dup["id"], type=rtype, priority=priority, title=title, message=message,
                                       **extra)
            if upd:
                changes.append(("request.updated", upd))
                log.info("%s fusionado id=%s espera=%s", rtype, upd["id"], waiting)
            return changes
        rec = {**base, "type": rtype, "title": title, "message": message, "priority": priority, **extra}
    elif event == "Stop":
        rec = {**base, "type": "stop", "title": "Claude termino su turno",
               "message": clean(payload.get("last_assistant_message"), mx),
               "priority": _priority(cfg, event="Stop")}

    if rec is not None:
        created = store.create_request(rec)
        changes.append(("request.created", created))
        log.info("solicitud creada id=%s tipo=%s prioridad=%s sesion=%s proyecto=%s",
                 created["id"], created["type"], created["priority"], short_id(session_id), project)
    return changes
