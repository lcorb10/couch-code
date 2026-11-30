"""Script de hook con AskUserQuestion y ExitPlanMode contra un hub real (D18).

Comprueba el JSON EXACTO que imprime: el ``tool_input`` original se devuelve tal cual en
``updatedInput`` (en preguntas, mas ``answers``) y nunca hay ``updatedPermissions``.
"""

import importlib.util
import json

import pytest

from couchcode_hub.approval import save_pin
from test_hook_wait import SCRIPT, LiveHub, start_hook, wait_awaiting

QUESTIONS = [
    {"question": "¿Qué enfoque prefieres?", "header": "Enfoque", "multiSelect": False,
     "options": [{"label": "Rápido", "description": "Menos pruebas"},
                 {"label": "Robusto", "description": "Más pruebas"}]},
    {"question": "¿Qué plataformas?", "header": "Plataformas", "multiSelect": True,
     "options": [{"label": "Android TV", "description": ""}, {"label": "Web", "description": "Navegador"},
                 {"label": "iOS", "description": ""}]},
]
# Campo extra que el hub no conoce: el hook debe devolverlo intacto.
ASK_INPUT = {"questions": QUESTIONS, "metadata": {"source": "prueba", "n": [1, 2.5, None, True]}}
PLAN_INPUT = {"plan": "# Plan\n\n1. Paso uno\n2. Paso dos ✓", "planFilePath": r"C:\Users\x\.claude\plans\p.md"}


def payload(tool, tool_input, session="sess-int"):
    return {"hook_event_name": "PermissionRequest", "session_id": session, "cwd": "C:/x/demo",
            "tool_name": tool, "tool_input": tool_input,
            "permission_suggestions": [{"type": "setMode", "mode": "acceptEdits"}]}


def expected(updated):
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {
        "behavior": "allow", "updatedInput": updated}}}, separators=(",", ":"))


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("COUCHCODE_HOME", str(h))
    return h


def run_decision(home, tool, tool_input, body, pin=None, kind="tv"):
    with LiveHub(home, wait_s=20) as hub:
        if pin:
            save_pin(hub.cfg.pin_path, pin)
        p = start_hook(home, hub.url(), payload(tool, tool_input))
        try:
            rec = wait_awaiting(hub)
            status = decide_body(hub, hub.token(kind), rec["id"], body)
            out, _ = p.communicate(timeout=15)
        finally:
            if p.poll() is None:
                p.kill()
                p.communicate()
    return status, rec, p.returncode, out.decode("ascii")


def decide_body(hub, token, req_id, body):
    import urllib.request
    req = urllib.request.Request(f"{hub.url()}/v1/requests/{req_id}/decision", method="POST",
                                 data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=10) as r:
        return r.status




def test_ask_user_question_exact_output(home):
    answers = {"¿Qué enfoque prefieres?": "Robusto", "¿Qué plataformas?": "Android TV, Web"}
    status, rec, code, out = run_decision(home, "AskUserQuestion", ASK_INPUT,
                                          {"behavior": "allow", "answers": answers})
    assert status == 200 and code == 0
    assert rec["type"] == "question"
    assert out == expected({**ASK_INPUT, "answers": answers})  # cadena exacta (ASCII, separadores compactos)
    parsed = json.loads(out)
    decision = parsed["hookSpecificOutput"]["decision"]
    assert set(decision) == {"behavior", "updatedInput"}
    assert decision["updatedInput"]["questions"] == QUESTIONS  # preguntas originales sin tocar
    assert decision["updatedInput"]["metadata"] == ASK_INPUT["metadata"]
    assert decision["updatedInput"]["answers"] == answers
    assert "updatedPermissions" not in out


def test_ask_user_question_free_text_output(home):
    answers = {"¿Qué enfoque prefieres?": "Un término medio, con pruebas clave", "¿Qué plataformas?": "iOS"}
    status, _, code, out = run_decision(home, "AskUserQuestion", ASK_INPUT, {"behavior": "allow", "answers": answers})
    assert status == 200 and code == 0
    assert json.loads(out)["hookSpecificOutput"]["decision"]["updatedInput"]["answers"] == answers


def test_ask_user_question_deny_output(home):
    status, _, code, out = run_decision(home, "AskUserQuestion", ASK_INPUT, {"behavior": "deny"})
    assert status == 200 and code == 0
    assert out == ('{"hookSpecificOutput":{"hookEventName":"PermissionRequest","decision":'
                   '{"behavior":"deny","message":"Denegado desde TV en Couch Code"}}}')


def test_exit_plan_mode_exact_output_with_pin(home):
    status, rec, code, out = run_decision(home, "ExitPlanMode", PLAN_INPUT, {"behavior": "allow", "pin": "7391"},
                                          pin="7391")
    assert status == 200 and code == 0 and rec["type"] == "plan"
    assert out == expected(PLAN_INPUT)  # el tool_input original, sin cambios
    assert json.loads(out)["hookSpecificOutput"]["decision"]["updatedInput"] == PLAN_INPUT
    assert "planFilePath" not in json.dumps(rec["detail"])  # al hub/TV no le llega la ruta


def test_exit_plan_mode_deny_output(home):
    status, _, code, out = run_decision(home, "ExitPlanMode", PLAN_INPUT, {"behavior": "deny"})
    assert status == 200 and code == 0
    assert json.loads(out) == {"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {
        "behavior": "deny", "message": "Denegado desde TV en Couch Code"}}}


def test_unanswerable_question_hook_silent(home):
    many = {"questions": [{"question": f"P{i}?", "header": "h", "multiSelect": False,
                           "options": [{"label": "A", "description": ""}]} for i in range(5)]}
    with LiveHub(home, wait_s=20) as hub:
        p = start_hook(home, hub.url(), payload("AskUserQuestion", many))
        try:
            out, _ = p.communicate(timeout=15)  # el hub no deja esperar: sale enseguida y en silencio
        finally:
            if p.poll() is None:
                p.kill()
        assert out == b"" and p.returncode == 0
        assert hub.store.list_requests("open")[0]["awaiting_decision"] is False


# ---------------------------------------------------------------- funcion de salida, sin red
def _hook_module():
    spec = importlib.util.spec_from_file_location("couchcode_notify_mod", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_allow_output_rules():
    m = _hook_module()
    good = {"¿Qué enfoque prefieres?": "Robusto", "¿Qué plataformas?": "Web"}
    assert m._allow_output("Bash", {"command": "ls"}, good) == m.ALLOW_OUTPUT  # otras: sin updatedInput
    assert m._allow_output("Edit", {"file_path": "a"}, None) == m.ALLOW_OUTPUT
    assert json.loads(m._allow_output("AskUserQuestion", ASK_INPUT, good))[
        "hookSpecificOutput"]["decision"]["updatedInput"] == {**ASK_INPUT, "answers": good}
    # Respuestas que no encajan con el original: no se imprime nada (la terminal decide)
    assert m._allow_output("AskUserQuestion", ASK_INPUT, None) is None
    assert m._allow_output("AskUserQuestion", ASK_INPUT, {"¿Qué enfoque prefieres?": "Robusto"}) is None
    assert m._allow_output("AskUserQuestion", ASK_INPUT, {**good, "otra": "x"}) is None
    assert m._allow_output("AskUserQuestion", ASK_INPUT, {**good, "¿Qué plataformas?": 3}) is None
    assert m._allow_output("AskUserQuestion", {"questions": []}, {}) is None
    assert m._allow_output("AskUserQuestion", "no es objeto", good) is None
    assert m._allow_output("ExitPlanMode", None, None) is None
    assert json.loads(m._allow_output("ExitPlanMode", {}, None))["hookSpecificOutput"]["decision"] == {
        "behavior": "allow", "updatedInput": {}}
    for tool in ("AskUserQuestion", "ExitPlanMode"):
        out = m._allow_output(tool, ASK_INPUT if tool == "AskUserQuestion" else PLAN_INPUT, good)
        assert "updatedPermissions" not in out and out.isascii()
    assert m._decision_of(b'{"decision":"allow","answers":["x"]}')[4] is None
    assert m._decision_of(b'{"decision":"allow","answers":{"a":"b"}}')[4] == {"a": "b"}
