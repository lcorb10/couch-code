"""Preguntas (AskUserQuestion) y planes (ExitPlanMode) respondidos desde la TV (D18)."""

import json
import logging
import secrets

import pytest

from couchcode_hub.approval import save_pin
from couchcode_hub.config import SECRET_HEADER
from couchcode_hub.intake import AnswerError, question_detail, validate_answers
from conftest import SECRET, auth

PIN = "7391"
LOCAL = {SECRET_HEADER: SECRET}

QUESTIONS = [
    {"question": "¿Que base de datos usamos?", "header": "Base",
     "multiSelect": False,
     "options": [{"label": "PostgreSQL", "description": "Relacional"},
                 {"label": "SQLite", "description": "Archivo local"}]},
    {"question": "¿Que pruebas anado?", "header": "Pruebas", "multiSelect": True,
     "options": [{"label": "Unitarias", "description": ""}, {"label": "E2E", "description": "Con navegador"},
                 {"label": "Carga", "description": "k6"}]},
]
PLAN = "# Plan\n\n1. Crear la tabla\n2. Migrar datos\n" + "- paso extra\n" * 900
PLAN_PATH = r"C:\Users\usuario\.claude\plans\plan-secreto.md"


def new_corr():
    return secrets.token_urlsafe(24)


def ask(corr=None, session="s1", questions=None, **extra):
    p = {"hook_event_name": "PermissionRequest", "session_id": session, "cwd": r"C:\x\proyecto",
         "tool_name": "AskUserQuestion", "tool_input": {"questions": questions or QUESTIONS},
         "tool_use_id": "toolu_ask1", **extra}
    if corr:
        p.update(_claudetv_corr=corr, _claudetv_wait=True)
    return p


def plan(corr=None, session="s1", text=PLAN):
    p = {"hook_event_name": "PermissionRequest", "session_id": session, "cwd": r"C:\x\proyecto",
         "tool_name": "ExitPlanMode", "tool_input": {"plan": text, "planFilePath": PLAN_PATH},
         "tool_use_id": "toolu_plan1"}
    if corr:
        p.update(_claudetv_corr=corr, _claudetv_wait=True)
    return p


def bash(corr):
    return {"hook_event_name": "PermissionRequest", "session_id": "s1", "cwd": r"C:\x\proyecto",
            "tool_name": "Bash", "tool_input": {"command": "git push"}, "_claudetv_corr": corr,
            "_claudetv_wait": True}


def create(env, c, payload):
    assert env.hook(c, payload).status_code == 204
    corr = payload.get("_claudetv_corr")
    # Sin espera (pregunta que no se puede responder en remoto) el corr no se guarda.
    return (corr and env.store.get_request_by_corr(corr)) or env.store.list_requests("open")[0], corr


def decide(c, token, req_id, body):
    return c.post(f"/v1/requests/{req_id}/decision", json=body, headers=auth(token))


def poll(c, corr):
    r = c.get(f"/v1/admin/decisions/{corr}?timeout=0", headers=LOCAL)
    assert r.status_code == 200
    return r.json()


GOOD = {"¿Que base de datos usamos?": "SQLite", "¿Que pruebas anado?": "Unitarias, E2E"}


# ---------------------------------------------------------------- registros
def test_question_record_shape(env):
    with env.client() as c:
        rec, _ = create(env, c, ask(new_corr()))
    assert rec["type"] == "question" and rec["title"] == "Claude te pregunta"
    assert rec["priority"] == "bloqueante" and rec["awaiting_decision"] is True
    assert rec["detail"] == {"tool": "AskUserQuestion", "questions": QUESTIONS}
    assert rec["message"].startswith("¿Que base de datos usamos?")


def test_question_sanitized_and_limited(env):
    qs = [{"question": "¿Seguimos?", "header": "H" * 200, "multiSelect": "si",
           "options": [{"label": f"op{i}‮" + "x" * 100, "description": "d" * 400} for i in range(12)]
           + ["no es un objeto"]}]
    detail, ok = question_detail({"questions": qs})
    assert ok is True  # el texto de la pregunta no cambio: se puede responder
    q = detail["questions"][0]
    assert len(q["options"]) == 8 and q["multiSelect"] is False and len(q["header"]) == 80
    assert all(len(o["label"]) == 80 and "‮" not in o["label"] and len(o["description"]) == 200
               for o in q["options"])
    long_q = [{"question": "p" * 400, "options": []}]
    detail, ok = question_detail({"questions": long_q})
    assert len(detail["questions"][0]["question"]) == 300 and ok is False


@pytest.mark.parametrize("questions", [
    [{"question": f"P{i}?", "options": [{"label": "A"}]} for i in range(5)],  # mas de 4
    [{"question": "Igual?", "options": []}, {"question": "Igual?", "options": []}],  # repetidas
    [{"question": "con\u200binvisible?", "options": []}],  # el texto cambia al limpiar
    [{"question": "token=abcdefghijklmnop", "options": []}],  # se enmascara: cambia
    [{"header": "sin pregunta"}],
])
def test_question_not_answerable_stays_in_terminal(env, questions):
    with env.client() as c:
        rec, corr = create(env, c, ask(new_corr(), questions=questions))
        assert rec["type"] == "question" and rec["awaiting_decision"] is False
        assert "terminal" in rec["message"]
        assert poll(c, corr)["closed"] is True  # el hook sale sin imprimir nada
        assert len(rec["detail"]["questions"]) <= 4


def test_plan_record_full_and_compact(env):
    with env.client() as c:
        tv = env.pair(c, "tv")
        with c.websocket_connect("ws://127.0.0.1:8765/v1/ws") as ws:
            ws.send_json({"type": "auth", "token": tv["token"]})
            ws.receive_json()
            rec, corr = create(env, c, plan(new_corr()))
            raw_ev = ws.receive_text()
        ev = json.loads(raw_ev)["request"]
        lst = c.get("/v1/requests", headers=auth(tv["token"])).json()["requests"][0]
        full = c.get(f"/v1/requests/{rec['id']}", headers=auth(tv["token"])).json()
    assert rec["type"] == "plan" and rec["title"] == "Claude quiere ejecutar un plan"
    assert rec["priority"] == "bloqueante" and rec["awaiting_decision"] is True
    assert full["detail"]["tool"] == "ExitPlanMode" and len(full["detail"]["plan"]) == 8000
    assert full["detail"]["plan"].startswith("# Plan\n\n1. Crear la tabla") and full["detail"]["plan"].endswith("…")
    for compact in (ev, lst):
        assert set(compact["detail"]) == {"tool", "plan_preview"}
        assert len(compact["detail"]["plan_preview"]) == 300 and compact["detail"]["plan_preview"].endswith("…")
        assert compact["detail"]["plan_preview"][:299] == PLAN[:299]
    assert len(raw_ev.encode()) < 1200  # el evento sigue siendo pequeno aunque el plan tenga 8000 caracteres
    for obj in (ev, lst, full, rec["message"]):
        dump = json.dumps(obj, ensure_ascii=False)
        assert "planFilePath" not in dump and "plan-secreto" not in dump and "usuario" not in dump
        assert corr not in dump


def test_short_plan_preview_is_whole_plan(env):
    with env.client() as c:
        tv = env.pair(c, "tv")
        rec, _ = create(env, c, plan(new_corr(), text="Solo un paso"))
        lst = c.get("/v1/requests", headers=auth(tv["token"])).json()["requests"][0]
    assert lst["detail"] == {"tool": "ExitPlanMode", "plan_preview": "Solo un paso"}


def test_question_compact_payload_has_full_questions(env):
    with env.client() as c:
        tv = env.pair(c, "tv")
        with c.websocket_connect("ws://127.0.0.1:8765/v1/ws") as ws:
            ws.send_json({"type": "auth", "token": tv["token"]})
            ws.receive_json()
            rec, _ = create(env, c, ask(new_corr()))
            raw_ev = ws.receive_text()
        lst = c.get("/v1/requests", headers=auth(tv["token"])).json()["requests"][0]
    ev = json.loads(raw_ev)["request"]
    assert ev["detail"] == lst["detail"] == {"tool": "AskUserQuestion", "questions": QUESTIONS}
    assert ev["awaiting_decision"] is True and len(raw_ev.encode()) < 1500


def test_max_question_payload_size(env):
    qs = [{"question": f"{i}" + "q" * 299, "header": "h" * 80, "multiSelect": True,
           "options": [{"label": f"{j}" + "l" * 79, "description": "d" * 200} for j in range(8)]} for i in range(4)]
    with env.client() as c:
        tv = env.pair(c, "tv")
        rec, _ = create(env, c, ask(new_corr(), questions=qs))
        lst = c.get("/v1/requests", headers=auth(tv["token"])).json()["requests"][0]
    assert rec["awaiting_decision"] is True
    assert len(json.dumps(lst["detail"], ensure_ascii=False).encode()) < 12_000  # cota: 4 x (300 + 8 x 280)


# ---------------------------------------------------------------- responder preguntas
def test_question_answer_without_pin(env):
    save_pin(env.cfg.pin_path, PIN)
    with env.client() as c:
        tv = env.pair(c, "tv")
        rec, corr = create(env, c, ask(new_corr()))
        r = decide(c, tv["token"], rec["id"], {"behavior": "allow", "answers": GOOD})
        assert r.status_code == 200 and r.json() == {"status": "decidida", "behavior": "allow"}
        assert poll(c, corr) == {"decision": "allow", "by": "tv", "answers": GOOD, "wait_s": 110, "closed": False}
        full = c.get(f"/v1/requests/{rec['id']}", headers=auth(tv["token"])).json()
    assert full["status"] == "resolved" and full["resolution"] == "respondida_en_tv"
    assert "answers" not in full  # las respuestas solo van al hook
    assert env.hub.pin_guard.failures == 0


def test_question_answer_works_during_pin_lockout(env):
    save_pin(env.cfg.pin_path, PIN)
    with env.client() as c:
        tv = env.pair(c, "tv")
        perm, _ = create(env, c, bash(new_corr()))
        for _ in range(3):
            c.post(f"/v1/requests/{perm['id']}/decision", json={"behavior": "allow", "pin": "0000"},
                   headers=auth(tv["token"]))
        assert env.hub.pin_guard.retry_after() > 0
        rec, corr = create(env, c, ask(new_corr(), session="s2"))
        assert decide(c, tv["token"], rec["id"], {"behavior": "allow", "answers": GOOD}).status_code == 200


@pytest.mark.parametrize("answers,valid", [
    ({"¿Que base de datos usamos?": "PostgreSQL", "¿Que pruebas anado?": "Carga"}, True),
    ({"¿Que base de datos usamos?": "PostgreSQL", "¿Que pruebas anado?": "Unitarias, E2E, Carga"}, True),
    ({"¿Que base de datos usamos?": "MongoDB, por favor", "¿Que pruebas anado?": "Ninguna por ahora"}, True),
    ({"¿Que base de datos usamos?": "x" * 500, "¿Que pruebas anado?": "E2E"}, True),
    ({"¿Que base de datos usamos?": "SQLite"}, False),  # falta una
    ({**GOOD, "¿Otra?": "si"}, False),  # sobra una
    ({"¿que base de datos usamos?": "SQLite", "¿Que pruebas anado?": "E2E"}, False),  # clave distinta
    ({"¿Que base de datos usamos?": 3, "¿Que pruebas anado?": "E2E"}, False),
    ({"¿Que base de datos usamos?": "", "¿Que pruebas anado?": "E2E"}, False),
    ({"¿Que base de datos usamos?": "   ", "¿Que pruebas anado?": "E2E"}, False),
    ({"¿Que base de datos usamos?": "hola\x07", "¿Que pruebas anado?": "E2E"}, False),
    ({"¿Que base de datos usamos?": "linea\nnueva", "¿Que pruebas anado?": "E2E"}, False),
    ({"¿Que base de datos usamos?": "x" * 501, "¿Que pruebas anado?": "E2E"}, False),
    ({}, False),
    (["SQLite"], False),
    (None, False),
])
def test_question_answer_validation(env, answers, valid):
    with env.client() as c:
        tv = env.pair(c, "tv")
        rec, corr = create(env, c, ask(new_corr()))
        body = {"behavior": "allow"} if answers is None else {"behavior": "allow", "answers": answers}
        r = decide(c, tv["token"], rec["id"], body)
        if valid:
            assert r.status_code == 200, r.text
            assert poll(c, corr)["answers"] == answers
        else:
            assert r.status_code == 422 and r.json()["error"] == "respuesta_invalida"
            assert isinstance(r.json()["detalle"], str) and r.json()["detalle"]
            assert env.store.get_request(rec["id"])["awaiting_decision"] is True  # sigue esperando


def test_free_text_is_cleaned_and_audited_by_length_only(env, caplog):
    secret_text = "usa la rama experimental-zeta"
    answers = {"¿Que base de datos usamos?": secret_text, "¿Que pruebas anado?": "E2E"}
    with caplog.at_level(logging.INFO, logger="couchcode.audit"):
        with env.client() as c:
            tv = env.pair(c, "tv")
            rec, corr = create(env, c, ask(new_corr()))
            assert decide(c, tv["token"], rec["id"], {"behavior": "allow", "answers": answers}).status_code == 200
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert f"respuestas=libre:{len(secret_text)},opcion" in text and "herramienta=AskUserQuestion" in text
    assert "experimental-zeta" not in text and "E2E" not in text


def test_validate_answers_redacts_free_text():
    detail, _ = question_detail({"questions": QUESTIONS[:1]})
    out, kinds = validate_answers(detail, {"¿Que base de datos usamos?": "password=hunter22 y SQLite"})
    assert out["¿Que base de datos usamos?"] == "password=[REDACTED] y SQLite" and kinds == ["libre:28"]
    with pytest.raises(AnswerError):
        validate_answers(detail, {"¿Que base de datos usamos?": "\u202eSQLite"})


def test_question_deny_without_pin(env):
    save_pin(env.cfg.pin_path, PIN)
    with env.client() as c:
        tv = env.pair(c, "tv")
        rec, corr = create(env, c, ask(new_corr()))
        assert decide(c, tv["token"], rec["id"], {"behavior": "deny"}).status_code == 200
        assert poll(c, corr) == {"decision": "deny", "by": "tv", "answers": None, "wait_s": 110, "closed": False}
    assert env.store.get_request(rec["id"])["resolution"] == "denegada_en_tv"


def test_question_first_decision_wins(env):
    with env.client() as c:
        tv = env.pair(c, "tv")
        rec, corr = create(env, c, ask(new_corr()))
        assert decide(c, tv["token"], rec["id"], {"behavior": "allow", "answers": GOOD}).status_code == 200
        r = decide(c, tv["token"], rec["id"], {"behavior": "allow", "answers": GOOD})
        assert r.status_code == 409 and r.json() == {"error": "no_esperando"}


def test_answers_ignored_for_permission(env):
    with env.client() as c:
        phone = env.pair(c, "phone")
        rec, corr = create(env, c, bash(new_corr()))
        assert decide(c, phone["token"], rec["id"], {"behavior": "allow", "answers": GOOD}).status_code == 200
        assert poll(c, corr)["answers"] is None


# ---------------------------------------------------------------- planes
def test_plan_allow_requires_pin(env):
    with env.client() as c:
        tv = env.pair(c, "tv")
        rec, corr = create(env, c, plan(new_corr()))
        r = decide(c, tv["token"], rec["id"], {"behavior": "allow", "pin": PIN})
        assert r.status_code == 403 and r.json() == {"error": "pin_no_configurado"}
        save_pin(env.cfg.pin_path, PIN)
        r = decide(c, tv["token"], rec["id"], {"behavior": "allow"})
        assert r.status_code == 403 and r.json() == {"error": "pin_requerido"}
        r = decide(c, tv["token"], rec["id"], {"behavior": "allow", "pin": "1111"})
        assert r.status_code == 403 and r.json() == {"error": "pin_incorrecto", "remaining": 2}
        r = decide(c, tv["token"], rec["id"], {"behavior": "allow", "pin": PIN})
        assert r.status_code == 200
        assert poll(c, corr) == {"decision": "allow", "by": "tv", "answers": None, "wait_s": 110, "closed": False}
    assert env.store.get_request(rec["id"])["resolution"] == "plan_aprobado_en_tv"


def test_plan_deny_without_pin(env):
    with env.client() as c:
        tv = env.pair(c, "tv")
        rec, corr = create(env, c, plan(new_corr()))
        assert decide(c, tv["token"], rec["id"], {"behavior": "deny"}).status_code == 200
        assert poll(c, corr)["decision"] == "deny"
    assert env.store.get_request(rec["id"])["resolution"] == "plan_rechazado_en_tv"


def test_plan_lockout_shared_with_permissions(env):
    save_pin(env.cfg.pin_path, PIN)
    now = [1000.0]
    env.hub.pin_guard.clock = lambda: now[0]
    with env.client() as c:
        tv = env.pair(c, "tv")
        p1, _ = create(env, c, plan(new_corr()))
        perm, _ = create(env, c, bash(new_corr()))
        # 2 fallos en el plan + 1 en el permiso = bloqueo para los dos
        decide(c, tv["token"], p1["id"], {"behavior": "allow", "pin": "0000"})
        decide(c, tv["token"], p1["id"], {"behavior": "allow", "pin": "0001"})
        r = decide(c, tv["token"], perm["id"], {"behavior": "allow", "pin": "0002"})
        assert r.json() == {"error": "pin_incorrecto", "remaining": 0}
        r = decide(c, tv["token"], p1["id"], {"behavior": "allow", "pin": PIN})
        assert r.status_code == 423 and r.json()["error"] == "pin_bloqueado"
        assert decide(c, tv["token"], p1["id"], {"behavior": "deny"}).status_code == 200  # denegar sigue libre
        now[0] += 601
        assert decide(c, tv["token"], perm["id"], {"behavior": "allow", "pin": PIN}).status_code == 200


def test_plan_and_question_from_phone(env):
    with env.client() as c:
        phone = env.pair(c, "phone")
        p1, _ = create(env, c, plan(new_corr()))
        q1, _ = create(env, c, ask(new_corr(), session="s2"))
        assert decide(c, phone["token"], p1["id"], {"behavior": "allow"}).status_code == 200
        assert decide(c, phone["token"], q1["id"], {"behavior": "allow", "answers": GOOD}).status_code == 200
    assert env.store.get_request(p1["id"])["resolution"] == "plan_aprobado_en_celular"
    assert env.store.get_request(q1["id"])["resolution"] == "respondida_en_celular"


def test_phone_disabled_by_default_for_questions(make_env):
    env = make_env(phone_devices_enabled=False)
    with env.client() as c:
        dev, token = env.store.add_device("viejo", "phone")
        rec, _ = create(env, c, ask(new_corr()))
        assert decide(c, token, rec["id"], {"behavior": "allow", "answers": GOOD}).status_code == 401


# ---------------------------------------------------------------- ciclo de vida
def test_post_tool_use_of_same_tool_resolves_question(env):
    with env.client() as c:
        rec, corr = create(env, c, ask(new_corr()))
        env.hook(c, {"hook_event_name": "PostToolUse", "session_id": "s1", "tool_name": "Read",
                     "tool_input": {"file_path": "a.txt"}})
        assert env.store.get_request(rec["id"])["awaiting_decision"] is True
        env.hook(c, {"hook_event_name": "PostToolUse", "session_id": "s1", "tool_name": "AskUserQuestion",
                     "tool_input": {"questions": QUESTIONS, "answers": GOOD}})
        upd = env.store.get_request(rec["id"])
        assert upd["status"] == "resolved" and upd["resolution"] == "atendida_en_pc"
        assert poll(c, corr)["closed"] is True


def test_permission_prompt_does_not_duplicate_waiting_question(env):
    with env.client() as c:
        rec, _ = create(env, c, ask(new_corr()))
        env.hook(c, {"hook_event_name": "Notification", "session_id": "s1", "notification_type": "permission_prompt",
                     "message": "Claude needs your permission to use AskUserQuestion", "_claudetv_ts": rec["event_ts"] + 60})
    assert [r["id"] for r in env.store.list_requests("open")] == [rec["id"]]


def test_notification_then_plan_merges_into_plan(env):
    with env.client() as c:
        env.hook(c, {"hook_event_name": "Notification", "session_id": "s1", "notification_type": "permission_prompt",
                     "message": "Claude needs your permission"})
        rec, corr = create(env, c, plan(new_corr()))
    opened = env.store.list_requests("open")
    assert len(opened) == 1 and opened[0]["type"] == "plan" and opened[0]["awaiting_decision"] is True
    assert opened[0]["title"] == "Claude quiere ejecutar un plan"


def test_expire_closes_question(env):
    with env.client() as c:
        tv = env.pair(c, "tv")
        rec, corr = create(env, c, ask(new_corr()))
        r = c.post(f"/v1/admin/decisions/{corr}/expire", headers=LOCAL)
        assert r.json()["closed"] is True and r.json()["answers"] is None
        assert decide(c, tv["token"], rec["id"], {"behavior": "allow", "answers": GOOD}).status_code == 409
