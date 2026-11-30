"""Caducidad de tokens por inactividad, celulares desactivados y ACL de la carpeta de datos."""

import logging
import os
import subprocess

import pytest
from starlette.websockets import WebSocketDisconnect

from couchcode_hub import __main__ as cli
from couchcode_hub import config as config_mod
from couchcode_hub.approval import save_pin
from conftest import auth
from test_decisions import PIN, decide, poll, waiting_request

DAY = 86400


class FakeClock:
    def __init__(self, t=1_700_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


# ---------------------------------------------------------------- caducidad
def test_idle_token_expires_after_30_days(env):
    clock = FakeClock()
    env.store.clock = clock
    with env.client() as c:
        tv = env.pair(c, "tv")
        clock.t += 29 * DAY
        assert c.get("/v1/me", headers=auth(tv["token"])).status_code == 200  # uso: reinicia el plazo
        clock.t += 29 * DAY
        assert c.get("/v1/me", headers=auth(tv["token"])).status_code == 200
        clock.t += 30 * DAY + 1
        r = c.get("/v1/me", headers=auth(tv["token"]))
        assert r.status_code == 401 and r.json() == {"error": "no_autorizado"}
        dev = env.store.get_device(tv["device_id"])
        assert dev["expired_at"] == clock.t and dev["revoked_at"] is None
        clock.t -= 10 * DAY  # aunque el reloj retroceda, sigue caducado: hay que reemparejar
        assert c.get("/v1/me", headers=auth(tv["token"])).status_code == 401
        assert env.store.revoked_ids([tv["device_id"]]) == {tv["device_id"]}  # cierra su WebSocket


def test_expiry_is_configurable(make_env):
    env = make_env(device_idle_expiry_days=2)
    clock = FakeClock()
    env.store.clock = clock
    with env.client() as c:
        tv = env.pair(c, "tv")
        clock.t += 2 * DAY + 1
        assert c.get("/v1/me", headers=auth(tv["token"])).status_code == 401


def test_expired_token_rejected_on_websocket(env):
    clock = FakeClock()
    env.store.clock = clock
    with env.client() as c:
        tv = env.pair(c, "tv")
        clock.t += 31 * DAY
        with c.websocket_connect("ws://127.0.0.1:8765/v1/ws", headers=auth(tv["token"])) as ws:
            assert ws.receive_json() == {"type": "error", "code": "no_autorizado"}
            with pytest.raises(WebSocketDisconnect) as exc:
                ws.receive_text()
            assert exc.value.code == 4401


def test_last_seen_write_is_throttled(env):
    clock = FakeClock()
    env.store.clock = clock
    with env.client() as c:
        tv = env.pair(c, "tv")
        t0 = env.store.get_device(tv["device_id"])["last_seen"]
        clock.t += 30
        assert c.get("/v1/me", headers=auth(tv["token"])).status_code == 200
        assert env.store.get_device(tv["device_id"])["last_seen"] == t0  # menos de 60 s: no escribe
        clock.t += 31
        assert c.get("/v1/me", headers=auth(tv["token"])).status_code == 200
        assert env.store.get_device(tv["device_id"])["last_seen"] == clock.t


def test_devices_list_shows_expired(env, monkeypatch, capsys):
    clock = FakeClock()
    env.store.clock = clock
    with env.client() as c:
        old = env.pair(c, "tv")
        clock.t += 31 * DAY
        c.get("/v1/me", headers=auth(old["token"]))  # marca expired_at
        env.pair(c, "tv")
    monkeypatch.setattr(cli, "Store", lambda path: env.store)
    monkeypatch.setattr(env.store, "close", lambda: None)
    assert cli.main(["devices", "list"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert any(old["device_id"] in ln and "CADUCADO" in ln for ln in out)
    assert any(old["device_id"] not in ln and "activo" in ln for ln in out)


def test_expiry_config_validation():
    for bad in (0, -1, 4000, "30", True):
        cfg = config_mod.Config(device_idle_expiry_days=bad)
        with pytest.raises(config_mod.ConfigError):
            config_mod.validate_limits(cfg)


# ---------------------------------------------------------------- celulares desactivados
@pytest.fixture
def nophone(make_env):
    return make_env(phone_devices_enabled=False)


def test_phone_disabled_is_default():
    assert config_mod.Config().phone_devices_enabled is False


def test_phone_pairing_rejected_and_code_not_consumed(nophone):
    with nophone.client() as c:
        code = nophone.hub.pairing.new_code()
        r = c.post("/v1/pair", json={"code": code, "device_name": "cel", "kind": "phone"})
        assert r.status_code == 403 and r.json() == {"error": "celulares_desactivados"}
        r = c.post("/v1/pair", json={"code": code, "device_name": "tv", "kind": "tv"})
        assert r.status_code == 200  # el codigo sigue sirviendo para la TV


def test_existing_phone_token_rejected(nophone):
    _, token = nophone.store.add_device("cel viejo", "phone")
    with nophone.client() as c:
        rec, _ = waiting_request(nophone, c)
        assert c.get("/v1/me", headers=auth(token)).status_code == 401
        assert c.get("/v1/requests", headers=auth(token)).status_code == 401
        r = decide(c, token, rec["id"], "allow")
        assert r.status_code == 401
        assert nophone.store.get_request(rec["id"])["awaiting_decision"] is True
        with c.websocket_connect("ws://127.0.0.1:8765/v1/ws") as ws:
            ws.send_json({"type": "auth", "token": token})
            assert ws.receive_json()["code"] == "no_autorizado"


def test_tv_still_decides_with_pin_when_phones_disabled(nophone):
    save_pin(nophone.cfg.pin_path, PIN)
    with nophone.client() as c:
        tv = nophone.pair(c, "tv")
        rec, corr = waiting_request(nophone, c)
        assert decide(c, tv["token"], rec["id"], "allow").json() == {"error": "pin_requerido"}
        assert decide(c, tv["token"], rec["id"], "allow", PIN).status_code == 200
        assert poll(c, corr)["decision"] == "allow"


def test_phone_page_shows_notice_when_disabled(nophone, env):
    with nophone.client() as c:
        r = c.get("/")
        assert r.status_code == 200 and "Remote Control" in r.text and "app.js" not in r.text
    with env.client() as c:  # con celulares activados, la pagina normal
        assert "app.js" in c.get("/").text


# ---------------------------------------------------------------- ACL de %APPDATA%\CouchCode
class Res:
    def __init__(self, code=0, out="", err=""):
        self.returncode, self.stdout, self.stderr = code, out, err


@pytest.mark.skipif(os.name != "nt", reason="icacls solo existe en Windows")
def test_lock_down_dir_runs_icacls(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setenv("USERNAME", "usuario")
    monkeypatch.setenv("USERDOMAIN", "PC")
    monkeypatch.setattr(config_mod.subprocess, "run", lambda cmd, **kw: calls.append((cmd, kw)) or Res())
    assert config_mod.lock_down_dir(tmp_path) is True
    cmd, kw = calls[0]
    assert cmd == ["icacls", str(tmp_path), "/inheritance:r", "/grant:r", r"PC\usuario:(OI)(CI)F",
                   "*S-1-5-18:(OI)(CI)F"]
    assert "shell" not in kw and kw["creationflags"] == getattr(subprocess, "CREATE_NO_WINDOW", 0)
    assert config_mod.reset_acl_tree(tmp_path) is True
    assert calls[1][0] == ["icacls", str(tmp_path), "/reset", "/T", "/C", "/Q"]


@pytest.mark.skipif(os.name != "nt", reason="icacls solo existe en Windows")
def test_lock_down_dir_never_crashes(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(config_mod.subprocess, "run", lambda cmd, **kw: Res(5, err="Acceso denegado"))
    with caplog.at_level(logging.WARNING, logger="couchcode.acl"):
        assert config_mod.lock_down_dir(tmp_path) is False
    assert "Acceso denegado" in caplog.text

    def boom(cmd, **kw):
        raise FileNotFoundError("icacls")
    monkeypatch.setattr(config_mod.subprocess, "run", boom)
    assert config_mod.lock_down_dir(tmp_path) is False


def test_set_pin_applies_acl(tmp_path, monkeypatch):
    monkeypatch.setenv("COUCHCODE_HOME", str(tmp_path / "home"))
    calls = []
    monkeypatch.setattr(cli, "lock_down_dir", lambda p: calls.append(p) or True)
    assert cli.main(["set-pin", PIN]) == 0
    assert calls == [tmp_path / "home"]
