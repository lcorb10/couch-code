"""Operaciones compartidas entre el servidor y la CLI."""

from __future__ import annotations

import logging

from .config import Config
from .media import MediaError, parse_time, probe, validate_media_path
from .store import INTERNAL_FIELDS, Store
from .textutil import clean

log = logging.getLogger("couchcode.services")


def compact_request(rec: dict, max_chars: int) -> dict:
    """Version pequena de un registro para mensajes WebSocket (la TV tiene ~200 MB libres)."""
    msg = rec.get("message") or ""
    if len(msg) > max_chars:
        msg = msg[: max_chars - 1] + "…"
    out = {
        "id": rec["id"],
        "session": (rec.get("session_id") or "")[:8],
        "project": rec["project"],
        "type": rec["type"],
        "priority": rec["priority"],
        "title": rec["title"],
        "message": msg,
        "created_at": int(rec["created_at"]),
        "status": rec["status"],
    }
    for k in ("resolution", "postponed_until", "media_id"):
        if rec.get(k):
            out[k] = int(rec[k]) if k == "postponed_until" else rec[k]
    out["awaiting_decision"] = bool(rec.get("awaiting_decision"))
    if rec.get("detail"):
        out["detail"] = trim_detail(rec["detail"], 500)
    return out


PLAN_PREVIEW_CHARS = 300


def trim_detail(detail: dict, max_summary: int) -> dict:
    """Detalle compacto (lista y WebSocket): resumen recortado y, en un plan, solo ``plan_preview``.

    Las preguntas de AskUserQuestion van completas (son pequenas: max 4 x 8 opciones).
    """
    d = dict(detail)
    s = d.get("summary") or ""
    if len(s) > max_summary:
        d["summary"] = s[: max_summary - 1] + "…"
    if "plan" in d:
        plan = d.pop("plan") or ""
        d["plan_preview"] = plan if len(plan) <= PLAN_PREVIEW_CHARS else plan[: PLAN_PREVIEW_CHARS - 1] + "…"
    return d


def public_request(rec: dict, max_summary: int | None = None) -> dict:
    """Registro para los dispositivos: sin campos internos (correlacion del hook, decision cruda)."""
    out = {k: v for k, v in rec.items() if k not in INTERNAL_FIELDS}
    if max_summary and out.get("detail"):
        out["detail"] = trim_detail(out["detail"], max_summary)
    return out


def register_media(cfg: Config, store: Store, raw_path: str, start: object = None, end: object = None,
                   note: object = "") -> tuple[dict, list[tuple[str, dict]]]:
    """Valida, analiza con ffprobe y registra un medio; crea una solicitud ``media_review``.

    Devuelve ``(media, cambios)``. Lanza ``MediaError`` si la ruta o los tiempos no son validos.
    """
    real = validate_media_path(raw_path, cfg.media_roots)
    start_s = parse_time(start)  # type: ignore[arg-type]
    end_s = parse_time(end)  # type: ignore[arg-type]
    if start_s is not None and end_s is not None and end_s <= start_s:
        raise MediaError("--end debe ser mayor que --start")
    note_txt = clean(note, 500)
    try:
        meta = probe(cfg, real)
    except MediaError as exc:
        log.warning("ffprobe fallo para un medio: %s", exc)
        meta = {"error": str(exc)}
    dur = meta.get("duration") if isinstance(meta, dict) else None
    if dur and start_s is not None and start_s > dur:
        raise MediaError("--start esta despues del final del archivo")
    media = store.add_media(str(real), clean(real.name, 120), start_s, end_s, note_txt, meta)
    rng = ""
    if start_s is not None or end_s is not None:
        rng = f" ({_fmt(start_s) if start_s is not None else 'inicio'} - {_fmt(end_s) if end_s is not None else 'fin'})"
    rec = store.create_request({
        "session_id": "media", "project": "revision", "type": "media_review",
        "priority": (cfg.priority_policy.get("event") or {}).get("MediaReview", "requiere_atencion"),
        "title": clean(f"Revisar: {real.name}", 120), "message": (note_txt or "Revision de medio") + rng,
        "source": "cli", "media_id": media["id"],
    })
    log.info("medio registrado id=%s tipo=%s", media["id"], meta.get("kind") if isinstance(meta, dict) else "?")
    return media, [("request.created", rec)]


def _fmt(s: float) -> str:
    s = int(s)
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


def public_media(m: dict) -> dict:
    """Vista de un medio sin la ruta completa del PC."""
    return {k: m.get(k) for k in ("id", "name", "start_s", "end_s", "note", "meta", "created_at")}
