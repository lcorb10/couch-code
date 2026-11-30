import hashlib
import os
import shutil
import subprocess

import pytest

from couchcode_hub.config import SECRET_HEADER
from couchcode_hub.media import MediaError, parse_time, validate_media_path
from couchcode_hub.services import register_media
from conftest import SECRET, auth

HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def make_file(path, size=10_000):
    data = bytes(i % 251 for i in range(size))
    path.write_bytes(data)
    return data


# ---------------------------------------------------------------- lista blanca
def test_allowlist_accepts_inside(env):
    f = env.media_root / "clip.mp4"
    make_file(f)
    assert validate_media_path(str(f), env.cfg.media_roots) == f.resolve()


def test_outside_root_rejected(env):
    f = env.outside / "secreto.mp4"
    make_file(f)
    with pytest.raises(MediaError, match="fuera"):
        validate_media_path(str(f), env.cfg.media_roots)


def test_path_traversal_rejected(env):
    f = env.outside / "secreto.mp4"
    make_file(f)
    sneaky = str(env.media_root / ".." / "outside" / "secreto.mp4")
    with pytest.raises(MediaError, match="fuera"):
        validate_media_path(sneaky, env.cfg.media_roots)
    sneaky2 = str(env.media_root) + "\\..\\outside\\secreto.mp4"
    with pytest.raises(MediaError):
        validate_media_path(sneaky2, env.cfg.media_roots)


def test_prefix_sibling_rejected(env, tmp_path):
    sib = tmp_path / (env.media_root.name + "-evil")
    sib.mkdir()
    f = sib / "a.mp4"
    make_file(f)
    with pytest.raises(MediaError, match="fuera"):
        validate_media_path(str(f), env.cfg.media_roots)


@pytest.mark.parametrize("raw", [r"\\evil-host\share\a.mp4", "//evil-host/share/a.mp4", r"\\?\C:\x.mp4"])
def test_unc_rejected(env, raw):
    with pytest.raises(MediaError, match="UNC"):
        validate_media_path(raw, env.cfg.media_roots)


def test_bad_extension_and_missing(env):
    f = env.media_root / "notas.txt"
    f.write_text("hola")
    with pytest.raises(MediaError, match="extension"):
        validate_media_path(str(f), env.cfg.media_roots)
    with pytest.raises(MediaError, match="no existe"):
        validate_media_path(str(env.media_root / "nada.mp4"), env.cfg.media_roots)
    with pytest.raises(MediaError):
        validate_media_path(str(env.media_root), env.cfg.media_roots)


def test_symlink_escape_rejected(env):
    target = env.outside / "secreto.mp4"
    make_file(target)
    link = env.media_root / "link.mp4"
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError):
        pytest.skip("sin privilegio para crear symlinks en este Windows")
    with pytest.raises(MediaError, match="fuera"):
        validate_media_path(str(link), env.cfg.media_roots)


def test_parse_time():
    assert parse_time("00:00:38") == 38
    assert parse_time("1:02") == 62
    assert parse_time("38.5") == 38.5
    assert parse_time(None) is None
    for bad in ("-1", "abc", "1:2:3:4", "99999999"):
        with pytest.raises(MediaError):
            parse_time(bad)


def test_admin_media_endpoint_rejects_outside_and_lan(env):
    f = env.outside / "secreto.mp4"
    make_file(f)
    with env.client() as c:
        r = c.post("/v1/admin/media", json={"path": str(f)}, headers={SECRET_HEADER: SECRET})
        assert r.status_code == 400 and "fuera" in r.json()["error"]
    with env.client(ip="192.168.1.60") as lan:
        g = env.media_root / "ok.mp4"
        make_file(g)
        r = lan.post("/v1/admin/media", json={"path": str(g)}, headers={SECRET_HEADER: SECRET})
        assert r.status_code == 403


# ---------------------------------------------------------------- servir con Range
def test_media_range_requests(env):
    f = env.media_root / "clip.mp4"
    data = make_file(f, 50_000)
    before = hashlib.sha256(f.read_bytes()).hexdigest()
    media, changes = register_media(env.cfg, env.store, str(f), note="revisar")
    assert changes[0][1]["type"] == "media_review" and changes[0][1]["media_id"] == media["id"]
    with env.client() as c:
        h = auth(env.pair(c)["token"])
        assert c.get(f"/v1/media/{media['id']}").status_code == 401
        full = c.get(f"/v1/media/{media['id']}", headers=h)
        assert full.status_code == 200 and full.content == data
        assert full.headers["accept-ranges"] == "bytes"
        assert full.headers["content-type"] == "video/mp4"
        assert str(env.media_root) not in full.headers.get("content-disposition", "")
        r = c.get(f"/v1/media/{media['id']}", headers={**h, "Range": "bytes=100-199"})
        assert r.status_code == 206
        assert r.content == data[100:200]
        assert r.headers["content-range"] == f"bytes 100-199/{len(data)}"
        r = c.get(f"/v1/media/{media['id']}", headers={**h, "Range": "bytes=-10"})
        assert r.status_code == 206 and r.content == data[-10:]
        r = c.get(f"/v1/media/{media['id']}", headers={**h, "Range": "bytes=999999-"})
        assert r.status_code == 416
        meta = c.get(f"/v1/media/{media['id']}/meta", headers=h).json()
        assert "path" not in meta and meta["note"] == "revisar"
    assert hashlib.sha256(f.read_bytes()).hexdigest() == before


def test_media_removed_from_allowlist_is_410(env):
    f = env.media_root / "clip.mp4"
    make_file(f)
    media, _ = register_media(env.cfg, env.store, str(f))
    env.cfg.media_roots = []
    with env.client() as c:
        h = auth(env.pair(c)["token"])
        assert c.get(f"/v1/media/{media['id']}", headers=h).status_code == 410


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg/ffprobe no estan en el PATH")
def test_probe_and_frame_never_modify_original(env):
    f = env.media_root / "prueba.mp4"
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i",
                    "testsrc=duration=3:size=320x240:rate=10", "-f", "lavfi", "-i", "sine=duration=3",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", "-y", str(f)],
                   check=True, capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    before = (hashlib.sha256(f.read_bytes()).hexdigest(), os.stat(f).st_mtime_ns)
    listing_before = sorted(os.listdir(env.media_root))
    media, _ = register_media(env.cfg, env.store, str(f), start="00:00:01", end="00:00:02", note="corte")
    meta = media["meta"]
    assert meta["kind"] == "video" and 2.5 < meta["duration"] < 3.5
    codecs = {s["type"]: s["codec"] for s in meta["streams"]}
    assert codecs == {"video": "h264", "audio": "aac"}
    with env.client() as c:
        h = auth(env.pair(c)["token"])
        r = c.get(f"/v1/media/{media['id']}/frame?t=1.5&w=320", headers=h)
        assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
        assert r.content[:2] == b"\xff\xd8"
        assert c.get(f"/v1/media/{media['id']}/frame?t=99", headers=h).status_code == 400
        assert c.get(f"/v1/media/{media['id']}/frame?t=1&w=5000", headers=h).status_code == 422
    after = (hashlib.sha256(f.read_bytes()).hexdigest(), os.stat(f).st_mtime_ns)
    assert after == before
    assert sorted(os.listdir(env.media_root)) == listing_before  # nada escrito junto al original
    assert list((env.cfg.cache_dir / "thumbs").glob("*.jpg"))


def test_register_media_bad_times(env):
    f = env.media_root / "clip.mp4"
    make_file(f)
    with pytest.raises(MediaError):
        register_media(env.cfg, env.store, str(f), start="00:00:10", end="00:00:05")
