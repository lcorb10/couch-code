import json
import time

from couchcode_hub.config import SECRET_HEADER
from conftest import SECRET, auth


def notif(ntype, session="sess-1", **extra):
    return {"hook_event_name": "Notification", "session_id": session, "cwd": r"C:\Users\x\proyectos\mi-app",
            "notification_type": ntype, "message": f"msg {ntype}", **extra}


def open_requests(env):
    return env.store.list_requests("open")


# ---------------------------------------------------------------- acceso
def test_hook_from_lan_ip_rejected(env):
    with env.client(ip="192.168.1.60") as c:
        r = env.hook(c, notif("idle_prompt"))
        assert r.status_code == 403
    assert open_requests(env) == []


def test_hook_without_or_wrong_secret_rejected(env):
    with env.client() as c:
        assert c.post("/v1/hooks/claude", json=notif("idle_prompt")).status_code == 401
        assert env.hook(c, notif("idle_prompt"), secret="otro").status_code == 401
    assert open_requests(env) == []


def test_hook_ipv6_loopback_accepted(env):
    with env.client(ip="::1") as c:
        assert env.hook(c, notif("idle_prompt")).status_code == 204


def test_hook_accepted_returns_204_without_body(env):
    with env.client() as c:
        r = env.hook(c, {"hook_event_name": "PermissionRequest", "session_id": "s", "cwd": "/home/u/p",
                         "tool_name": "Bash", "tool_input": {"command": "rm -rf build"}})
        assert r.status_code == 204
        assert r.content == b""  # nunca una decision de permisos


def test_hook_size_limit(env):
    big = notif("idle_prompt", message="x" * (256 * 1024))
    with env.client() as c:
        r = env.hook(c, big)
        assert r.status_code == 413
        ok = notif("idle_prompt", message="x" * (200 * 1024))
        assert env.hook(c, ok).status_code == 204
    # el mensaje guardado queda truncado
    assert len(open_requests(env)[0]["message"]) <= env.cfg.message_max_chars


def test_hook_invalid_json_and_missing_event(env):
    with env.client() as c:
        h = {SECRET_HEADER: SECRET, "Content-Type": "application/json"}
        assert c.post("/v1/hooks/claude", content=b"{no json", headers=h).status_code == 400
        assert c.post("/v1/hooks/claude", content=b"[1,2]", headers=h).status_code == 400
        assert env.hook(c, {"session_id": "x"}).status_code == 400


def test_hook_unknown_event_ignored(env):
    with env.client() as c:
        assert env.hook(c, {"hook_event_name": "PreCompact", "session_id": "x"}).status_code == 204
    assert open_requests(env) == []


def test_hook_rate_limit(make_env):
    env = make_env(hook_rate_per_sec=0.001, hook_rate_burst=3)
    with env.client() as c:
        codes = [env.hook(c, notif("agent_completed")).status_code for _ in range(5)]
    assert codes == [204, 204, 204, 429, 429]


# ---------------------------------------------------------------- prioridad
def test_priority_classification(env):
    cases = {
        "permission_prompt": "bloqueante",
        "elicitation_dialog": "bloqueante",
        "idle_prompt": "requiere_atencion",
        "agent_completed": "informativa",
        "auth_success": "informativa",
    }
    with env.client() as c:
        for i, (ntype, _) in enumerate(cases.items()):
            env.hook(c, notif(ntype, session=f"s{i}"))
        env.hook(c, {"hook_event_name": "Stop", "session_id": "s-stop", "last_assistant_message": "listo"})
    got = {r["session_id"]: r["priority"] for r in open_requests(env)}
    for i, (ntype, prio) in enumerate(cases.items()):
        assert got[f"s{i}"] == prio, ntype
    assert got["s-stop"] == "informativa"


def test_permission_request_is_bloqueante_and_shows_tool(env):
    with env.client() as c:
        env.hook(c, {"hook_event_name": "PermissionRequest", "session_id": "s", "cwd": "C:\\a\\b\\proj",
                     "tool_name": "Bash", "tool_input": {"command": "git push --force"}})
    [r] = open_requests(env)
    assert r["priority"] == "bloqueante" and r["type"] == "permission"
    assert "git push --force" in r["message"]
    assert "terminal del PC" in r["message"]
    assert r["project"] == "proj"


def test_priority_policy_configurable(make_env):
    env = make_env()
    env.cfg.priority_policy["notification"]["idle_prompt"] = "bloqueante"
    with env.client() as c:
        env.hook(c, notif("idle_prompt"))
    assert open_requests(env)[0]["priority"] == "bloqueante"


def test_permission_notification_dedup(env):
    with env.client() as c:
        env.hook(c, {"hook_event_name": "PermissionRequest", "session_id": "s", "tool_name": "Write",
                     "tool_input": {"file_path": "C:\\p\\a.py"}})
        env.hook(c, notif("permission_prompt", session="s"))
    assert len(open_requests(env)) == 1


def test_project_never_full_path_and_secrets_redacted(env):
    with env.client() as c:
        env.hook(c, notif("idle_prompt", message="usa la clave sk-ant-api03-ABCDEFGHIJKLMNOP y password=hunter2"))
    [r] = open_requests(env)
    assert r["project"] == "mi-app"
    assert "ABCDEFGHIJ" not in r["message"] and "hunter2" not in r["message"]
    assert "[REDACTED]" in r["message"]


def test_invisible_and_control_chars_removed(env):
    with env.client() as c:
        env.hook(c, notif("idle_prompt", message="hola‮oculto​\x07fin"))
    assert open_requests(env)[0]["message"] == "holaocultofin"


# ---------------------------------------------------------------- auto-resolucion
def test_autoresolve_on_post_tool_use(env):
    with env.client() as c:
        env.hook(c, {"hook_event_name": "PermissionRequest", "session_id": "A", "tool_name": "Bash",
                     "tool_input": {"command": "ls"}})
        env.hook(c, notif("idle_prompt", session="B"))
        time.sleep(0.01)
        env.hook(c, {"hook_event_name": "PostToolUse", "session_id": "A", "tool_name": "Bash"})
    reqs = {r["session_id"]: r for r in env.store.list_requests()}
    assert reqs["A"]["status"] == "resolved" and reqs["A"]["resolution"] == "atendida_en_pc"
    assert reqs["B"]["status"] == "pending"  # otra sesion no se toca


def test_autoresolve_on_user_prompt_and_stop(env):
    with env.client() as c:
        env.hook(c, notif("idle_prompt", session="A"))
        time.sleep(0.01)
        env.hook(c, {"hook_event_name": "UserPromptSubmit", "session_id": "A", "prompt": "sigue"})
        assert open_requests(env) == []
        env.hook(c, notif("permission_prompt", session="A"))
        time.sleep(0.01)
        env.hook(c, {"hook_event_name": "Stop", "session_id": "A", "last_assistant_message": "hecho"})
    opened = open_requests(env)
    assert [r["type"] for r in opened] == ["stop"]  # solo queda el aviso informativo del Stop


def test_autoresolve_seen_and_postponed_too(env):
    with env.client() as c:
        dev = env.pair(c)
        env.hook(c, notif("idle_prompt", session="A"))
        env.hook(c, notif("agent_needs_input", session="A"))
        a, b = env.store.list_requests("open")
        c.post(f"/v1/requests/{a['id']}/seen", headers=auth(dev["token"]))
        c.post(f"/v1/requests/{b['id']}/postpone", headers=auth(dev["token"]), json={"minutes": 5})
        time.sleep(0.01)
        env.hook(c, {"hook_event_name": "UserPromptSubmit", "session_id": "A"})
    assert open_requests(env) == []


def test_autoresolve_respects_event_order(env):
    """Un PostToolUse asincrono que llega tarde no resuelve un aviso posterior."""
    now = time.time()
    with env.client() as c:
        env.hook(c, {**notif("permission_prompt", session="A"), "_claudetv_ts": now})
        env.hook(c, {"hook_event_name": "PostToolUse", "session_id": "A", "_claudetv_ts": now - 2})
    assert len(open_requests(env)) == 1


def test_session_end_resolves(env):
    with env.client() as c:
        env.hook(c, {"hook_event_name": "SessionStart", "session_id": "A", "cwd": "/x/proj", "source": "startup"})
        env.hook(c, notif("idle_prompt", session="A"))
        time.sleep(0.01)
        env.hook(c, {"hook_event_name": "SessionEnd", "session_id": "A", "reason": "prompt_input_exit"})
    [r] = env.store.list_requests()
    assert r["status"] == "resolved" and r["resolution"] == "sesion_terminada"


# ---------------------------------------------------------------- estados desde dispositivos
def test_device_seen_postpone_and_conflict(env):
    with env.client() as c:
        dev = env.pair(c)
        h = auth(dev["token"])
        env.hook(c, notif("idle_prompt"))
        rid = c.get("/v1/requests", headers=h).json()["requests"][0]["id"]
        r = c.post(f"/v1/requests/{rid}/seen", headers=h)
        assert r.status_code == 200 and r.json()["status"] == "seen"
        r = c.post(f"/v1/requests/{rid}/postpone", headers=h, json={"minutes": 30})
        body = r.json()
        assert body["status"] == "postponed" and body["postponed_until"] > time.time() + 29 * 60
        assert c.post(f"/v1/requests/{rid}/postpone", headers=h, json={"minutes": 99999}).status_code == 422
        assert c.post("/v1/requests/req_nope/seen", headers=h).status_code == 404
        time.sleep(0.01)
        env.hook(c, {"hook_event_name": "UserPromptSubmit", "session_id": "sess-1"})
        assert c.post(f"/v1/requests/{rid}/seen", headers=h).status_code == 409


def test_postponed_returns_to_pending(env):
    with env.client() as c:
        env.hook(c, notif("idle_prompt"))
    [r] = open_requests(env)
    env.store.update_request(r["id"], status="postponed", postponed_until=time.time() - 1)
    due = env.store.due_postponed(time.time())
    assert [d["id"] for d in due] == [r["id"]]


def test_api_body_limit(env):
    with env.client() as c:
        dev = env.pair(c)
        env.hook(c, notif("idle_prompt"))
        rid = open_requests(env)[0]["id"]
        big = json.dumps({"minutes": 5, "pad": "x" * 20000})
        r = c.post(f"/v1/requests/{rid}/postpone", headers={**auth(dev["token"]), "Content-Type": "application/json"},
                   content=big)
        assert r.status_code == 413
