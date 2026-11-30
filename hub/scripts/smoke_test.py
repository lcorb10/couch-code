"""Prueba de humo de punta a punta, sin tocar la TV ni la configuracion real.

Arranca el hub en 127.0.0.1 en un puerto de prueba con datos en una carpeta temporal,
empareja un dispositivo, envia una Notification falsa a traves del script de hook real,
comprueba que llega por WebSocket, prueba auto-resolucion, un medio con Range y la
revocacion, y detiene el hub. Uso (desde hub/):

    .venv\\Scripts\\python.exe scripts\\smoke_test.py
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import websockets

HUB_DIR = Path(__file__).resolve().parents[1]
HOOK = HUB_DIR.parent / "hooks" / "couchcode_notify.py"
PORT = 18765
BASE = f"http://127.0.0.1:{PORT}"
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def http(method, path, body=None, token=None, headers=None):
    h = {"Content-Type": "application/json", **(headers or {})}
    if token:
        h["Authorization"] = f"Bearer {token}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method, headers=h)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=10) as r:
            return r.status, r.read(), dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read(), dict(e.headers)


def run_hook(payload: dict, env: dict) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-I", str(HOOK)], input=json.dumps(payload).encode(),
                          capture_output=True, env=env, timeout=10, creationflags=NOWIN)


def check(cond, label):
    print(("OK   " if cond else "FAIL ") + label, flush=True)
    if not cond:
        raise SystemExit(1)


async def main() -> None:
    home = Path(tempfile.mkdtemp(prefix="couchcode-smoke-"))
    media_dir = home / "media"
    media_dir.mkdir()
    (home / "config.json").write_text(json.dumps({"host": "127.0.0.1", "port": PORT,
                                                   "media_roots": [str(media_dir)]}), encoding="utf-8")
    env = {**os.environ, "COUCHCODE_HOME": str(home), "COUCHCODE_HUB_URL": BASE, "PYTHONUTF8": "1"}
    log = open(home / "serve.out", "w+", encoding="utf-8")
    proc = subprocess.Popen([sys.executable, "-m", "couchcode_hub", "serve"], cwd=HUB_DIR, env=env,
                            stdout=log, stderr=subprocess.STDOUT, creationflags=NOWIN)
    try:
        code = None
        for _ in range(100):
            time.sleep(0.1)
            m = re.search(r"emparejamiento: (\d{6})", (home / "serve.out").read_text(encoding="utf-8"))
            if m:
                code = m.group(1)
                break
        check(code is not None, "hub arrancado en 127.0.0.1 e imprime codigo de emparejamiento")
        for _ in range(50):
            try:
                if http("GET", "/v1/health")[0] == 200:
                    break
            except OSError:
                time.sleep(0.1)

        st, body, _ = http("GET", "/v1/requests")
        check(st == 401, "sin token -> 401")
        st, body, _ = http("POST", "/v1/pair", {"code": code, "device_name": "TV de prueba", "kind": "tv"})
        check(st == 200, "emparejamiento con el codigo")
        dev = json.loads(body)
        token = dev["token"]
        st, *_ = http("POST", "/v1/pair", {"code": code, "device_name": "otra", "kind": "tv"})
        check(st == 410, "el codigo no se puede reutilizar")
        st, body, _ = http("POST", "/v1/pair", {"code": "000000", "device_name": "cel", "kind": "phone"})
        check(st == 403 and json.loads(body)["error"] == "celulares_desactivados",
              "celulares desactivados por defecto: emparejar un telefono -> 403")

        async with websockets.connect(f"ws://127.0.0.1:{PORT}/v1/ws", max_size=65536) as ws:
            await ws.send(json.dumps({"type": "auth", "token": token, "last_event_id": 0}))
            hello = json.loads(await asyncio.wait_for(ws.recv(), 3))
            check(hello["type"] == "hello", "WebSocket autenticado (hello)")

            t0 = time.perf_counter()
            p = run_hook({"hook_event_name": "Notification", "session_id": "smoke-1", "cwd": r"C:\x\demo",
                          "notification_type": "permission_prompt", "message": "Claude needs your permission"},
                         env)
            check(p.returncode == 0 and p.stdout == b"", "script de hook: exit 0 y stdout vacio")
            ev = json.loads(await asyncio.wait_for(ws.recv(), 3))
            dt = (time.perf_counter() - t0) * 1000
            check(ev["kind"] == "request.created" and ev["request"]["priority"] == "bloqueante",
                  f"Notification llega por WebSocket como bloqueante ({dt:.0f} ms incluyendo arranque de Python)")
            print("     mensaje WS:", len(json.dumps(ev)), "bytes")

            p = run_hook({"hook_event_name": "PostToolUse", "session_id": "smoke-1", "tool_name": "Bash"}, env)
            ev2 = json.loads(await asyncio.wait_for(ws.recv(), 3))
            check(ev2["kind"] == "request.updated" and ev2["request"]["status"] == "resolved"
                  and ev2["request"]["resolution"] == "atendida_en_pc", "PostToolUse resuelve la solicitud")

            # medio: registrar por CLI (via hub en marcha) y pedir un rango
            clip = media_dir / "clip.mp4"
            if shutil.which("ffmpeg"):
                subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i",
                                "testsrc=duration=2:size=320x240:rate=10", "-c:v", "libx264", "-pix_fmt",
                                "yuv420p", "-y", str(clip)], check=True, creationflags=NOWIN)
            else:
                clip.write_bytes(os.urandom(4096))
            r = subprocess.run([sys.executable, "-m", "couchcode_hub", "media", "add", str(clip), "--start",
                                "00:00:01", "--note", "revisar el corte"], cwd=HUB_DIR, env=env,
                               capture_output=True, text=True, timeout=60, creationflags=NOWIN)
            check(r.returncode == 0 and "Registrado en el hub" in r.stdout, "media add por CLI")
            ev3 = json.loads(await asyncio.wait_for(ws.recv(), 5))
            mid = ev3["request"].get("media_id")
            check(ev3["request"]["type"] == "media_review" and mid, "solicitud media_review por WebSocket")
            st, part, hdr = http("GET", f"/v1/media/{mid}", token=token, headers={"Range": "bytes=0-99"})
            check(st == 206 and len(part) == 100, "GET del medio con Range -> 206")
            st, meta, _ = http("GET", f"/v1/media/{mid}/meta", token=token)
            print("     meta:", json.loads(meta)["meta"].get("streams"))
            if shutil.which("ffmpeg"):
                st, jpg, _ = http("GET", f"/v1/media/{mid}/frame?t=1&w=320", token=token)
                check(st == 200 and jpg[:2] == b"\xff\xd8", "fotograma JPEG generado en cache")

            # revocacion por CLI: el WebSocket se cierra
            r = subprocess.run([sys.executable, "-m", "couchcode_hub", "devices", "revoke", dev["device_id"]],
                               cwd=HUB_DIR, env=env, capture_output=True, text=True, timeout=30,
                               creationflags=NOWIN)
            check(r.returncode == 0, "devices revoke por CLI")
            st, *_ = http("GET", "/v1/requests", token=token)
            check(st == 401, "token revocado -> 401")
            try:
                await asyncio.wait_for(ws.recv(), 12)
                closed = None
            except websockets.ConnectionClosed as exc:
                closed = exc.rcvd.code if exc.rcvd else None
            check(closed == 4401, "WebSocket del dispositivo revocado cerrado con 4401")
        print("SMOKE OK")
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(5)
        log.close()
        print("hub detenido (codigo de salida", proc.returncode, "; en Windows terminate() da 1)")
        for _ in range(10):  # Windows libera los archivos abiertos con un pequeno retraso
            shutil.rmtree(home, ignore_errors=True)
            if not home.exists():
                break
            time.sleep(0.3)


if __name__ == "__main__":
    asyncio.run(main())
