"""Proxies ligeros para revisar medios en la TV (``py -m couchcode_hub show``, D20).

La TV tiene ~930 MB de RAM y una UI de 1280x720, asi que el PC hace el trabajo pesado: cada video
se convierte en un MP4 H.264 de como mucho 1280x720, 30 fps y ~3 Mbps, y cada imagen en un JPEG que
cabe en 1280x720. Los proxies viven en ``<datos>/cache/proxies/<media_id>.mp4|.jpg`` con limpieza
LRU (``cache_max_mb``). Los originales solo se leen: ffmpeg/ffprobe sin shell, sin ventana, con
``-protocol_whitelist file`` y escribiendo unicamente en la cache.

Las rutas que se pasan a mano en la CLI local son de confianza del usuario del PC (cualquier ruta
local absoluta), pero nunca de red (UNC, unidades de red mapeadas) ni de dispositivo, nunca carpetas
y nunca archivos de mas de 20 GB.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from .config import Config
from .media import MediaError

SHOW_VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
SHOW_IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"}
MAX_SOURCE_BYTES = 20 * 1024**3
MAX_ITEMS = 20

PROXY_W, PROXY_H = 1280, 720
PROXY_MAX_FPS = 30
PRE_ROLL_S = 3.0
POST_ROLL_S = 1.0
DEFAULT_CLIP_S = 60.0
MAX_PROXY_S = 600.0  # sin --start: el video entero si dura <= 10 min; si no, los primeros 10 min

PROXY_MIME = {"video": "video/mp4", "image": "image/jpeg"}
PROXY_EXT = {"video": ".mp4", "image": ".jpg"}

_RESERVED = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} | {f"COM{i}" for i in range(1, 10)} | \
            {f"LPT{i}" for i in range(1, 10)}
_ID_RE = re.compile(r"med_[0-9a-f]{12}")
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_nvenc_cache: dict[str, bool] = {}


# ---------------------------------------------------------------- rutas
def show_kind(path: Path) -> str | None:
    ext = path.suffix.lower()
    if ext in SHOW_VIDEO_EXT:
        return "video"
    if ext in SHOW_IMAGE_EXT:
        return "image"
    return None


def _is_network_drive(path: Path) -> bool:
    """True si la unidad (``Z:``) es de red mapeada (GetDriveTypeW == DRIVE_REMOTE)."""
    if os.name != "nt" or not path.drive or len(path.drive) != 2:
        return False
    try:
        import ctypes

        return ctypes.windll.kernel32.GetDriveTypeW(path.drive + "\\") == 4  # DRIVE_REMOTE
    except (OSError, AttributeError):
        return False


def validate_show_path(raw: str) -> Path:
    """Ruta real de un archivo local para ``show``; si no se admite, ``MediaError`` en espanol."""
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 1024 or "\x00" in raw:
        raise MediaError("ruta vacia o invalida")
    s = raw.strip().replace("/", "\\")
    if s.startswith(("\\\\?\\", "\\\\.\\", "\\??\\")):
        raise MediaError("no se admiten rutas de dispositivo (\\\\?\\ o \\\\.\\)")
    if s.startswith("\\\\"):
        raise MediaError("no se admiten rutas de red (UNC)")
    stem = Path(s).name.split(".")[0].upper().rstrip(" ")
    if stem in _RESERVED:
        raise MediaError(f"nombre de dispositivo reservado: {Path(s).name}")
    p = Path(raw.strip()).expanduser()
    if _is_network_drive(p):
        raise MediaError(f"la unidad {p.drive} es de red; copia el archivo a un disco local")
    try:
        real = p.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise MediaError("el archivo no existe o no es accesible") from exc
    rs = str(real)
    if rs.startswith("\\\\") or _is_network_drive(real):
        raise MediaError("la ruta real apunta a la red (UNC o unidad de red)")
    if real.is_dir():
        raise MediaError("es una carpeta; indica archivos concretos")
    if not real.is_file():
        raise MediaError("no es un archivo normal")
    if show_kind(real) is None:
        raise MediaError(f"extension no admitida: {real.suffix or '(ninguna)'} "
                         f"(videos {', '.join(sorted(SHOW_VIDEO_EXT))}; imagenes {', '.join(sorted(SHOW_IMAGE_EXT))})")
    size = real.stat().st_size
    if size > MAX_SOURCE_BYTES:
        raise MediaError(f"archivo demasiado grande ({size / 1024**3:.1f} GB; maximo 20 GB)")
    if size == 0:
        raise MediaError("el archivo esta vacio")
    return real


# ---------------------------------------------------------------- recorte
@dataclass
class ClipPlan:
    offset_s: float  # tiempo del original que corresponde al 0 del proxy
    duration_s: float  # duracion del proxy
    marker_s: float | None  # posicion del --start dentro del proxy
    truncated: bool  # se cortaron los primeros 10 min de un video largo


def plan_clip(duration: float | None, start: float | None, end: float | None) -> ClipPlan:
    """Calcula el tramo del proxy. Pre-roll de 3 s antes de ``start`` (sin bajar de 0) y final en
    ``end + 1`` o ``start + 60``; sin ``start``, el video entero hasta 10 minutos."""
    if start is not None and end is not None and end <= start:
        raise MediaError("--end debe ser mayor que --start")
    if duration is not None and duration > 0:
        if start is not None and start >= duration:
            raise MediaError(f"--start ({start:g} s) esta despues del final del video ({duration:.1f} s)")
    if start is None:
        offset = 0.0
        stop = end + POST_ROLL_S if end is not None else MAX_PROXY_S
        marker = None
    else:
        offset = max(0.0, start - PRE_ROLL_S)
        stop = end + POST_ROLL_S if end is not None else start + DEFAULT_CLIP_S
        marker = round(start - offset, 3)
    truncated = False
    if stop - offset > MAX_PROXY_S:
        stop = offset + MAX_PROXY_S
        truncated = True
    if duration is not None and duration > 0:
        if stop >= duration:
            stop = duration
            truncated = False
        elif start is None and end is None:
            truncated = True
    return ClipPlan(round(offset, 3), round(max(0.1, stop - offset), 3), marker, truncated)


# ---------------------------------------------------------------- ffmpeg
def proxy_dir(cfg: Config) -> Path:
    p = cfg.cache_dir / "proxies"
    p.mkdir(parents=True, exist_ok=True)
    return p


def proxy_path(cfg: Config, media_id: str, kind: str) -> Path:
    if not _ID_RE.fullmatch(media_id or "") or kind not in PROXY_EXT:
        raise MediaError("id de medio invalido")
    return proxy_dir(cfg) / f"{media_id}{PROXY_EXT[kind]}"


def nvenc_available(cfg: Config) -> bool:
    if cfg.ffmpeg in _nvenc_cache:
        return _nvenc_cache[cfg.ffmpeg]
    ok = False
    try:
        proc = subprocess.run([cfg.ffmpeg, "-hide_banner", "-encoders"], capture_output=True, timeout=20,
                              stdin=subprocess.DEVNULL, creationflags=_NO_WINDOW, check=False)
        ok = b"h264_nvenc" in proc.stdout
    except (OSError, subprocess.SubprocessError):
        ok = False
    _nvenc_cache[cfg.ffmpeg] = ok
    return ok


def ffprobe_info(cfg: Config, path: Path) -> dict:
    """Duracion, resolucion, fps y si hay audio (video o imagen)."""
    cmd = [cfg.ffprobe, "-v", "error", "-protocol_whitelist", "file", "-print_format", "json",
           "-show_format", "-show_streams", f"file:{path}"]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=30, stdin=subprocess.DEVNULL,
                              creationflags=_NO_WINDOW, check=False)
    except FileNotFoundError as exc:
        raise MediaError("ffprobe no esta en el PATH") from exc
    except subprocess.TimeoutExpired as exc:
        raise MediaError("ffprobe excedio el tiempo limite") from exc
    if proc.returncode != 0:
        raise MediaError("ffprobe no pudo leer el archivo (esta danado o no es un medio)")
    try:
        data = json.loads(proc.stdout.decode("utf-8", "replace"))
    except json.JSONDecodeError as exc:
        raise MediaError("salida de ffprobe invalida") from exc
    video = next((s for s in data.get("streams") or [] if s.get("codec_type") == "video"
                  and not (s.get("disposition") or {}).get("attached_pic")), None)
    audio = any(s.get("codec_type") == "audio" for s in data.get("streams") or [])
    dur = None
    for raw in ((data.get("format") or {}).get("duration"), (video or {}).get("duration")):
        try:
            dur = float(raw)
            break
        except (TypeError, ValueError):
            continue
    fps = None
    rate = (video or {}).get("avg_frame_rate") or (video or {}).get("r_frame_rate") or ""
    if "/" in rate:
        n, d = rate.split("/", 1)
        try:
            fps = float(n) / float(d) if float(d) else None
        except ValueError:
            fps = None
    return {"duration": dur, "width": (video or {}).get("width"), "height": (video or {}).get("height"),
            "fps": fps, "has_video": video is not None, "has_audio": audio}


_SCALE = (f"scale=w='min({PROXY_W},iw)':h='min({PROXY_H},ih)':force_original_aspect_ratio=decrease"
          ":force_divisible_by=2,setsar=1")


def _video_cmd(cfg: Config, src: Path, out: Path, plan: ClipPlan, info: dict, encoder: str) -> list[str]:
    vf = _SCALE
    if info.get("fps") and info["fps"] > PROXY_MAX_FPS + 0.01:
        vf += f",fps={PROXY_MAX_FPS}"
    vf += ",format=yuv420p"
    cmd = [cfg.ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-protocol_whitelist", "file",
           "-progress", "pipe:1", "-nostats"]
    if plan.offset_s > 0:
        cmd += ["-ss", f"{plan.offset_s:.3f}"]
    cmd += ["-i", f"file:{src}", "-t", f"{plan.duration_s:.3f}", "-map", "0:v:0", "-map", "0:a:0?",
            "-vf", vf, "-sn", "-dn", "-map_metadata", "-1", "-map_chapters", "-1"]
    if encoder == "h264_nvenc":
        cmd += ["-c:v", "h264_nvenc", "-preset", "p4", "-rc", "vbr", "-cq", "24", "-b:v", "2500k",
                "-maxrate", "3000k", "-bufsize", "6000k", "-profile:v", "high", "-g", "60"]
    else:
        cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-maxrate", "3000k",
                "-bufsize", "6000k", "-profile:v", "high", "-level:v", "4.1", "-g", "60"]
    cmd += ["-c:a", "aac", "-b:a", "128k", "-ac", "2", "-ar", "48000",
            "-movflags", "+faststart", "-f", "mp4", "-y", str(out)]
    return cmd


def _run_ffmpeg(cmd: list[str], total_s: float, timeout: float, progress=None) -> tuple[int, str]:
    """Ejecuta ffmpeg leyendo ``-progress`` para informar del avance. Devuelve (codigo, stderr)."""
    with tempfile.TemporaryFile() as errf:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=errf, stdin=subprocess.DEVNULL,
                                creationflags=_NO_WINDOW)
        killed = threading.Event()

        def _kill():
            killed.set()
            proc.kill()

        timer = threading.Timer(timeout, _kill)
        timer.start()
        last_pct = -1
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                if not line.startswith(b"out_time_us=") or progress is None or total_s <= 0:
                    continue
                try:
                    secs = int(line.split(b"=", 1)[1]) / 1e6
                except ValueError:
                    continue
                pct = max(0, min(99, int(secs / total_s * 100)))
                if pct >= last_pct + 10:
                    last_pct = pct - pct % 10
                    progress(last_pct)
            code = proc.wait()
        finally:
            timer.cancel()
            if proc.poll() is None:
                proc.kill()
        errf.seek(0)
        err = errf.read().decode("utf-8", "replace")[-800:]
    if killed.is_set():
        err = "tiempo limite excedido. " + err
    return code, err


@dataclass
class ProxyResult:
    path: Path
    kind: str
    duration_s: float | None
    width: int | None
    height: int | None
    marker_s: float | None
    clip_offset_s: float
    truncated: bool
    encoder: str | None
    source_duration_s: float | None


def make_proxy(cfg: Config, media_id: str, src: Path, start: float | None = None, end: float | None = None,
               progress=None) -> ProxyResult:
    """Genera el proxy de ``src`` en la cache (``<media_id>.mp4`` o ``.jpg``). Nunca toca el original."""
    kind = show_kind(src)
    if kind is None:
        raise MediaError("tipo de archivo no admitido")
    info = ffprobe_info(cfg, src)
    if not info["has_video"]:
        raise MediaError("el archivo no tiene imagen (solo audio o datos)")
    out = proxy_path(cfg, media_id, kind)
    tmp = out.with_name(f"{out.stem}.{os.getpid()}.tmp{out.suffix}")
    try:
        if kind == "image":
            res = _make_image(cfg, src, tmp, info)
        else:
            res = _make_video(cfg, src, tmp, info, start, end, progress)
        os.replace(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)
    res.path = out
    return res


# Demuxer explicito: image2 con -pattern_type none (un "%d" del nombre no se lee como secuencia); el GIF
# va por su propio demuxer y se toma el primer fotograma.
_IMAGE_DEMUX = {".gif": ["-f", "gif"]}


def _make_image(cfg: Config, src: Path, tmp: Path, info: dict) -> ProxyResult:
    # -f image2 -pattern_type none: un nombre con "%d" no se interpreta como secuencia.
    cmd = [cfg.ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-protocol_whitelist", "file",
           *(_IMAGE_DEMUX.get(src.suffix.lower()) or ["-f", "image2", "-pattern_type", "none"]),
           "-i", f"file:{src}", "-frames:v", "1",
           "-vf", _SCALE + ",format=yuvj420p", "-q:v", "3", "-map_metadata", "-1", "-f", "image2",
           "-c:v", "mjpeg", "-y", str(tmp)]
    try:
        code, err = _run_ffmpeg(cmd, 0, 60)
    except FileNotFoundError as exc:
        raise MediaError("ffmpeg no esta en el PATH") from exc
    if code != 0 or not tmp.exists() or tmp.stat().st_size == 0:
        raise MediaError(f"ffmpeg no pudo convertir la imagen: {err.strip()[-300:] or 'sin detalle'}")
    pi = ffprobe_info(cfg, tmp)
    return ProxyResult(tmp, "image", None, pi["width"], pi["height"], None, 0.0, False, None, None)


def _make_video(cfg: Config, src: Path, tmp: Path, info: dict, start, end, progress) -> ProxyResult:
    plan = plan_clip(info["duration"], start, end)
    expect = plan.duration_s
    if info["duration"]:
        expect = min(expect, max(0.1, info["duration"] - plan.offset_s))
    timeout = max(120.0, expect * 6)
    encoders = (["h264_nvenc"] if cfg.proxy_hw_encoder and nvenc_available(cfg) else []) + ["libx264"]
    last_err = ""
    used = None
    for enc in encoders:
        try:
            code, err = _run_ffmpeg(_video_cmd(cfg, src, tmp, plan, info, enc), expect, timeout, progress)
        except FileNotFoundError as exc:
            raise MediaError("ffmpeg no esta en el PATH") from exc
        if code == 0 and tmp.exists() and tmp.stat().st_size > 0:
            used = enc
            break
        last_err = err
        tmp.unlink(missing_ok=True)
        if enc == "h264_nvenc":
            print("  NVENC no disponible para este video; se usa libx264", file=sys.stderr, flush=True)
    if used is None:
        raise MediaError(f"ffmpeg no pudo generar el proxy: {last_err.strip()[-300:] or 'sin detalle'}")
    pi = ffprobe_info(cfg, tmp)
    dur = round(pi["duration"], 3) if pi["duration"] else plan.duration_s
    marker = plan.marker_s
    if marker is not None and dur is not None:
        marker = round(min(marker, dur), 3)
    return ProxyResult(tmp, "video", dur, pi["width"], pi["height"], marker, plan.offset_s, plan.truncated,
                       used, info["duration"])


# ---------------------------------------------------------------- cache LRU
def touch(path: Path) -> None:
    """Marca un proxy como usado (la limpieza LRU ordena por fecha de modificacion)."""
    try:
        os.utime(path, None)
    except OSError:
        pass


def cleanup_cache(cfg: Config, keep: set[Path] | None = None) -> int:
    """Borra los proxies menos usados hasta quedar bajo ``cache_max_mb``. Devuelve cuantos borro."""
    limit = int(cfg.cache_max_mb) * 1024 * 1024
    keep = {p.resolve() for p in (keep or set())}
    files = []
    now = time.time()
    for p in proxy_dir(cfg).iterdir():
        try:
            st = p.stat()
        except OSError:
            continue
        if not p.is_file():
            continue
        if ".tmp" in p.name:  # temporales huerfanos de un fallo (mas de un dia)
            if now - st.st_mtime > 86400:
                p.unlink(missing_ok=True)
            continue
        files.append((st.st_mtime, st.st_size, p))
    total = sum(f[1] for f in files)
    removed = 0
    for _mtime, size, p in sorted(files):
        if total <= limit:
            break
        if p.resolve() in keep:
            continue
        try:
            p.unlink()
            total -= size
            removed += 1
        except OSError:
            continue
    return removed
