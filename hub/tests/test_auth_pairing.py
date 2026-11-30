import sqlite3

import pytest
from starlette.websockets import WebSocketDisconnect

from couchcode_hub.pairing import PairingManager
from conftest import auth


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


# ---------------------------------------------------------------- autenticacion
def test_no_token_is_401(env):
    with env.client() as c:
        for path in ("/v1/requests", "/v1/media", "/v1/me", "/v1/sessions", "/v1/media/med_000000000000"):
            r = c.get(path)
            assert r.status_code == 401, path
            assert r.headers.get("www-authenticate") == "Bearer"


def test_wrong_token_is_401(env):
    with env.client() as c:
        env.pair(c)
        assert c.get("/v1/requests", headers=auth("x" * 43)).status_code == 401


def test_valid_token_ok_and_revoked_401(env):
    with env.client() as c:
        dev = env.pair(c)
        assert c.get("/v1/me", headers=auth(dev["token"])).status_code == 200
        assert env.store.revoke_device(dev["device_id"])
        assert c.get("/v1/me", headers=auth(dev["token"])).status_code == 401
        assert c.post("/v1/requests/x/seen", headers=auth(dev["token"])).status_code == 401


def test_ws_without_token_closed(env):
    with env.client() as c:
        with c.websocket_connect("ws://127.0.0.1:8765/v1/ws") as ws:
            ws.send_json({"type": "auth", "token": "nope"})
            msg = ws.receive_json()
            assert msg == {"type": "error", "code": "no_autorizado"}
            with pytest.raises(WebSocketDisconnect) as exc:
                ws.receive_json()
            assert exc.value.code == 4401


def test_ws_revoked_token_closed(env):
    with env.client() as c:
        dev = env.pair(c)
        env.store.revoke_device(dev["device_id"])
        with c.websocket_connect("ws://127.0.0.1:8765/v1/ws", headers=auth(dev["token"])) as ws:
            ws.send_json({"type": "auth", "token": dev["token"]})
            assert ws.receive_json()["code"] == "no_autorizado"


def test_token_stored_only_as_hash(env):
    with env.client() as c:
        dev = env.pair(c)
    con = sqlite3.connect(env.cfg.db_path)
    dump = "\n".join(con.iterdump())
    con.close()
    assert dev["token"] not in dump


# ---------------------------------------------------------------- emparejamiento (unidad)
def test_pairing_expires_after_ttl():
    clk = FakeClock()
    pm = PairingManager(ttl_s=300, max_attempts=5, clock=clk)
    code = pm.new_code()
    clk.t += 301
    res = pm.try_consume(code)
    assert not res.ok and res.reason == "expired"
    assert pm.try_consume(code).reason == "no_code"


def test_pairing_valid_within_ttl_and_one_time():
    clk = FakeClock()
    pm = PairingManager(ttl_s=300, max_attempts=5, clock=clk)
    code = pm.new_code()
    clk.t += 299
    assert pm.try_consume(code).ok
    assert pm.try_consume(code).reason == "no_code"  # un solo uso


def test_pairing_locks_after_5_failures():
    pm = PairingManager(ttl_s=300, max_attempts=5)
    code = pm.new_code()
    wrong = "000000" if code != "000000" else "111111"
    reasons = [pm.try_consume(wrong).reason for _ in range(5)]
    assert reasons == ["invalid"] * 4 + ["locked"]
    assert pm.try_consume(code).reason == "no_code"  # ni el correcto sirve ya


def test_pairing_code_format():
    pm = PairingManager()
    for _ in range(50):
        c = pm.new_code()
        assert len(c) == 6 and c.isdigit()


# ---------------------------------------------------------------- emparejamiento (endpoint)
def test_pair_endpoint_errors(env):
    with env.client() as c:
        body = {"code": "123456", "device_name": "tv", "kind": "tv"}
        assert c.post("/v1/pair", json=body).json()["error"] == "codigo_no_code"
        code = env.hub.pairing.new_code()
        wrong = "000000" if code != "000000" else "111111"
        r = c.post("/v1/pair", json={**body, "code": wrong})
        assert r.status_code == 401 and r.json()["error"] == "codigo_invalid"
        assert c.post("/v1/pair", json={**body, "kind": "laptop"}).status_code == 422
        assert c.post("/v1/pair", json={**body, "code": "12a456"}).status_code == 422
        r = c.post("/v1/pair", json={**body, "code": code})
        assert r.status_code == 200
        data = r.json()
        assert data["kind"] == "tv" and len(data["token"]) >= 40


def test_pair_endpoint_lock_via_http(env):
    with env.client() as c:
        code = env.hub.pairing.new_code()
        wrong = "000000" if code != "000000" else "111111"
        statuses = [c.post("/v1/pair", json={"code": wrong, "device_name": "x", "kind": "phone"}).status_code
                    for _ in range(5)]
        assert statuses == [401, 401, 401, 401, 410]
        r = c.post("/v1/pair", json={"code": code, "device_name": "x", "kind": "phone"})
        assert r.status_code == 410


def test_devices_cannot_reach_admin_or_hooks(env):
    with env.client() as c:
        dev = env.pair(c)
        h = auth(dev["token"])
        assert c.post("/v1/admin/pairing-code", headers=h).status_code == 401
        assert c.post("/v1/hooks/claude", headers=h, json={"hook_event_name": "Stop"}).status_code == 401
    with env.client(ip="192.168.1.60") as lan:
        assert lan.post("/v1/admin/pairing-code", headers=h).status_code == 403
