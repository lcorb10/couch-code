"""El script de hook debe ser fail-open: exit 0 y stdout vacio pase lo que pase."""

import json
import socket
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "hooks" / "couchcode_notify.py"


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def run(stdin: bytes, tmp_path, url=None, with_secret=True):
    home = tmp_path / "h"
    home.mkdir(exist_ok=True)
    if with_secret:
        (home / "hook_secret").write_text("x" * 43)
    env = {"COUCHCODE_HOME": str(home), "SYSTEMROOT": __import__("os").environ.get("SYSTEMROOT", ""),
           "COUCHCODE_HUB_URL": url or f"http://127.0.0.1:{free_port()}"}
    return subprocess.run([sys.executable, "-I", str(SCRIPT)], input=stdin, capture_output=True, env=env,
                          timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


@pytest.mark.parametrize("stdin", [
    json.dumps({"hook_event_name": "Notification", "notification_type": "idle_prompt"}).encode(),
    b"no es json",
    b"",
    b"x" * (300 * 1024),
])
def test_fail_open_when_hub_down(tmp_path, stdin):
    p = run(stdin, tmp_path)
    assert p.returncode == 0
    assert p.stdout == b""


def test_fail_open_without_secret(tmp_path):
    p = run(b'{"hook_event_name":"Stop"}', tmp_path, with_secret=False)
    assert p.returncode == 0 and p.stdout == b""


def test_refuses_non_local_url(tmp_path):
    p = run(b'{"hook_event_name":"Stop"}', tmp_path, url="http://192.168.1.60:8765")
    assert p.returncode == 0 and p.stdout == b""
