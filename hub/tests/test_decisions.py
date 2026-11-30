"""Aprobacion remota de una sola vez: PIN en la TV, celular sin PIN, deny libre, primera decision gana."""

import io
import json
import logging
import secrets

import pytest

from couchcode_hub import __main__ as cli
from couchcode_hub.app import create_app
from couchcode_hub.approval import PinError, hash_pin, load_pin, save_pin, verify_pin
from couchcode_hub.config import SECRET_HEADER
from couchcode_hub.store import Store
from conftest import SECRET, auth

PIN = "7391"
LOCAL = {SECRET_HEADER: SECRET}


def perm(corr=None, session="s1", command="git push origin main", tool="Bash", **extra):
    p = {"hook_event_name": "PermissionRequest", "session_id": session, "cwd": r"C:\x\proyecto",
         "tool_name": tool, "tool_input": {"command": command, "description": "Sube la rama"}, **extra}
    if corr:
        p["_claudetv_corr"] = corr
        p["_claudetv_wait"] = True
    return p


def new_corr():
    return secrets.token_urlsafe(24)


def waiting_request(env, c, **kw):
    corr = new_corr()
    assert env.hook(c, perm(corr, **kw)).status_code == 204
    rec = env.store.get_request_by_corr(corr)
    assert rec["awaiting_decision"] is True
    return rec, corr


def decide(c, token, req_id, behavior, pin=None):
    body = {"behavior": behavior}
    if pin is not None:
        body["pin"] = pin
    return c.post(f"/v1/requests/{req_id}/decision", json=body, headers=auth(token))


def poll(c, corr, timeout=0):
    r = c.get(f"/v1/admin/decisions/{corr}?timeout={timeout}", headers=LOCAL)
    assert r.status_code == 200, r.text
    return r.json()


# ---------------------------------------------------------------- celular
def test_phone_allows_without_pin(env):
    with env.client() as c:
        phone = env.pair(c, "phone")
        rec, corr = waiting_request(env, c)
        assert poll(c, corr) == {"decision": None, "by": None, "answers": None, "wait_s": 110, "closed": False}
        r = decide(c, phone["token"], rec["id"], "allow")
        assert r.status_code == 200 and r.json() == {"status": "decidida", "behavior": "allow"}
        assert poll(c, corr) == {"decision": "allow", "by": "phone", "answers": None, "wait_s": 110, "closed": False}
        full = c.get(f"/v1/requests/{rec['id']}", headers=auth(phone["token"])).json()
        assert full["status"] == "resolved" and full["resolution"] == "aprobada_en_celular"
        assert full["awaiting_decision"] is False


def test_phone_deny(env):
    with env.client() as c:
        phone = env.pair(c, "phone")
        rec, corr = waiting_request(env, c)
        assert decide(c, phone["token"], rec["id"], "deny").status_code == 200
        assert poll(c, corr)["decision"] == "deny"
        assert env.store.get_request(rec["id"])["resolution"] == "denegada_en_celular"


# ---------------------------------------------------------------- TV y PIN
def test_tv_allow_requires_configured_pin(env):
    with env.client() as c:
        tv = env.pair(c, "tv")
        rec, _ = waiting_request(env, c)
        r = decide(c, tv["token"], rec["id"], "allow", PIN)
        assert r.status_code == 403 and r.json() == {"error": "pin_no_configurado"}


def test_tv_allow_pin_flow(env):
    save_pin(env.cfg.pin_path, PIN)
    with env.client() as c:
        tv = env.pair(c, "tv")
        rec, corr = waiting_request(env, c)
        r = decide(c, tv["token"], rec["id"], "allow")
        assert r.status_code == 403 and r.json() == {"error": "pin_requerido"}
        r = decide(c, tv["token"], rec["id"], "allow", "1111")
        assert r.status_code == 403 and r.json() == {"error": "pin_incorrecto", "remaining": 2}
        r = decide(c, tv["token"], rec["id"], "allow", PIN)
        assert r.status_code == 200 and r.json() == {"status": "decidida", "behavior": "allow"}
        assert poll(c, corr) == {"decision": "allow", "by": "tv", "answers": None, "wait_s": 110, "closed": False}
        assert env.store.get_request(rec["id"])["resolution"] == "aprobada_en_tv"
        assert env.hub.pin_guard.failures == 0  # un acierto reinicia el contador


def test_tv_lockout_and_unlock(env):
    save_pin(env.cfg.pin_path, PIN)
    now = [1000.0]
    env.hub.pin_guard.clock = lambda: now[0]
    with env.client() as c:
        tv = env.pair(c, "tv")
        rec, _ = waiting_request(env, c)
        got = [decide(c, tv["token"], rec["id"], "allow", p) for p in ("0000", "1234", "abcd")]
        assert [r.status_code for r in got] == [403, 403, 403]
        assert [r.json()["remaining"] for r in got] == [2, 1, 0]
        r = decide(c, tv["token"], rec["id"], "allow", PIN)  # ni el PIN correcto entra
        assert r.status_code == 423 and r.json() == {"error": "pin_bloqueado", "retry_after": 600}
        now[0] += 599
        r = decide(c, tv["token"], rec["id"], "allow", PIN)
        assert r.status_code == 423 and r.json()["retry_after"] == 1
        now[0] += 2
        r = decide(c, tv["token"], rec["id"], "allow", PIN)
        assert r.status_code == 200


def test_tv_deny_never_needs_pin_even_when_locked(env):
    save_pin(env.cfg.pin_path, PIN)
    with env.client() as c:
        tv = env.pair(c, "tv")
        rec, corr = waiting_request(env, c)
        for _ in range(3):
            decide(c, tv["token"], rec["id"], "allow", "9999")
        assert decide(c, tv["token"], rec["id"], "allow", PIN).status_code == 423
        r = decide(c, tv["token"], rec["id"], "deny")
        assert r.status_code == 200 and r.json()["behavior"] == "deny"
        assert poll(c, corr) == {"decision": "deny", "by": "tv", "answers": None, "wait_s": 110, "closed": False}
        assert env.store.get_request(rec["id"])["resolution"] == "denegada_en_tv"


def test_tv_deny_without_pin_configured(env):
    with env.client() as c:
        tv = env.pair(c, "tv")
        rec, _ = waiting_request(env, c)
        assert decide(c, tv["token"], rec["id"], "deny").status_code == 200


# ---------------------------------------------------------------- reglas de estado
def test_first_decision_wins(env):
    with env.client() as c:
        phone = env.pair(c, "phone")
        tv = env.pair(c, "tv")
        rec, corr = waiting_request(env, c)
        assert decide(c, phone["token"], rec["id"], "allow").status_code == 200
        r = decide(c, tv["token"], rec["id"], "deny")
        assert r.status_code == 409 and r.json() == {"error": "no_esperando"}
        assert decide(c, phone["token"], rec["id"], "deny").status_code == 409
        assert poll(c, corr)["decision"] == "allow"


def test_claim_is_atomic_in_store(env):
    with env.client() as c:
        rec, _ = waiting_request(env, c)
    assert env.store.claim_decision(rec["id"], "allow", "phone", "aprobada_en_celular") is not None
    assert env.store.claim_decision(rec["id"], "deny", "tv", "denegada_en_tv") is None


def test_409_when_not_waiting(env):
    with env.client() as c:
        phone = env.pair(c, "phone")
        env.hook(c, perm(None))  # PermissionRequest sin espera (p. ej. hook asincrono antiguo)
        rec = env.store.list_requests("open")[0]
        assert rec["awaiting_decision"] is False
        assert decide(c, phone["token"], rec["id"], "allow").status_code == 409
        env.hook(c, {"hook_event_name": "Notification", "session_id": "s9", "notification_type": "idle_prompt"})
        idle = [r for r in env.store.list_requests("open") if r["type"] == "idle"][0]
        assert decide(c, phone["token"], idle["id"], "allow").json() == {"error": "no_esperando"}
        assert decide(c, phone["token"], "req_noexiste", "allow").status_code == 404


def test_409_after_expire_and_expire_reports_existing_decision(env):
    with env.client() as c:
        phone = env.pair(c, "phone")
        rec, corr = waiting_request(env, c)
        r = c.post(f"/v1/admin/decisions/{corr}/expire", headers=LOCAL)
        assert r.json() == {"decision": None, "by": None, "answers": None, "wait_s": 110, "closed": True}
        assert decide(c, phone["token"], rec["id"], "allow").status_code == 409
        upd = env.store.get_request(rec["id"])
        assert upd["awaiting_decision"] is False and upd["status"] == "pending"  # sigue en la terminal
        rec2, corr2 = waiting_request(env, c, session="s2")
        decide(c, phone["token"], rec2["id"], "deny")
        r = c.post(f"/v1/admin/decisions/{corr2}/expire", headers=LOCAL)
        assert r.json()["decision"] == "deny"  # la decision llego justo antes: se respeta


def test_resolved_in_pc_closes_wait(env):
    with env.client() as c:
        phone = env.pair(c, "phone")
        rec, corr = waiting_request(env, c)
        env.hook(c, {"hook_event_name": "UserPromptSubmit", "session_id": "s1"})
        assert poll(c, corr)["closed"] is True
        assert decide(c, phone["token"], rec["id"], "allow").status_code == 409


def test_parallel_tool_does_not_resolve_waiting_permission(env):
    with env.client() as c:
        rec, corr = waiting_request(env, c)
        env.hook(c, {"hook_event_name": "PostToolUse", "session_id": "s1", "tool_name": "Read",
                     "tool_input": {"file_path": "a.txt"}})
        assert env.store.get_request(rec["id"])["awaiting_decision"] is True
        env.hook(c, {"hook_event_name": "PostToolUse", "session_id": "s1", "tool_name": "Bash",
                     "tool_input": {"command": "git push origin main"}})
        upd = env.store.get_request(rec["id"])
        assert upd["status"] == "resolved" and upd["awaiting_decision"] is False


def test_two_waiting_permissions_do_not_merge(env):
    with env.client() as c:
        a, _ = waiting_request(env, c, command="uno")
        b, _ = waiting_request(env, c, command="dos")
    assert a["id"] != b["id"]
    assert env.store.get_request(a["id"])["detail"]["summary"] == "uno"


def test_notification_then_permission_request_merge_keeps_wait(env):
    with env.client() as c:
        env.hook(c, {"hook_event_name": "Notification", "session_id": "s1", "notification_type": "permission_prompt",
                     "message": "Claude needs your permission"})
        rec, corr = waiting_request(env, c)
    assert len(env.store.list_requests("open")) == 1
    assert rec["detail"]["tool"] == "Bash"


def test_permission_prompt_after_seen_waiting_request_does_not_duplicate(env):
    """Bug real: la TV marco 'vista' la solicitud y el permission_prompt posterior creo un duplicado."""
    with env.client() as c:
        tv = env.pair(c, "tv")
        rec, corr = waiting_request(env, c)
        assert c.post(f"/v1/requests/{rec['id']}/seen", headers=auth(tv["token"])).status_code == 200
        env.hook(c, {"hook_event_name": "Notification", "session_id": "s1", "notification_type": "permission_prompt",
                     "message": "Claude needs your permission to use Bash"})
        # Incluso fuera de la ventana de 15 s, mientras el hook espera
        env.hook(c, {"hook_event_name": "Notification", "session_id": "s1", "notification_type": "permission_prompt",
                     "message": "Claude needs your permission to use Bash", "_claudetv_ts": rec["event_ts"] + 60})
    assert len(env.store.list_requests("open")) == 1


def test_restart_clears_stale_waits(env):
    with env.client() as c:
        rec, corr = waiting_request(env, c)
    store2 = Store(env.cfg.db_path)
    try:
        create_app(env.cfg, store2, SECRET)
        assert store2.get_request(rec["id"])["awaiting_decision"] is False
    finally:
        store2.close()


def test_decision_body_validation_and_auth(env):
    with env.client() as c:
        phone = env.pair(c, "phone")
        rec, _ = waiting_request(env, c)
        r = c.post(f"/v1/requests/{rec['id']}/decision", json={"behavior": "always"}, headers=auth(phone["token"]))
        assert r.status_code == 422
        r = c.post(f"/v1/requests/{rec['id']}/decision", json={"behavior": "allow"})
        assert r.status_code == 401
        assert env.store.get_request(rec["id"])["awaiting_decision"] is True


def test_decision_rate_limit(make_env):
    env = make_env(decision_rate_per_sec=0.001, decision_rate_burst=2)
    with env.client() as c:
        phone = env.pair(c, "phone")
        codes = [decide(c, phone["token"], "req_x", "deny").status_code for _ in range(3)]
    assert codes == [404, 404, 429]


def test_audit_log_has_no_command_or_pin(env, caplog):
    save_pin(env.cfg.pin_path, PIN)
    secret_cmd = "curl https://ejemplo.invalid/rutasecreta"
    with caplog.at_level(logging.INFO, logger="couchcode.audit"):
        with env.client() as c:
            tv = env.pair(c, "tv")
            rec, _ = waiting_request(env, c, command=secret_cmd)
            decide(c, tv["token"], rec["id"], "allow", "7777")
            decide(c, tv["token"], rec["id"], "allow", PIN)
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "resultado=pin_incorrecto" in text and "resultado=decidida" in text
    assert "herramienta=Bash" in text and rec["id"] in text
    assert "rutasecreta" not in text and PIN not in text and "7777" not in text


# ---------------------------------------------------------------- payloads
def test_detail_in_payloads(env):
    long_cmd = "echo " + "x" * 1200
    with env.client() as c:
        phone = env.pair(c, "phone")
        with c.websocket_connect("ws://127.0.0.1:8765/v1/ws") as ws:
            ws.send_json({"type": "auth", "token": phone["token"]})
            ws.receive_json()
            rec, corr = waiting_request(env, c, command=long_cmd)
            ev = ws.receive_json()["request"]
        assert ev["awaiting_decision"] is True
        assert ev["detail"]["tool"] == "Bash" and ev["detail"]["description"] == "Sube la rama"
        assert len(ev["detail"]["summary"]) == 500
        lst = c.get("/v1/requests", headers=auth(phone["token"])).json()["requests"][0]
        assert lst["awaiting_decision"] is True and len(lst["detail"]["summary"]) == 500
        full = c.get(f"/v1/requests/{rec['id']}", headers=auth(phone["token"])).json()
        assert len(full["detail"]["summary"]) == 1000 and full["detail"]["summary"].startswith("echo xxx")
        for obj in (ev, lst, full):
            assert "corr" not in obj and "decision" not in obj and corr not in json.dumps(obj)


def test_summary_is_sanitized(env):
    with env.client() as c:
        rec, _ = waiting_request(env, c, command="export TOKEN=abcdefghijklmnop‮ && ls")
    s = rec["detail"]["summary"]
    assert "abcdefghijklmnop" not in s and "[REDACTED]" in s and "‮" not in s


# ---------------------------------------------------------------- admin
def test_admin_decision_endpoints_are_local_only(env):
    corr = new_corr()
    with env.client(ip="192.168.1.60") as c:
        assert c.get(f"/v1/admin/decisions/{corr}", headers=LOCAL).status_code == 403
        assert c.post(f"/v1/admin/decisions/{corr}/expire", headers=LOCAL).status_code == 403
    with env.client() as c:
        assert c.get(f"/v1/admin/decisions/{corr}").status_code == 401
        assert c.get("/v1/admin/decisions/corta", headers=LOCAL).status_code == 400
        assert poll(c, corr) == {"decision": None, "by": None, "answers": None, "wait_s": 110, "closed": True}  # desconocida


def test_long_poll_returns_on_timeout(env):
    import time
    with env.client() as c:
        _, corr = waiting_request(env, c)
        t0 = time.monotonic()
        assert poll(c, corr, timeout=1)["decision"] is None
        assert 0.9 <= time.monotonic() - t0 < 5


# ---------------------------------------------------------------- PIN y CLI
def test_pin_hash_never_contains_pin(tmp_path):
    path = tmp_path / "approval_pin.json"
    save_pin(path, PIN)
    raw = path.read_text(encoding="utf-8")
    assert PIN not in raw
    rec = load_pin(path)
    assert rec["algo"] == "pbkdf2_sha256" and rec["iterations"] >= 200_000 and len(bytes.fromhex(rec["salt"])) >= 16
    assert verify_pin(rec, PIN) and not verify_pin(rec, "2411") and not verify_pin(rec, None)
    assert hash_pin(PIN)["salt"] != rec["salt"]  # sal aleatoria


@pytest.mark.parametrize("bad", ["123", "123456789", "12a4", "", " 7391x"])
def test_pin_format(bad):
    with pytest.raises(PinError):
        hash_pin(bad)


def test_set_pin_cli_argument_and_stdin(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("COUCHCODE_HOME", str(tmp_path / "cli"))
    assert cli.main(["set-pin", PIN]) == 0
    out = capsys.readouterr()
    path = tmp_path / "cli" / "approval_pin.json"
    assert PIN not in path.read_text(encoding="utf-8") and PIN not in out.out + out.err
    assert verify_pin(load_pin(path), PIN)
    monkeypatch.setattr("sys.stdin", io.StringIO("135790\n"))
    assert cli.main(["set-pin"]) == 0
    assert verify_pin(load_pin(path), "135790") and not verify_pin(load_pin(path), PIN)
    assert cli.main(["set-pin", "12"]) == 2
    assert verify_pin(load_pin(path), "135790")  # un PIN invalido no cambia nada
    assert "135790" not in capsys.readouterr().out
