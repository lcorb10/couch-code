"""Hook de Claude Code -> hub de Couch Code.

Lee el JSON del hook por stdin y lo envia por POST a http://127.0.0.1:8765/v1/hooks/claude
con el secreto local.

Eventos normales (Notification, Stop, PostToolUse...): solo notifica. Timeout de 2 s,
stdout vacio, exit 0.

PermissionRequest (hook sincrono): ademas espera una decision remota de un dispositivo
emparejado (celular sin PIN, TV con PIN verificado por el hub):
- envia ``_claudetv_corr`` (id aleatorio) y ``_claudetv_wait: true`` (nombres historicos del
  contrato interno con el hub; no cambian);
- consulta ``GET /v1/admin/decisions/{corr}?timeout=25`` hasta que haya decision o pase la
  espera total (``remote_approval_wait_s`` del hub, 110 s por defecto, nunca mas de 120);
- aprobado: imprime ``{"hookSpecificOutput":{"hookEventName":"PermissionRequest","decision":{"behavior":"allow"}}}``.
  Es SIEMPRE una aprobacion de una sola vez: nunca ``updatedPermissions`` ni ``updatedInput``;
- excepcion (D18): ``AskUserQuestion`` y ``ExitPlanMode`` necesitan ``updatedInput``. El script
  guarda el ``tool_input`` ORIGINAL que leyo de su propio stdin y, al aprobar:
  * ``AskUserQuestion``: ``updatedInput`` = ``tool_input`` original + ``"answers"`` (las respuestas
    que trae el long poll, con una clave por cada texto de pregunta del original). Si faltan o no
    encajan, no imprime nada (la pregunta sigue en la terminal);
  * ``ExitPlanMode``: ``updatedInput`` = ``tool_input`` original sin cambios (aprobar el plan).
  La TV nunca aporta preguntas ni texto del plan: solo respuestas. Nunca ``updatedPermissions``;
- denegado: imprime la decision ``deny`` con un mensaje;
- sin respuesta: llama a ``POST /v1/admin/decisions/{corr}/expire``, no imprime nada y sale
  con 0, asi Claude Code muestra el dialogo normal en la terminal (fail-open al humano del PC).
Cualquier error: salida silenciosa con codigo 0.

Variables de entorno opcionales:
  COUCHCODE_HUB_URL  (por defecto http://127.0.0.1:8765)
  COUCHCODE_HOME     (carpeta del secreto; por defecto %APPDATA%\\CouchCode)
"""

import json
import os
import secrets
import sys
import time
import urllib.request

MAX_BYTES = 256 * 1024
DEFAULT_WAIT_S = 110
MAX_WAIT_S = 120  # el hook tiene "timeout": 130 en settings.json
POLL_S = 25

ALLOW_OUTPUT = '{"hookSpecificOutput":{"hookEventName":"PermissionRequest","decision":{"behavior":"allow"}}}'
INTERACTIVE_TOOLS = ("AskUserQuestion", "ExitPlanMode")
PLACES = {"tv": "TV", "phone": "celular"}


def _secret():
    home = os.environ.get("COUCHCODE_HOME")
    if home:
        homes = [home]
    else:
        appdata = os.environ.get("APPDATA")
        if appdata:
            # La carpeta antigua (ClaudeTV) solo se lee si el hub todavia no migro los datos.
            homes = [os.path.join(appdata, "CouchCode"), os.path.join(appdata, "ClaudeTV")]
        else:
            homes = [os.path.join(os.path.expanduser("~"), d) for d in (".couchcode", ".claudetv")]
    for h in homes:
        path = os.path.join(h, "hook_secret")
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                return f.read().strip()
    raise OSError("no hay hook_secret")


def _base_url():
    url = os.environ.get("COUCHCODE_HUB_URL", "http://127.0.0.1:8765").rstrip("/")
    if not (url.startswith("http://127.0.0.1:") or url.startswith("http://[::1]:") or url.startswith("http://localhost:")):
        return None  # el secreto solo viaja a localhost
    return url


# Sin proxies: el trafico a localhost no debe salir del PC aunque haya HTTP_PROXY.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _call(method, url, secret, body=None, timeout=2.0):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Content-Type": "application/json",
        "X-CouchCode-Secret": secret,
    })
    with _OPENER.open(req, timeout=timeout) as resp:
        return resp.status, resp.read(64 * 1024)


def _decision_of(raw):
    """Devuelve (decision, by, wait_s, closed, answers) de una respuesta del hub, validando todo."""
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        return None, None, None, True, None
    decision = data.get("decision")
    decision = decision if decision in ("allow", "deny") else None
    wait = data.get("wait_s")
    wait = wait if isinstance(wait, int) and not isinstance(wait, bool) and wait > 0 else None
    answers = data.get("answers")
    answers = answers if isinstance(answers, dict) else None
    return decision, data.get("by"), wait, data.get("closed") is True, answers


def _allow_output(tool, tool_input, answers):
    """JSON de aprobacion. None si no se puede aprobar de forma segura (entonces no se imprime nada)."""
    if tool not in INTERACTIVE_TOOLS:
        return ALLOW_OUTPUT  # una sola vez: sin updatedPermissions ni updatedInput
    if not isinstance(tool_input, dict):
        return None
    updated = dict(tool_input)  # el original de stdin: la TV nunca cambia preguntas ni plan
    if tool == "AskUserQuestion":
        questions = tool_input.get("questions")
        if not isinstance(questions, list) or not questions or not isinstance(answers, dict):
            return None
        texts = [q.get("question") if isinstance(q, dict) else None for q in questions]
        if (set(answers) != set(texts) or len(answers) != len(texts)
                or not all(isinstance(t, str) and isinstance(answers.get(t), str) for t in texts)):
            return None
        updated["answers"] = {t: answers[t] for t in texts}
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {
        "behavior": "allow", "updatedInput": updated}}}, separators=(",", ":"))


def _emit(decision, by, tool=None, tool_input=None, answers=None):
    if decision == "allow":
        out = _allow_output(tool, tool_input, answers)
        if out is None:
            return
    else:
        place = PLACES.get(by, "un dispositivo")
        out = json.dumps({"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {
            "behavior": "deny", "message": "Denegado desde %s en Couch Code" % place}}}, separators=(",", ":"))
    sys.stdout.write(out)
    sys.stdout.flush()


def _wait_for_decision(base, secret, corr, started, tool=None, tool_input=None):
    deadline = started + DEFAULT_WAIT_S
    wait_known = False
    url = base + "/v1/admin/decisions/" + corr
    try:
        while True:
            left = deadline - time.time()
            if left <= 0:
                break
            # La primera consulta es inmediata: trae wait_s del hub antes de esperar largo.
            poll = max(1, min(POLL_S, int(left + 0.999))) if wait_known else 0
            status, raw = _call("GET", "%s?timeout=%d" % (url, poll), secret, timeout=poll + 5)
            if status != 200:
                return
            decision, by, wait, closed, answers = _decision_of(raw)
            if not wait_known:
                wait_known = True
                deadline = started + min(wait or DEFAULT_WAIT_S, MAX_WAIT_S)
            if decision:
                _emit(decision, by, tool, tool_input, answers)
                return
            if closed:
                return  # atendido en el PC, hub reiniciado o caducado: dialogo normal
    except Exception:  # noqa: BLE001 - cualquier fallo: la terminal decide
        pass
    # Nadie respondio a tiempo: que ninguna decision tardia cuente. Si ya habia una, se respeta.
    try:
        status, raw = _call("POST", url + "/expire", secret, body={}, timeout=3)
        if status == 200:
            decision, by, _, _, answers = _decision_of(raw)
            if decision:
                _emit(decision, by, tool, tool_input, answers)
    except Exception:  # noqa: BLE001
        pass


def main():
    started = time.time()
    raw = sys.stdin.buffer.read(MAX_BYTES + 1)
    if not raw or len(raw) > MAX_BYTES:
        return
    payload = json.loads(raw.decode("utf-8", "replace"))
    if not isinstance(payload, dict):
        return
    base = _base_url()
    if base is None:
        return
    payload["_claudetv_ts"] = started  # momento del evento, para ordenar hooks asincronos
    wait = payload.get("hook_event_name") == "PermissionRequest"
    corr = None
    tool = payload.get("tool_name")
    # Copia propia del tool_input original (D18): es lo unico que se devuelve en updatedInput.
    tool_input = json.loads(json.dumps(payload.get("tool_input"))) if tool in INTERACTIVE_TOOLS else None
    if wait:
        corr = secrets.token_urlsafe(24)
        payload["_claudetv_corr"] = corr
        payload["_claudetv_wait"] = True
    if len(json.dumps(payload, ensure_ascii=False).encode("utf-8")) > MAX_BYTES:
        return
    secret = _secret()
    status, _ = _call("POST", base + "/v1/hooks/claude", secret, body=payload, timeout=2)
    if wait and status == 204:
        _wait_for_decision(base, secret, corr, started, tool, tool_input)


if __name__ == "__main__":
    try:
        main()
    except BaseException:  # noqa: BLE001 - fail-open total, incluido KeyboardInterrupt
        pass
    sys.exit(0)
