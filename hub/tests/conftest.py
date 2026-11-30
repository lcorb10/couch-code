import sys
import warnings
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
warnings.filterwarnings("ignore", message=".*httpx.*starlette.testclient.*")

from starlette.testclient import TestClient  # noqa: E402

from couchcode_hub.app import create_app  # noqa: E402
from couchcode_hub.config import SECRET_HEADER, Config  # noqa: E402
from couchcode_hub.store import Store  # noqa: E402

SECRET = "s" * 43
BASE = "http://127.0.0.1:8765"


class Env:
    def __init__(self, tmp: Path, **overrides):
        self.home = tmp / "home"
        self.media_root = tmp / "media"
        self.outside = tmp / "outside"
        for p in (self.home, self.media_root, self.outside):
            p.mkdir(parents=True, exist_ok=True)
        # Las pruebas de la pagina del celular necesitan los celulares activados (en produccion van desactivados).
        self.cfg = Config(host="127.0.0.1", port=8765, media_roots=[str(self.media_root)],
                          phone_devices_enabled=True)
        for k, v in overrides.items():
            setattr(self.cfg, k, v)
        self.store = Store(self.cfg.db_path)
        self.app = create_app(self.cfg, self.store, SECRET)
        self.hub = self.app.state.hub

    def client(self, ip: str = "127.0.0.1", **kw) -> TestClient:
        return TestClient(self.app, base_url=BASE, client=(ip, 50000), **kw)

    def hook(self, client: TestClient, payload: dict, secret: str = SECRET):
        return client.post("/v1/hooks/claude", json=payload, headers={SECRET_HEADER: secret})

    def pair(self, client: TestClient, kind: str = "phone") -> dict:
        code = self.hub.pairing.new_code()
        r = client.post("/v1/pair", json={"code": code, "device_name": "prueba", "kind": kind})
        assert r.status_code == 200, r.text
        return r.json()


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("COUCHCODE_HOME", str(tmp_path / "home"))
    e = Env(tmp_path)
    yield e
    e.store.close()


@pytest.fixture
def make_env(tmp_path, monkeypatch):
    monkeypatch.setenv("COUCHCODE_HOME", str(tmp_path / "home"))
    created = []

    def _make(**overrides):
        e = Env(tmp_path, **overrides)
        created.append(e)
        return e

    yield _make
    for e in created:
        e.store.close()


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}
