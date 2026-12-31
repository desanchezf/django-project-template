import shutil
import subprocess

import pytest
from django.core.management import CommandError, call_command

from common import backup

pytestmark = pytest.mark.skipif(not shutil.which("age"), reason="hace falta age")


@pytest.fixture
def key(tmp_path):
    identity = tmp_path / "key.txt"
    subprocess.run(["age-keygen", "-o", str(identity)], check=True, capture_output=True)
    public = subprocess.run(["age-keygen", "-y", str(identity)], check=True, capture_output=True, text=True).stdout
    return identity, public.strip()


@pytest.fixture
def fake_dump(monkeypatch, settings, tmp_path):
    """pg_dump simulado (100 KB) y MEDIA_ROOT con un fichero; partes de 40 KB para que salgan varias."""
    def dump(target):
        out = target / "postgres_app.pgdump"
        out.write_bytes(bytes(range(256)) * 400)
        return out

    monkeypatch.setattr(backup, "pg_dump", dump)
    monkeypatch.setattr(backup, "PART_SIZE", 40 * 1024)
    settings.MEDIA_ROOT = str(tmp_path / "media-root")
    (tmp_path / "media-root" / "sub").mkdir(parents=True)
    (tmp_path / "media-root" / "sub" / "a.txt").write_text("hola")


def decrypt(parts, identity):
    data = b"".join(p.read_bytes() for p in sorted(parts))
    return subprocess.run(["age", "-d", "-i", str(identity)], input=data, check=True, capture_output=True).stdout


@pytest.mark.django_db
def test_snapshot_has_the_data_backup_layout_and_decrypts(fake_dump, key, tmp_path, monkeypatch):
    identity, public = key
    monkeypatch.setenv("DATA_BACKUP_RECIPIENTS", public)
    monkeypatch.setenv("DATA_BACKUP_FOLDER", "mi-app")
    status = backup.run(upload_to_github=False, output=tmp_path / "out")
    assert status["ok"], status
    snap = tmp_path / "out" / status["folder"]
    assert status["folder"].startswith("mi-app/")
    names = sorted(p.name for p in snap.iterdir())
    assert names[:3] == ["MANIFEST.tsv", "SHA256SUMS", "media.tar.age.part-aaa"]
    dump_parts = [snap / n for n in names if n.startswith("postgres_app.pgdump.age.part-")]
    assert [p.name[-3:] for p in dump_parts] == ["aaa", "aab", "aac"]
    assert all(p.stat().st_size <= 40 * 1024 for p in dump_parts)
    assert decrypt(dump_parts, identity) == bytes(range(256)) * 400
    manifest = (snap / "MANIFEST.tsv").read_text().splitlines()
    assert manifest[0] == "nombre\ttipo\tbytes\tsha256\tpartes"
    assert manifest[1].startswith("postgres_app.pgdump\tfile\t102400\t") and manifest[1].endswith("\t3")
    assert manifest[2].startswith("media.tar\tdir\t")
    # Ningún fichero en claro
    assert not any(n.endswith((".pgdump", ".tar")) for n in names)


@pytest.mark.django_db
def test_local_dir_keeps_only_the_last_copies(fake_dump, key, tmp_path, monkeypatch):
    """DATA_BACKUP_DIR: la copia queda en <dir>/<app>/<fecha>, con las claves de <dir>/recipients.txt, y se borran las
    antiguas hasta dejar DATA_BACKUP_KEEP. Lo que no es una instantánea (.gitkeep, otras carpetas) no se toca."""
    identity, public = key
    root = tmp_path / "data-backup"
    (root / "mi-app").mkdir(parents=True)
    (root / "recipients.txt").write_text(f"# clave del hub\n{public}\n")
    (root / "mi-app" / ".gitkeep").write_text("")
    (root / "mi-app" / "notas").mkdir()
    for old in ("2026-01-01_0300", "2026-01-02_0300", "2026-01-03_0300"):
        (root / "mi-app" / old).mkdir()
    for var in ("DATA_BACKUP_REPO", "DATA_BACKUP_TOKEN", "DATA_BACKUP_RECIPIENTS"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("DATA_BACKUP_DIR", str(root))
    monkeypatch.setenv("DATA_BACKUP_FOLDER", "mi-app")
    monkeypatch.setenv("DATA_BACKUP_KEEP", "2")
    status = backup.run()
    assert status["ok"], status
    snap = root / status["folder"]
    assert status["path"] == str(snap) and "commit" not in status
    left = sorted(p.name for p in (root / "mi-app").iterdir())
    assert left == [".gitkeep", "2026-01-03_0300", snap.name, "notas"]
    dump_parts = sorted(snap.glob("postgres_app.pgdump.age.part-*"))
    assert decrypt(dump_parts, identity) == bytes(range(256)) * 400
    assert not list(root.rglob("*.partial"))


def test_local_dir_must_exist(fake_dump, key, tmp_path, monkeypatch):
    _, public = key
    monkeypatch.setenv("DATA_BACKUP_DIR", str(tmp_path / "no-existe"))
    monkeypatch.setenv("DATA_BACKUP_RECIPIENTS", public)
    with pytest.MonkeyPatch.context() as m:
        m.setattr(backup.cache, "set", lambda *a, **k: None)
        status = backup.run(upload_to_github=False)
    assert not status["ok"] and "no existe" in status["error"]


@pytest.mark.django_db
def test_upload_makes_one_commit_with_every_file(fake_dump, key, monkeypatch):
    _, public = key
    monkeypatch.setenv("DATA_BACKUP_REPO", "me/data-backup")
    monkeypatch.setenv("DATA_BACKUP_TOKEN", "t")
    monkeypatch.setenv("DATA_BACKUP_RECIPIENTS", public)
    calls = []

    def github(cfg, method, path, **kwargs):
        calls.append((method, path, kwargs.get("json")))
        if path == "/repos/me/data-backup":
            return {"default_branch": "develop"}
        if path.endswith("/git/blobs"):
            return {"sha": f"blob{len(calls)}"}
        if "/git/ref/heads/" in path:
            return {"object": {"sha": "head"}}
        if "/git/commits/" in path:
            return {"tree": {"sha": "basetree"}}
        if path.endswith("/git/trees"):
            return {"sha": "tree"}
        if path.endswith("/git/commits"):
            return {"sha": "commit"}
        return {}

    monkeypatch.setattr(backup, "github", github)
    status = backup.run()
    assert status["ok"], status
    assert status["commit"] == "commit"
    tree = next(body for method, path, body in calls if path.endswith("/git/trees"))
    paths = [item["path"] for item in tree["tree"]]
    assert tree["base_tree"] == "basetree"
    assert all(p.startswith(status["folder"] + "/") for p in paths)
    assert any(p.endswith("MANIFEST.tsv") for p in paths) and any(p.endswith("SHA256SUMS") for p in paths)
    update = calls[-1]
    assert update[0] == "PATCH" and update[1].endswith("/git/refs/heads/develop")
    assert update[2] == {"sha": "commit", "force": False}
    assert backup.last_status()["ok"]


@pytest.mark.django_db
def test_without_configuration_it_fails_and_records_the_error(fake_dump, monkeypatch):
    for var in ("DATA_BACKUP_DIR", "DATA_BACKUP_REPO", "DATA_BACKUP_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    with pytest.raises(CommandError, match="DATA_BACKUP_DIR"):
        call_command("backup_to_data_backup")
    assert backup.last_status()["ok"] is False


def test_schedule_from_cron(monkeypatch):
    from common.backup_schedule import beat_schedule

    monkeypatch.delenv("DATA_BACKUP_CRON", raising=False)
    assert list(beat_schedule()) == ["notices-tick", "retention"]
    monkeypatch.setenv("DATA_BACKUP_CRON", "30 3 * * *")
    entry = beat_schedule()["data-backup"]
    assert entry["task"] == "common.tasks.backup_to_data_backup"
    assert entry["schedule"].hour == {3} and entry["schedule"].minute == {30}
    monkeypatch.setenv("DATA_BACKUP_CRON", "mal")
    with pytest.raises(ValueError):
        beat_schedule()


def test_pg_dump_accepts_wrapped_postgres_engines(monkeypatch, settings, tmp_path):
    """django-prometheus envuelve el motor (django_prometheus.db.backends.postgresql): también es Postgres."""
    settings.DATABASES = {"default": {"ENGINE": "django_prometheus.db.backends.postgresql", "NAME": "app",
                                      "USER": "u", "PASSWORD": "p", "HOST": "db", "PORT": 5432}}
    seen = {}

    def run(cmd, env, **kwargs):
        seen["cmd"], seen["password"] = cmd, env["PGPASSWORD"]
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(backup.subprocess, "run", run)
    out = backup.pg_dump(tmp_path)
    assert out.name == "postgres_app.pgdump"
    assert seen["cmd"][:2] == ["pg_dump", "-Fc"] and "-h" in seen["cmd"] and "db" in seen["cmd"]
    assert seen["password"] == "p"
    settings.DATABASES["default"]["ENGINE"] = "django.db.backends.sqlite3"
    with pytest.raises(backup.BackupError):
        backup.pg_dump(tmp_path)


@pytest.mark.django_db
def test_admin_page_shows_status_and_launches_the_task(admin_client, monkeypatch, settings):
    settings.CELERY_TASK_ALWAYS_EAGER = True
    # Sin collectstatic: el storage con manifest no encontraría los CSS del admin
    settings.STORAGES = {**settings.STORAGES,
                         "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}
    monkeypatch.setenv("DATA_BACKUP_REPO", "me/data-backup")
    monkeypatch.setenv("DATA_BACKUP_TOKEN", "t")
    launched = []
    monkeypatch.setattr(backup, "run", lambda: launched.append(1) or {"ok": True})
    page = admin_client.get("/admin/backup/")
    assert page.status_code == 200
    assert "me/data-backup" in page.content.decode()
    response = admin_client.post("/admin/backup/")
    assert response.status_code == 302
    assert launched == [1]


@pytest.mark.django_db
def test_admin_page_requires_staff(client):
    assert client.get("/admin/backup/").status_code == 302  # al login del admin


@pytest.mark.django_db
def test_admin_renders_with_the_production_static_storage(admin_client, settings, tmp_path):
    """Con el storage de producción (manifest de whitenoise) el admin no puede dar 500 por la carpeta de jazzmin."""
    from django.core.management import call_command as run_command

    settings.STATIC_ROOT = str(tmp_path / "static")
    settings.STORAGES = {**settings.STORAGES, "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"}}
    run_command("collectstatic", "--noinput", verbosity=0)
    assert admin_client.get("/admin/").status_code == 200
    assert admin_client.get("/admin/backup/").status_code == 200
