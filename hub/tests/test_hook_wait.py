"""Script de hook en modo PermissionRequest contra un hub real (uvicorn en un hilo, puerto libre).

Comprueba la salida EXACTA en allow/deny, nada en stdout si nadie responde y fail-open si el
hub no esta.
"""

import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
import uvicorn

from couchcode_hub.app import create_app
from couchcode_hub.approval import save_pin
from couchcode_hub.config import Config
from couchcode_hub.store import Store

SCRIPT = Path(__file__).resolve().parents[2] / "hooks" / "couchcode_notify.py"
SECRET = "k" * 43
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
ALLOW = '{"hookSpecificOutput":{"hookEventName":"PermissionRequest","decision":{"behavior":"allow"}}}'


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class LiveHub:
    def __init__(self, home: Path, wait_s: int):
        self.home = home
        self.port = free_port()
        self.cfg = Config(host="127.0.0.1", port=self.port, media_roots=[str(home)], phone_devices_enabled=True)
        self.cfg.remote_approval_wait_s = wait_s
        (home / "hook_secret").write_text(SECRET)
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

    def url(self):
        return f"http://127.0.0.1:{self.port}"

    def token(self, kind):
        dev, token = self.store.add_device("prueba", kind)
        return token

    def decide(self, token, req_id, behavior, pin=None):
        import urllib.request
        body = {"behavior": behavior, **({"pin": pin} if pin else {})}
        req = urllib.request.Request(f"{self.url()}/v1/requests/{req_id}/decision", method="POST",
                                     data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=10) as r:
            return r.status, json.loads(r.read())


def start_hook(home: Path, url: str, payload: dict) -> subprocess.Popen:
    env = {"COUCHCODE_HOME": str(home), "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""), "COUCHCODE_HUB_URL": url}
    p = subprocess.Popen([sys.executable, "-I", str(SCRIPT)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, env=env, creationflags=NOWIN)
    p.stdin.write(json.dumps(payload).encode())
    p.stdin.close()
    return p


def perm_payload():
    return {"hook_event_name": "PermissionRequest", "session_id": "sess-hook", "cwd": "C:/x/demo",
            "tool_name": "Bash", "tool_input": {"command": "npm publish"},
            "permission_suggestions": [{"type": "addRules", "behavior": "allow"}]}


def wait_awaiting(hub: LiveHub, timeout=10.0) -> dict:
    end = time.time() + timeout
    while time.time() < end:
        for r in hub.store.list_requests("open"):
            if r["awaiting_decision"]:
                return r
        time.sleep(0.05)
    raise AssertionError("el hook no dejo la solicitud esperando")


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("COUCHCODE_HOME", str(h))
    return h


def test_hook_prints_exact_allow_from_phone(home):
    with LiveHub(home, wait_s=20) as hub:
        p = start_hook(home, hub.url(), perm_payload())
        rec = wait_awaiting(hub)
        assert hub.decide(hub.token("phone"), rec["id"], "allow") == (200, {"status": "decidida", "behavior": "allow"})
        out, _ = p.communicate(timeout=15)
    assert p.returncode == 0
    assert out.decode() == ALLOW  # sin updatedPermissions ni updatedInput, aunque vinieran sugerencias
    assert "updatedPermissions" not in out.decode() and "updatedInput" not in out.decode()


def test_hook_prints_exact_allow_from_tv_with_pin(home):
    with LiveHub(home, wait_s=20) as hub:
        save_pin(hub.cfg.pin_path, "7391")
        p = start_hook(home, hub.url(), perm_payload())
        rec = wait_awaiting(hub)
        assert hub.decide(hub.token("tv"), rec["id"], "allow", "7391")[0] == 200
        out, _ = p.communicate(timeout=15)
    assert p.returncode == 0 and out.decode() == ALLOW


@pytest.mark.parametrize("kind,place", [("tv", "TV"), ("phone", "celular")])
def test_hook_prints_exact_deny(home, kind, place):
    with LiveHub(home, wait_s=20) as hub:
        p = start_hook(home, hub.url(), perm_payload())
        rec = wait_awaiting(hub)
        assert hub.decide(hub.token(kind), rec["id"], "deny")[0] == 200
        out, _ = p.communicate(timeout=15)
    assert p.returncode == 0
    assert out.decode() == ('{"hookSpecificOutput":{"hookEventName":"PermissionRequest","decision":'
                            '{"behavior":"deny","message":"Denegado desde %s en Couch Code"}}}' % place)


def test_hook_silent_on_timeout_and_expires(home):
    with LiveHub(home, wait_s=2) as hub:
        t0 = time.time()
        p = start_hook(home, hub.url(), perm_payload())
        out, err = p.communicate(timeout=20)
        elapsed = time.time() - t0
        assert p.returncode == 0 and out == b""
        assert 1.5 <= elapsed < 10
        rec = hub.store.list_requests("open")[0]
        assert rec["awaiting_decision"] is False  # caducado: una decision tardia se rechaza
        import urllib.error
        with pytest.raises(urllib.error.HTTPError) as exc:
            hub.decide(hub.token("phone"), rec["id"], "allow")
        assert exc.value.code == 409


def test_hook_silent_when_resolved_in_pc(home):
    with LiveHub(home, wait_s=60) as hub:
        p = start_hook(home, hub.url(), perm_payload())
        wait_awaiting(hub)
        t0 = time.time()
        q = start_hook(home, hub.url(), {"hook_event_name": "UserPromptSubmit", "session_id": "sess-hook"})
        q.communicate(timeout=10)
        out, _ = p.communicate(timeout=15)
        assert out == b"" and p.returncode == 0 and time.time() - t0 < 10


def test_permission_hook_fail_open_when_hub_down(home):
    (home / "hook_secret").write_text(SECRET)
    t0 = time.time()
    p = start_hook(home, f"http://127.0.0.1:{free_port()}", perm_payload())
    out, _ = p.communicate(timeout=15)
    assert p.returncode == 0 and out == b"" and time.time() - t0 < 6


def test_other_events_stay_silent_and_do_not_wait(home):
    with LiveHub(home, wait_s=60) as hub:
        t0 = time.time()
        p = start_hook(home, hub.url(), {"hook_event_name": "Notification", "session_id": "s",
                                         "notification_type": "idle_prompt", "message": "hola"})
        out, _ = p.communicate(timeout=10)
        assert out == b"" and p.returncode == 0 and time.time() - t0 < 5
        assert hub.store.list_requests("open")[0]["awaiting_decision"] is False
