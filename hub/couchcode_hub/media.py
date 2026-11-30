"""Revision de medios en solo lectura.

- Solo se registran archivos dentro de las carpetas de ``media_roots`` (lista blanca).
- Se rechazan rutas UNC/de red (evita fugas de credenciales NTLM en Windows),
  enlaces que salgan de la lista blanca (se resuelve la ruta real) y extensiones no admitidas.
- ffprobe/ffmpeg se invocan sin shell, con lista de protocolos limitada a ``file``,
  y ffmpeg solo escribe en la carpeta de cache. Los originales nunca se modifican.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import threading
from pathlib import Path

from .config import Config

log = logging.getLogger("couchcode.media")

VIDEO_EXT = {".mp4", ".m4v", ".mkv", ".webm", ".mov", ".ts", ".avi"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".avif", ".gif", ".bmp"}
AUDIO_EXT = {".mp3", ".m4a", ".aac", ".wav", ".flac", ".ogg", ".opus"}
ALLOWED_EXT = VIDEO_EXT | IMAGE_EXT | AUDIO_EXT

MIME = {
    ".mp4": "video/mp4", ".m4v": "video/mp4", ".mkv": "video/x-matroska", ".webm": "video/webm",
    ".mov": "video/quicktime", ".ts": "video/mp2t", ".avi": "video/x-msvideo",
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp",
    ".avif": "image/avif", ".gif": "image/gif", ".bmp": "image/bmp",
    ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".aac": "audio/aac", ".wav": "audio/wav",
    ".flac": "audio/flac", ".ogg": "audio/ogg", ".opus": "audio/ogg",
}

_FFMPEG_SLOTS = threading.Semaphore(2)


class MediaError(ValueError):
    """Ruta o parametro de medio rechazado."""


def media_kind(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in VIDEO_EXT:
        return "video"
    if ext in IMAGE_EXT:
        return "image"
    return "audio"


def _is_unc(s: str) -> bool:
    s = s.replace("/", "\\")
    return s.startswith("\\\\")


def validate_media_path(raw: str, roots: list[str]) -> Path:
    """Devuelve la ruta real del archivo si esta dentro de la lista blanca; si no, ``MediaError``."""
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 1024 or "\x00" in raw:
        raise MediaError("ruta vacia o invalida")
    if _is_unc(raw):
        raise MediaError("no se admiten rutas de red (UNC)")
    if not roots:
        raise MediaError("no hay carpetas permitidas (media_roots vacio en config.json)")
    try:
        real = Path(raw).expanduser().resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise MediaError("el archivo no existe o no es accesible") from exc
    if _is_unc(str(real)):
        raise MediaError("la ruta real apunta a la red (UNC)")
    if not real.is_file():
        raise MediaError("no es un archivo")
    if real.suffix.lower() not in ALLOWED_EXT:
        raise MediaError(f"extension no admitida: {real.suffix or '(ninguna)'}")
    for root in roots:
        if not isinstance(root, str) or _is_unc(root):
            continue
        try:
            r = Path(root).expanduser().resolve(strict=False)
        except (OSError, RuntimeError):
            continue
        if real == r or real.is_relative_to(r):
            return real
    raise MediaError("el archivo esta fuera de las carpetas permitidas")


_TIME_RE = re.compile(r"^(?:(\d+):)?(?:(\d+):)?(\d+(?:\.\d+)?)$")


def parse_time(value: str | float | int | None) -> float | None:
    """Acepta segundos (``38.5``) o ``MM:SS`` / ``HH:MM:SS``."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        secs = float(value)
    else:
        m = _TIME_RE.match(value.strip())
        if not m:
            raise MediaError(f"tiempo invalido: {value!r}")
        parts = [p for p in m.groups() if p is not None]
        secs = 0.0
        for p in parts:
            secs = secs * 60 + float(p)
    if secs < 0 or secs > 48 * 3600:
        raise MediaError(f"tiempo fuera de rango: {value!r}")
    return secs


def _run(cmd: list[str], timeout: float) -> subprocess.CompletedProcess:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # nunca abrir ventanas de consola
    with _FFMPEG_SLOTS:
        return subprocess.run(cmd, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL,
                              creationflags=flags, check=False)


def probe(cfg: Config, path: Path) -> dict:
    """Metadatos via ffprobe: duracion, contenedor y codecs."""
    cmd = [cfg.ffprobe, "-v", "error", "-protocol_whitelist", "file", "-print_format", "json",
           "-show_format", "-show_streams", f"file:{path}"]
    try:
        proc = _run(cmd, timeout=20)
    except FileNotFoundError as exc:
        raise MediaError("ffprobe no esta en el PATH") from exc
    except subprocess.TimeoutExpired as exc:
        raise MediaError("ffprobe excedio el tiempo limite") from exc
    if proc.returncode != 0:
        raise MediaError("ffprobe no pudo leer el archivo")
    try:
        data = json.loads(proc.stdout.decode("utf-8", "replace"))
    except json.JSONDecodeError as exc:
        raise MediaError("salida de ffprobe invalida") from exc
    fmt = data.get("format") or {}
    streams = []
    for s in data.get("streams") or []:
        st = {"type": s.get("codec_type"), "codec": s.get("codec_name"), "profile": s.get("profile")}
        if s.get("codec_type") == "video":
            st.update(width=s.get("width"), height=s.get("height"), fps=s.get("avg_frame_rate"),
                      pix_fmt=s.get("pix_fmt"))
        elif s.get("codec_type") == "audio":
            st.update(sample_rate=s.get("sample_rate"), channels=s.get("channels"))
        streams.append(st)
    duration = fmt.get("duration")
    try:
        duration = float(duration) if duration is not None else None
    except ValueError:
        duration = None
    return {
        "kind": media_kind(path),
        "mime": MIME.get(path.suffix.lower(), "application/octet-stream"),
        "size": path.stat().st_size,
        "duration": duration,
        "format": fmt.get("format_name"),
        "streams": streams,
    }


def thumbnail(cfg: Config, media_id: str, path: Path, t: float, width: int) -> Path:
    """Genera (o reutiliza) un fotograma JPEG en la cache. Nunca escribe junto al original."""
    if not (160 <= width <= 1280):
        raise MediaError("ancho fuera de rango (160-1280)")
    if not re.fullmatch(r"med_[0-9a-f]{12}", media_id):
        raise MediaError("id de medio invalido")
    out_dir = cfg.cache_dir / "thumbs"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{media_id}_{int(round(t * 10))}_{width}.jpg"
    if out.exists() and out.stat().st_size > 0:
        return out
    tmp = out.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp.jpg")
    cmd = [cfg.ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-protocol_whitelist", "file"]
    if media_kind(path) == "video":
        cmd += ["-ss", f"{t:.3f}"]
    cmd += ["-i", f"file:{path}", "-frames:v", "1", "-vf", f"scale={width}:-2", "-q:v", "4", "-y", str(tmp)]
    try:
        proc = _run(cmd, timeout=30)
    except FileNotFoundError as exc:
        raise MediaError("ffmpeg no esta en el PATH") from exc
    except subprocess.TimeoutExpired as exc:
        tmp.unlink(missing_ok=True)
        raise MediaError("ffmpeg excedio el tiempo limite") from exc
    if proc.returncode != 0 or not tmp.exists() or tmp.stat().st_size == 0:
        tmp.unlink(missing_ok=True)
        raise MediaError("ffmpeg no pudo extraer el fotograma")
    os.replace(tmp, out)
    return out
