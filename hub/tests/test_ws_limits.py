import pytest
from starlette.websockets import WebSocketDisconnect

from couchcode_hub.config import ConfigError, check_bind_host
from conftest import auth


def notif(session="s1", ntype="idle_prompt"):
    return {"hook_event_name": "Notification", "session_id": session, "cwd": "/p/proj",
            "notification_type": ntype, "message": "hola"}


def test_ws_receives_created_and_updated(env):
    with env.client() as c:
        dev = env.pair(c, kind="tv")
        with c.websocket_connect("ws://127.0.0.1:8765/v1/ws") as ws:
            ws.send_json({"type": "auth", "token": dev["token"]})
            hello = ws.receive_json()
            assert hello["type"] == "hello" and hello["device_id"] == dev["device_id"]
            env.hook(c, notif())
            ev = ws.receive_json()
            assert ev["type"] == "event" and ev["kind"] == "request.created"
            assert ev["request"]["priority"] == "requiere_atencion"
            assert set(ev["request"]) <= {"id", "session", "project", "type", "priority", "title", "message",
                                          "created_at", "status", "resolution", "postponed_until", "media_id",
                                          "awaiting_decision", "detail"}
            env.hook(c, {"hook_event_name": "UserPromptSubmit", "session_id": "s1"})
            ev2 = ws.receive_json()
            assert ev2["kind"] == "request.updated" and ev2["request"]["status"] == "resolved"
            assert ev2["id"] > ev["id"]


def test_ws_message_is_small(env):
    with env.client() as c:
        dev = env.pair(c, kind="tv")
        with c.websocket_connect("ws://127.0.0.1:8765/v1/ws", headers=auth(dev["token"])) as ws:
            ws.receive_json()
            env.hook(c, {**notif(), "message": "x" * 5000})
            ev = ws.receive_json()
            assert len(ev["request"]["message"]) <= env.cfg.ws_message_max_chars


def test_ws_header_auth_and_replay(env):
    with env.client() as c:
        dev = env.pair(c, kind="tv")
        env.hook(c, notif("a"))
        env.hook(c, notif("b"))
        env.hook(c, notif("c"))
        _, hi = env.store.event_bounds()
        with c.websocket_connect(f"ws://127.0.0.1:8765/v1/ws?last_event_id={hi - 2}", headers=auth(dev["token"])) as ws:
            assert ws.receive_json()["type"] == "hello"
            replay = [ws.receive_json(), ws.receive_json()]
            assert [e["id"] for e in replay] == [hi - 1, hi]
            assert all(e.get("replay") for e in replay)
            ws.send_json({"type": "resume", "last_event_id": hi - 1})
            assert ws.receive_json()["id"] == hi
            ws.send_json({"type": "ping"})
            assert ws.receive_json() == {"type": "pong"}


def test_ws_resync_when_events_pruned(env):
    with env.client() as c:
        dev = env.pair(c, kind="tv")
        for i in range(5):
            env.hook(c, notif(f"s{i}"))
        env.store.prune(request_retention=1000, event_retention=2)
        with c.websocket_connect("ws://127.0.0.1:8765/v1/ws?last_event_id=1", headers=auth(dev["token"])) as ws:
            ws.receive_json()
            assert ws.receive_json()["type"] == "resync"


def test_ws_oversized_message_closes(env):
    with env.client() as c:
        dev = env.pair(c, kind="tv")
        with c.websocket_connect("ws://127.0.0.1:8765/v1/ws", headers=auth(dev["token"])) as ws:
            ws.receive_json()
            ws.send_text("x" * 5000)
            with pytest.raises(WebSocketDisconnect) as exc:
                ws.receive_json()
            assert exc.value.code == 1009


def test_ws_rate_limit_closes(make_env):
    env = make_env(ws_msgs_per_sec=1.0)
    with env.client() as c:
        dev = env.pair(c, kind="tv")
        with c.websocket_connect("ws://127.0.0.1:8765/v1/ws", headers=auth(dev["token"])) as ws:
            ws.receive_json()
            with pytest.raises(WebSocketDisconnect) as exc:
                for _ in range(20):
                    ws.send_json({"type": "ping"})
                    ws.receive_json()
            assert exc.value.code == 1008


def test_ws_auth_timeout(make_env):
    env = make_env(ws_auth_timeout_s=0.2)
    with env.client() as c:
        with c.websocket_connect("ws://127.0.0.1:8765/v1/ws") as ws:
            assert ws.receive_json()["code"] == "no_autorizado"


def test_host_header_rejected(env):
    with env.client() as c:
        r = c.get("/v1/health", headers={"Host": "evil.example:8765"})
        assert r.status_code == 400
        assert c.get("/v1/health").status_code == 200


def test_foreign_origin_rejected(env):
    with env.client() as c:
        r = c.post("/v1/pair", json={}, headers={"Origin": "http://evil.example"})
        assert r.status_code == 403
        with pytest.raises(WebSocketDisconnect):
            with c.websocket_connect("ws://127.0.0.1:8765/v1/ws", headers={"Origin": "http://evil.example"}) as ws:
                ws.receive_json()


def test_security_headers_and_index(env):
    with env.client() as c:
        r = c.get("/")
        assert r.status_code == 200
        assert "aprobar solo esa vez" in r.text.lower() and "permitir siempre\" no es posible" in r.text.lower()
        assert "default-src 'none'" in r.headers["content-security-policy"]
        assert r.headers["x-frame-options"] == "DENY"
        assert "http" not in r.text.split("<body>")[0].replace("http-equiv", "")  # sin CDNs
        assert c.get("/static/app.js").status_code == 200
        assert c.get("/docs").status_code == 404
        assert c.get("/openapi.json").status_code == 404


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "8.8.8.8", "example.com"])
def test_bind_host_refused(host):
    with pytest.raises(ConfigError):
        check_bind_host(host, allow_all_interfaces=False)


def test_bind_host_allowed():
    check_bind_host("192.168.1.50", False)
    check_bind_host("127.0.0.1", False)
    check_bind_host("0.0.0.0", True)  # solo con flag explicito
    with pytest.raises(ConfigError):
        check_bind_host("8.8.8.8", True)  # nunca IP publica
