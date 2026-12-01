"""Revision de medios con `show` (D20): proxies, recorte, rutas, Range, opinion de la TV y CLI."""

import hashlib
import json
import logging
import os
import shutil
import socket
import subprocess
import threading
import time
import urllib.request
from pathlib import Path

import pytest
import uvicorn

from couchcode_hub import proxy as proxy_mod
from couchcode_hub.__main__ import main as cli_main
from couchcode_hub.app import create_app
from couchcode_hub.config import SECRET_HEADER, Config
from couchcode_hub.media import MediaError
from couchcode_hub.proxy import (ClipPlan, cleanup_cache, ffprobe_info, make_proxy, plan_clip, proxy_dir,
                                 validate_show_path)
from couchcode_hub.ratelimit import TokenBucket
from couchcode_hub.show import COMMENT_LABEL, RESULT_FOOTER, RESULT_HEADER
from couchcode_hub.store import Store, new_id
from conftest import SECRET, auth

HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
needs_ffmpeg = pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg/ffprobe no estan en el PATH")
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def ff(*args):
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", *args, "-y"], check=True, capture_output=True,
                   creationflags=NOWIN)


@pytest.fixture(scope="module")
def media_dir(tmp_path_factory):
    """Medios sinteticos: video 5 s 1920x1080@60 con seno, video 10 s, PNG grande y GIF."""
    d = tmp_path_factory.mktemp("medios")
    if not HAS_FFMPEG:
        return d
    ff("-f", "lavfi", "-i", "testsrc=duration=5:size=1920x1080:rate=60", "-f", "lavfi", "-i",
       "sine=frequency=440:duration=5", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
       "-c:a", "aac", "-shortest", str(d / "clip.mp4"))
    ff("-f", "lavfi", "-i", "testsrc=duration=10:size=320x240:rate=25", "-c:v", "libx264", "-preset", "ultrafast",
       "-pix_fmt", "yuv420p", str(d / "mudo10.mkv"))
    ff("-f", "lavfi", "-i", "testsrc=size=2000x1500", "-frames:v", "1", str(d / "captura.png"))
    ff("-f", "lavfi", "-i", "testsrc=size=320x240:rate=5:duration=1", str(d / "anim.gif"))
    return d


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


# ---------------------------------------------------------------- recorte (pre-roll y marca)
@pytest.mark.parametrize("dur,start,end,expected", [
    (100.0, 38.0, None, ClipPlan(35.0, 63.0, 3.0, False)),       # start-3 .. start+60
    (100.0, 38.0, 48.0, ClipPlan(35.0, 14.0, 3.0, False)),       # start-3 .. end+1
    (5.0, 1.0, None, ClipPlan(0.0, 5.0, 1.0, False)),            # pre-roll recortado en 0, final del video
    (5.0, 2.0, 3.0, ClipPlan(0.0, 4.0, 2.0, False)),
    (300.0, None, None, ClipPlan(0.0, 300.0, None, False)),      # entero si <= 10 min
    (1200.0, None, None, ClipPlan(0.0, 600.0, None, True)),      # primeros 10 min
    (5000.0, 10.0, 2000.0, ClipPlan(7.0, 600.0, 3.0, True)),     # tramo enorme: maximo 10 min
    (100.0, None, 20.0, ClipPlan(0.0, 21.0, None, False)),       # solo --end
    (None, 38.0, None, ClipPlan(35.0, 63.0, 3.0, False)),        # sin duracion conocida
])
def test_plan_clip(dur, start, end, expected):
    assert plan_clip(dur, start, end) == expected


def test_plan_clip_errors():
    with pytest.raises(MediaError, match="--end"):
        plan_clip(100, 50, 40)
    with pytest.raises(MediaError, match="despues del final"):
        plan_clip(5, 7, None)


# ---------------------------------------------------------------- rutas
@pytest.mark.parametrize("raw,msg", [
    (r"\\servidor\recurso\a.mp4", "UNC"), ("//servidor/recurso/a.mp4", "UNC"),
    (r"\\?\C:\x.mp4", "dispositivo"), (r"\\.\PhysicalDrive0", "dispositivo"),
    (r"C:\temp\CON.mp4", "reservado"), ("NUL", "reservado"), ("", "vacia"),
])
def test_show_path_rejects_network_and_devices(raw, msg):
    with pytest.raises(MediaError, match=msg):
        validate_show_path(raw)


def test_show_path_rejects_dir_missing_ext_empty_and_huge(tmp_path, monkeypatch):
    with pytest.raises(MediaError, match="carpeta"):
        validate_show_path(str(tmp_path))
    with pytest.raises(MediaError, match="no existe"):
        validate_show_path(str(tmp_path / "nada.mp4"))
    (tmp_path / "notas.txt").write_text("x")
    with pytest.raises(MediaError, match="extension"):
        validate_show_path(str(tmp_path / "notas.txt"))
    (tmp_path / "vacio.png").write_bytes(b"")
    with pytest.raises(MediaError, match="vacio"):
        validate_show_path(str(tmp_path / "vacio.png"))
    big = tmp_path / "grande.mp4"
    big.write_bytes(b"x" * 2048)
    monkeypatch.setattr(proxy_mod, "MAX_SOURCE_BYTES", 1024)
    with pytest.raises(MediaError, match="demasiado grande"):
        validate_show_path(str(big))


def test_show_path_accepts_any_local_file(tmp_path):
    f = tmp_path / "sub" / "foto.JPG"
    f.parent.mkdir()
    f.write_bytes(b"\xff\xd8x")
    assert validate_show_path(str(tmp_path / "sub" / ".." / "sub" / "foto.JPG")) == f.resolve()


def test_mapped_network_drive_rejected(tmp_path, monkeypatch):
    f = tmp_path / "a.mp4"
    f.write_bytes(b"x")
    monkeypatch.setattr(proxy_mod, "_is_network_drive", lambda p: True)
    with pytest.raises(MediaError, match="red"):
        validate_show_path(str(f))


# ---------------------------------------------------------------- generacion de proxies
@needs_ffmpeg
@pytest.mark.parametrize("hw", [True, False])
def test_video_proxy_whole(env, media_dir, hw):
    env.cfg.proxy_hw_encoder = hw
    src = media_dir / "clip.mp4"
    before = sha(src)
    res = make_proxy(env.cfg, new_id("med"), src)
    assert res.path.parent == proxy_dir(env.cfg) and res.path.suffix == ".mp4"
    assert res.encoder == ("h264_nvenc" if hw and proxy_mod.nvenc_available(env.cfg) else "libx264")
    assert (res.width, res.height) == (1280, 720)
    assert res.marker_s is None and res.clip_offset_s == 0 and not res.truncated
    assert 4.5 < res.duration_s < 5.5
    out = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", str(res.path)],
                         capture_output=True, check=True, creationflags=NOWIN)
    streams = {s["codec_type"]: s for s in json.loads(out.stdout)["streams"]}
    v, a = streams["video"], streams["audio"]
    assert v["codec_name"] == "h264" and v["pix_fmt"] == "yuv420p"
    n, d = v["avg_frame_rate"].split("/")
    assert float(n) / float(d) <= 30.01
    assert a["codec_name"] == "aac" and a["channels"] == 2
    data = res.path.read_bytes()
    assert data.find(b"moov") < data.find(b"mdat")  # faststart
    assert sha(src) == before  # el original no cambia
    assert sorted(os.listdir(media_dir)) == sorted(["anim.gif", "captura.png", "clip.mp4", "mudo10.mkv"])


@needs_ffmpeg
def test_video_proxy_preroll_and_marker(env, media_dir):
    env.cfg.proxy_hw_encoder = False
    res = make_proxy(env.cfg, new_id("med"), media_dir / "mudo10.mkv", start=6.0, end=7.5)
    assert res.clip_offset_s == 3.0 and res.marker_s == 3.0
    assert 5.0 < res.duration_s < 6.0  # 3..8.5
    assert (res.width, res.height) == (320, 240)  # nunca se agranda
    info = ffprobe_info(env.cfg, res.path)
    assert info["has_audio"] is False  # sin audio en el original: el proxy tampoco
    res2 = make_proxy(env.cfg, new_id("med"), media_dir / "clip.mp4", start=2.0)
    assert res2.clip_offset_s == 0.0 and res2.marker_s == 2.0 and 4.5 < res2.duration_s < 5.5


@needs_ffmpeg
def test_image_proxies(env, media_dir):
    png = make_proxy(env.cfg, new_id("med"), media_dir / "captura.png")
    assert png.path.suffix == ".jpg" and png.path.read_bytes()[:2] == b"\xff\xd8"
    assert (png.width, png.height) == (960, 720) and png.duration_s is None
    gif = make_proxy(env.cfg, new_id("med"), media_dir / "anim.gif")
    assert (gif.width, gif.height) == (320, 240) and gif.path.read_bytes()[:2] == b"\xff\xd8"


@needs_ffmpeg
def test_proxy_failure_is_clear(env, tmp_path):
    bad = tmp_path / "roto.mp4"
    bad.write_bytes(b"esto no es un video" * 100)
    with pytest.raises(MediaError, match="ffprobe"):
        make_proxy(env.cfg, new_id("med"), bad)
    assert not list(proxy_dir(env.cfg).glob("*.tmp*"))


# ---------------------------------------------------------------- cache LRU
def test_cache_lru(env):
    env.cfg.cache_max_mb = 1
    d = proxy_dir(env.cfg)
    files = []
    for i in range(4):
        f = d / f"med_{i:012x}.mp4"
        f.write_bytes(b"x" * 400_000)
        os.utime(f, (1_000_000 + i, 1_000_000 + i))
        files.append(f)
    os.utime(files[0], None)  # el mas antiguo se acaba de usar: pasa a ser el mas reciente
    removed = cleanup_cache(env.cfg, keep={files[1]})
    assert removed == 2
    assert [f.exists() for f in files] == [True, True, False, False]


# ---------------------------------------------------------------- endpoints
def register_show(env, client, paths, **kw):
    """Lo que hace la CLI: proxies + medios en la base + POST /v1/admin/media/show."""
    ids = []
    for p in paths:
        mid = new_id("med")
        res = make_proxy(env.cfg, mid, p, kw.get("start"), kw.get("end"))
        meta = {"source": "show", "kind": res.kind, "duration_s": res.duration_s, "width": res.width,
                "height": res.height, "marker_s": res.marker_s, "clip_offset_s": res.clip_offset_s,
                "truncated": res.truncated, "encoder": res.encoder}
        env.store.add_media(str(p), p.name, None, None, "", meta, mid=mid)
        ids.append(mid)
    body = {"media_ids": ids, "note": kw.get("note", "mira el titulo"), "ask": kw.get("ask"),
            "priority": kw.get("priority", "requiere_atencion"), "project": "demo"}
    r = client.post("/v1/admin/media/show", json=body, headers={SECRET_HEADER: SECRET})
    assert r.status_code == 200, r.text
    return r.json()["request_id"], ids


@needs_ffmpeg
def test_show_request_shape_and_no_paths(env, media_dir):
    with env.client() as c:
        token = env.pair(c, "tv")["token"]
        h = auth(token)
        with c.websocket_connect("ws://127.0.0.1:8765/v1/ws", headers=h) as ws:
            ws.receive_json()  # hello
            rid, ids = register_show(env, c, [media_dir / "mudo10.mkv"], start=6.0, ask="¿Se lee el titulo?")
            ev = ws.receive_json()
        assert ev["kind"] == "request.created"
        compact = ev["request"]
        assert compact["type"] == "media_review" and compact["title"] == "Claude quiere mostrarte un video"
        assert compact["priority"] == "requiere_atencion" and compact["message"] == "mira el titulo"
        item = compact["detail"]["items"][0]
        assert item == {"media_id": ids[0], "kind": "video", "name": "mudo10.mkv", "duration_s": item["duration_s"],
                        "width": 320, "height": 240, "marker_s": 3.0, "clip_offset_s": 3.0}
        assert compact["detail"]["note"] == "mira el titulo" and compact["detail"]["ask"] == "¿Se lee el titulo?"
        lst = c.get("/v1/requests", headers=h).json()["requests"]
        full = c.get(f"/v1/requests/{rid}", headers=h).json()
        media = c.get("/v1/media", headers=h).json()
        meta = c.get(f"/v1/media/{ids[0]}/meta", headers=h).json()
        assert lst[0]["detail"]["items"][0]["media_id"] == ids[0]
        dumped = json.dumps([ev, lst, full, media, meta], ensure_ascii=False)
        for needle in (str(media_dir), str(media_dir).replace("\\", "/"), str(env.home), "\\\\", "C:\\", "C:/"):
            assert needle not in dumped
        # dos elementos mixtos: titulo generico
        rid2, ids2 = register_show(env, c, [media_dir / "captura.png", media_dir / "clip.mp4"],
                                   priority="bloqueante", note="")
        rec = c.get(f"/v1/requests/{rid2}", headers=h).json()
        assert rec["title"] == "Claude quiere mostrarte algo" and rec["priority"] == "bloqueante"
        assert [i["kind"] for i in rec["detail"]["items"]] == ["image", "video"]
        assert rec["detail"]["items"][0]["marker_s"] is None and rec["detail"]["items"][0]["clip_offset_s"] == 0


def test_admin_show_validation(env):
    with env.client() as c:
        hdr = {SECRET_HEADER: SECRET}
        assert c.post("/v1/admin/media/show", json={"media_ids": ["med_000000000000"]},
                      headers=hdr).status_code == 400
        assert c.post("/v1/admin/media/show", json={"media_ids": []}, headers=hdr).status_code == 422
        assert c.post("/v1/admin/media/show", json={"media_ids": ["x"], "priority": "informativa"},
                      headers=hdr).status_code == 400
        assert c.post("/v1/admin/media/show", json={"media_ids": ["x"]}).status_code == 401
    with env.client(ip="192.168.1.60") as lan:
        assert lan.post("/v1/admin/media/show", json={"media_ids": ["x"]}, headers=hdr).status_code == 403
        assert lan.get("/v1/admin/feedback/req_x", headers=hdr).status_code == 403


@needs_ffmpeg
def test_proxy_endpoint_range(env, media_dir):
    with env.client() as c:
        h = auth(env.pair(c, "tv")["token"])
        rid, (vid,) = register_show(env, c, [media_dir / "clip.mp4"])
        _, (img,) = register_show(env, c, [media_dir / "captura.png"])
        path = proxy_mod.proxy_path(env.cfg, vid, "video")
        data = path.read_bytes()
        assert c.get(f"/v1/media/{vid}/proxy").status_code == 401
        r = c.get(f"/v1/media/{vid}/proxy", headers=h)
        assert r.status_code == 200 and r.content == data
        assert r.headers["content-type"] == "video/mp4" and r.headers["accept-ranges"] == "bytes"
        assert r.headers["content-length"] == str(len(data))
        assert str(env.home) not in r.headers.get("content-disposition", "")
        r = c.get(f"/v1/media/{vid}/proxy", headers={**h, "Range": "bytes=100-1099"})
        assert r.status_code == 206 and r.content == data[100:1100]
        assert r.headers["content-range"] == f"bytes 100-1099/{len(data)}"
        assert r.headers["content-length"] == "1000"
        r = c.get(f"/v1/media/{vid}/proxy", headers={**h, "Range": "bytes=-10"})
        assert r.status_code == 206 and r.content == data[-10:]
        assert c.get(f"/v1/media/{vid}/proxy", headers={**h, "Range": f"bytes={len(data) + 5}-"}).status_code == 416
        r = c.get(f"/v1/media/{img}/proxy", headers=h)
        assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
        assert c.get("/v1/media/med_ffffffffffff/proxy", headers=h).status_code == 404
        # el original (fuera de media_roots) no se sirve por /v1/media/{id}
        assert c.get(f"/v1/media/{vid}", headers=h).status_code == 410
        path.unlink()
        assert c.get(f"/v1/media/{vid}/proxy", headers=h).status_code == 410


# ---------------------------------------------------------------- opinion desde la TV
@pytest.fixture
def shown(env, media_dir):
    if not HAS_FFMPEG:
        pytest.skip("ffmpeg/ffprobe no estan en el PATH")
    env.hub.decision_bucket = TokenBucket(100, 100)  # estas pruebas hacen muchas peticiones seguidas
    c = env.client()
    c.__enter__()
    token = env.pair(c, "tv")["token"]
    rid, _ = register_show(env, c, [media_dir / "captura.png"])
    yield c, auth(token), rid
    c.__exit__(None, None, None)


def test_feedback_contract(env, shown, caplog):
    c, h, rid = shown
    hdr = {SECRET_HEADER: SECRET}
    assert c.get(f"/v1/admin/feedback/{rid}?timeout=0", headers=hdr).json() == {"status": "pendiente"}
    bad = [
        ({"verdict": "genial"}, "verdict"),
        ({"verdict": "comentario"}, "necesita texto"),
        ({"verdict": "comentario", "text": "   "}, "necesita texto"),
        ({"verdict": "problema", "text": "x" * 1001}, "1000"),
        ({"verdict": "problema", "text": "linea1\nlinea2"}, "control"),
        ({"verdict": "ok", "text": 5}, "texto"),
    ]
    for body, why in bad:
        r = c.post(f"/v1/requests/{rid}/feedback", json=body, headers=h)
        assert r.status_code == 422 and r.json()["error"] == "respuesta_invalida", body
        assert why in r.json()["detalle"]
    r = c.post(f"/v1/requests/{rid}/feedback", content=b"no json", headers=h)
    assert r.status_code == 422
    assert c.post("/v1/requests/req_000000000000/feedback", json={"verdict": "ok"}, headers=h).status_code == 404
    assert c.post(f"/v1/requests/{rid}/feedback", json={"verdict": "ok"}).status_code == 401
    secret_text = "el logo tapa el subtitulo en el segundo 12"
    with caplog.at_level(logging.INFO, logger="couchcode.audit"):
        r = c.post(f"/v1/requests/{rid}/feedback", json={"verdict": "problema", "text": secret_text}, headers=h)
    assert r.status_code == 200 and r.json() == {"status": "recibido"}
    audit_text = "\n".join(x.getMessage() for x in caplog.records)
    assert secret_text not in audit_text and f"{len(secret_text)} caracteres" in audit_text
    # gana la primera
    r = c.post(f"/v1/requests/{rid}/feedback", json={"verdict": "ok"}, headers=h)
    assert r.status_code == 409 and r.json() == {"error": "no_esperando"}
    rec = c.get(f"/v1/requests/{rid}", headers=h).json()
    assert rec["status"] == "resolved" and rec["resolution"] == "revisado_en_tv"
    assert secret_text not in json.dumps(rec) and "answers" not in rec and "decision" not in rec
    st = c.get(f"/v1/admin/feedback/{rid}?timeout=0", headers=hdr).json()
    assert st == {"status": "respondida", "verdict": "problema", "text": secret_text}


def test_feedback_only_for_media_review(env, shown):
    c, h, _ = shown
    env.hook(c, {"hook_event_name": "Notification", "session_id": "s1", "cwd": "C:/x/demo",
                 "notification_type": "idle_prompt", "message": "hola"})
    other = [r for r in env.store.list_requests("open") if r["type"] != "media_review"][0]
    r = c.post(f"/v1/requests/{other['id']}/feedback", json={"verdict": "ok"}, headers=h)
    assert r.status_code == 409 and r.json()["error"] == "no_esperando"
    assert c.get(f"/v1/admin/feedback/{other['id']}", headers={SECRET_HEADER: SECRET}).status_code == 404


def test_feedback_cleans_text_and_postpone_state(env, shown):
    c, h, rid = shown
    hdr = {SECRET_HEADER: SECRET}
    assert c.post(f"/v1/requests/{rid}/postpone", json={"minutes": 5}, headers=h).status_code == 200
    assert c.get(f"/v1/admin/feedback/{rid}?timeout=0", headers=hdr).json() == {"status": "pospuesta"}
    r = c.post(f"/v1/requests/{rid}/feedback",
               json={"verdict": "comentario", "text": "sube\u200b el volumen token=abc123"}, headers=h)
    assert r.status_code == 200  # se puede opinar aunque este pospuesta
    st = c.get(f"/v1/admin/feedback/{rid}?timeout=0", headers=hdr).json()
    assert st["text"] == "sube el volumen token=[REDACTED]"


def test_feedback_long_poll_wakes(env, shown):
    c, h, rid = shown
    hdr = {SECRET_HEADER: SECRET}

    def later():
        time.sleep(0.5)
        env.client().post(f"/v1/requests/{rid}/feedback", json={"verdict": "ok"}, headers=h)

    t = threading.Thread(target=later)
    t.start()
    t0 = time.monotonic()
    st = c.get(f"/v1/admin/feedback/{rid}?timeout=10", headers=hdr).json()
    t.join()
    assert st == {"status": "respondida", "verdict": "ok", "text": ""}
    assert time.monotonic() - t0 < 6


# ---------------------------------------------------------------- CLI contra un hub real
def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def port_free(port: int) -> bool:
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


class LiveHub:
    def __init__(self, home: Path):
        self.port = free_port()
        (home / "config.json").write_text(json.dumps({"host": "127.0.0.1", "port": self.port,
                                                      "media_roots": [str(home)]}), encoding="utf-8")
        (home / "hook_secret").write_text(SECRET)
        self.cfg = Config(host="127.0.0.1", port=self.port, media_roots=[str(home)])
        self.store = Store(self.cfg.db_path)
        self.app = create_app(self.cfg, self.store, SECRET)
        self.server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_config=None,
                                                    access_log=False, lifespan="on"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self):
        self.thread.start()
        for _ in range(100):
            if self.server.started:
                return self
            time.sleep(0.05)
        raise RuntimeError("el hub de prueba no arranco")

    def __exit__(self, *exc):
        self.server.should_exit = True
        self.thread.join(10)
        self.store.close()
        assert port_free(self.port), "el hub de prueba sigue escuchando"

    def answer_when_ready(self, body: dict) -> threading.Thread:
        _, token = self.store.add_device("tv prueba", "tv")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def run():
            for _ in range(600):
                recs = [r for r in self.store.list_requests("open") if r["type"] == "media_review"]
                if recs:
                    req = urllib.request.Request(
                        f"http://127.0.0.1:{self.port}/v1/requests/{recs[0]['id']}/feedback", method="POST",
                        data=json.dumps(body).encode(),
                        headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
                    opener.open(req, timeout=10).read()
                    return
                time.sleep(0.1)

        t = threading.Thread(target=run, daemon=True)
        t.start()
        return t


@pytest.fixture
def live_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("COUCHCODE_HOME", str(home))
    return home


@needs_ffmpeg
def test_cli_show_respondida(live_home, media_dir, capsys):
    with LiveHub(live_home) as hub:
        t = hub.answer_when_ready({"verdict": "problema", "text": 'el "titulo" sale cortado'})
        code = cli_main(["show", str(media_dir / "clip.mp4"), "--start", "00:00:02", "--note", "titulo",
                         "--ask", "¿Se lee?", "--wait", "30"])
        t.join(5)
    out, err = capsys.readouterr()
    assert code == 0
    lines = out.strip().splitlines()
    assert lines[0] == RESULT_HEADER and lines[-1] == RESULT_FOOTER
    assert lines[1].startswith("solicitud: req_")
    assert "estado: respondida" in lines and "veredicto: problema" in lines
    assert f'{COMMENT_LABEL}: "el \\"titulo\\" sale cortado"' in lines
    assert "generando proxy" in err and "Enviado a la TV" in err
    assert str(media_dir) not in out


@needs_ffmpeg
def test_cli_show_sin_respuesta_and_json(live_home, media_dir, capsys):
    with LiveHub(live_home):
        code = cli_main(["show", str(media_dir / "captura.png"), "--wait", "1"])
        out, _ = capsys.readouterr()
        assert code == 0
        assert "estado: sin_respuesta" in out and "veredicto: -" in out and "feedback req_" in out
        rid = next(l.split(": ", 1)[1] for l in out.splitlines() if l.startswith("solicitud: "))
        code = cli_main(["feedback", rid, "--json"])
        out, _ = capsys.readouterr()
        assert code == 0
        assert json.loads(out) == {"status": "sin_respuesta", "verdict": None, "text": None, "request_id": rid}
        code = cli_main(["show", str(media_dir / "captura.png"), "--wait", "0", "--json"])
        out, _ = capsys.readouterr()
        assert code == 0 and json.loads(out)["status"] == "enviada"


@needs_ffmpeg
def test_cli_show_errors(live_home, media_dir, tmp_path, capsys):
    # hub apagado: error claro y codigo 1, sin generar proxies
    (live_home / "config.json").write_text(json.dumps({"host": "127.0.0.1", "port": free_port()}))
    assert cli_main(["show", str(media_dir / "captura.png"), "--wait", "0"]) == 1
    assert "no esta en marcha" in capsys.readouterr().err
    pdir = live_home / "cache" / "proxies"
    assert not pdir.exists() or not list(pdir.iterdir())
    assert cli_main(["show", r"\\servidor\recurso\a.mp4"]) == 1
    assert "UNC" in capsys.readouterr().err
    assert cli_main(["show", str(tmp_path)]) == 1
    assert "carpeta" in capsys.readouterr().err
    assert cli_main(["show", str(tmp_path / "falta.mp4")]) == 1
    assert "no existe" in capsys.readouterr().err
    assert cli_main(["show", str(media_dir / "captura.png"), "--start", "5"]) == 1
    assert "exactamente un video" in capsys.readouterr().err
    assert cli_main(["show", str(media_dir / "clip.mp4"), "--start", "zz"]) == 1
    assert "HH:MM:SS" in capsys.readouterr().err


def test_feedback_rate_limited(env, shown):
    c, h, rid = shown
    env.hub.decision_bucket = TokenBucket(0.01, 2)
    codes = [c.post(f"/v1/requests/{rid}/feedback", json={"verdict": "x"}, headers=h).status_code for _ in range(4)]
    assert codes[:2] == [422, 422] and codes[2:] == [429, 429]
