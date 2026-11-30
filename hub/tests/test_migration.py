"""Migracion unica de %APPDATA%\\ClaudeTV a %APPDATA%\\CouchCode y deteccion de la IP del hub."""

import json
import sqlite3

import pytest

from couchcode_hub import config as config_mod


@pytest.fixture
def appdata(tmp_path, monkeypatch):
    monkeypatch.delenv("COUCHCODE_HOME", raising=False)
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setattr(config_mod, "_migration_checked", False)
    calls = []
    monkeypatch.setattr(config_mod, "lock_down_dir", lambda p: calls.append(("lock", p)) or True)
    monkeypatch.setattr(config_mod, "reset_acl_tree", lambda p: calls.append(("reset", p)) or True)
    return tmp_path, calls


def make_legacy(base):
    old = base / "ClaudeTV"
    (old / "tls").mkdir(parents=True)
    (old / "tls" / "ca.crt").write_text("CA", encoding="ascii")
    (old / "tls" / "server.key").write_text("KEY", encoding="ascii")
    (old / "hook_secret").write_text("x" * 43, encoding="ascii")
    (old / "approval_pin.json").write_text('{"hash": "h"}', encoding="ascii")
    (old / "config.json").write_text(json.dumps({"host": "192.168.1.50", "port": 8765}), encoding="utf-8")
    db = sqlite3.connect(str(old / "claudetv.db"))
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("CREATE TABLE devices (id TEXT)")
    db.execute("INSERT INTO devices VALUES ('dev_tv')")
    db.commit()
    return old, db


def test_migrates_legacy_dir_once(appdata):
    base, calls = appdata
    old, db = make_legacy(base)  # conexion abierta: como si el hub antiguo siguiera en marcha
    try:
        home = config_mod.data_dir()
    finally:
        db.close()
    assert home == base / "CouchCode"
    assert (home / "hook_secret").read_text() == "x" * 43
    assert (home / "approval_pin.json").exists()
    assert (home / "tls" / "ca.crt").read_text() == "CA" and (home / "tls" / "server.key").exists()
    assert not (home / "claudetv.db").exists()
    rows = sqlite3.connect(str(home / "couchcode.db")).execute("SELECT id FROM devices").fetchall()
    assert rows == [("dev_tv",)]
    assert calls == [("lock", home), ("reset", home)]
    assert old.exists()  # la antigua no se borra
    cfg = config_mod.load_config()
    assert cfg.host == "192.168.1.50" and cfg.db_path == home / "couchcode.db"
    # Segunda vez: no vuelve a copiar aunque cambie la antigua
    (old / "hook_secret").write_text("y" * 43, encoding="ascii")
    assert config_mod.migrate_legacy_dir(old, home) is False
    assert (home / "hook_secret").read_text() == "x" * 43


def test_no_legacy_dir_creates_new(appdata):
    base, calls = appdata
    home = config_mod.data_dir()
    assert home == base / "CouchCode" and home.is_dir() and calls == []


def test_first_run_detects_host(appdata, monkeypatch):
    monkeypatch.setattr(config_mod, "detect_lan_ip", lambda: "192.168.1.50")
    cfg = config_mod.load_config()
    assert cfg.host == "192.168.1.50"
    saved = json.loads((appdata[0] / "CouchCode" / "config.json").read_text(encoding="utf-8"))
    assert saved["host"] == "192.168.1.50"


def test_first_run_without_lan_falls_back_to_loopback(appdata, monkeypatch):
    monkeypatch.setattr(config_mod, "detect_lan_ip", lambda: None)
    assert config_mod.load_config().host == "127.0.0.1"


def test_empty_host_is_rejected():
    with pytest.raises(config_mod.ConfigError, match="host"):
        config_mod.check_bind_host("", False)
