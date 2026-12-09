"""Copia de seguridad de la app en la carpeta data-backup (mismo formato que data-backup/bin/store.sh).

Qué se copia:
  - la base de datos, con `pg_dump -Fc` (`postgres_<base de datos>.pgdump`);
  - los ficheros: MEDIA_ROOT y, si el storage es S3 (MinIO), los objetos del bucket (`media.tar`, `storage.tar`).

Cada fichero se cifra con age para las claves públicas de `recipients.txt` del repo (o DATA_BACKUP_RECIPIENTS) y se
trocea en partes de 20 MB (`<nombre>.age.part-aaa`...). MANIFEST.tsv y SHA256SUMS van al lado, así que
`data-backup/bin/restore.sh` restaura igual una copia hecha aquí o con `bin/backup.sh`. Nada sin cifrar sale de la
máquina.

Destino:
  - DATA_BACKUP_DIR: la carpeta data-backup montada en el contenedor (p. ej. /data-backup). La copia queda en
    <carpeta>/<app>/<AAAA-MM-DD_HHMM> y se borran las más antiguas hasta dejar DATA_BACKUP_KEEP (por defecto 2).
    Las claves públicas se leen de <carpeta>/recipients.txt.
  - DATA_BACKUP_REPO + DATA_BACKUP_TOKEN: además (o en su lugar) se sube como commit al repo de GitHub, con la API de
    Git (blobs, árbol y commit): no hace falta git en la imagen.

Configuración (variables de entorno):
  DATA_BACKUP_DIR         carpeta data-backup montada en el contenedor
  DATA_BACKUP_KEEP        copias de la app que se conservan en DATA_BACKUP_DIR (por defecto 2)
  DATA_BACKUP_REPO        owner/repo, p. ej. desanchezf/data-backup
  DATA_BACKUP_TOKEN       token de GitHub con permiso de escritura en ese repo (fine-grained: Contents read/write)
  DATA_BACKUP_BRANCH      rama; vacía, la rama por defecto del repo
  DATA_BACKUP_FOLDER      carpeta del repo; por defecto APP_NAME
  DATA_BACKUP_RECIPIENTS  claves públicas age separadas por comas; vacía, se leen de recipients.txt (carpeta o repo)
  DATA_BACKUP_CRON        «minuto hora día mes día_semana» para hacerla con Celery beat (common/backup_schedule.py)
"""

import base64
import hashlib
import io
import logging
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

import requests
from django.conf import settings
from django.core.cache import cache
from django.core.files.storage import FileSystemStorage, default_storage
from django.utils import timezone

logger = logging.getLogger(__name__)

# Partes de 20 MB: la API de blobs de GitHub rechaza (con un 401 engañoso) las peticiones de unos 45 MB, aunque el
# límite de un fichero en un repo sea 50 MB. bin/store.sh, que sube con git push, usa 45 MB.
PART_SIZE = int(os.environ.get("DATA_BACKUP_PART_MB", "20")) * 1024 * 1024
API = "https://api.github.com"
STATUS_KEY = "data-backup:last"


class BackupError(Exception):
    pass


@dataclass
class Entry:
    name: str
    kind: str  # file | dir (un tar que restore.sh desempaqueta)
    bytes: int
    sha256: str
    parts: list[Path] = field(default_factory=list)


@dataclass
class Snapshot:
    folder: str  # <repo>/<AAAA-MM-DD_HHMM>
    directory: Path
    entries: list[Entry]

    def files(self) -> list[Path]:
        return sorted(self.directory.iterdir())


# --- configuración --------------------------------------------------------------------------------------------
def config() -> dict:
    return {
        "dir": os.environ.get("DATA_BACKUP_DIR", ""),
        "keep": max(1, int(os.environ.get("DATA_BACKUP_KEEP", "2") or 2)),
        "repo": os.environ.get("DATA_BACKUP_REPO", ""),
        "token": os.environ.get("DATA_BACKUP_TOKEN", ""),
        "branch": os.environ.get("DATA_BACKUP_BRANCH", ""),
        "folder": os.environ.get("DATA_BACKUP_FOLDER", "") or settings.APP_NAME,
        "recipients": [r.strip() for r in os.environ.get("DATA_BACKUP_RECIPIENTS", "").split(",") if r.strip()],
    }


def parse_recipients(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if line.strip().startswith("age1")]


def recipients_from_repo(cfg: dict) -> list[str]:
    response = github(cfg, "GET", f"/repos/{cfg['repo']}/contents/recipients.txt")
    return parse_recipients(base64.b64decode(response["content"]).decode())


def recipients_from_dir(cfg: dict) -> list[str]:
    path = Path(cfg["dir"]) / "recipients.txt"
    return parse_recipients(path.read_text()) if path.is_file() else []


# --- crear la copia -------------------------------------------------------------------------------------------
def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def pg_dump(target: Path) -> Path:
    db = settings.DATABASES["default"]
    # django.db.backends.postgresql o un envoltorio suyo (django_prometheus.db.backends.postgresql)
    if not db["ENGINE"].endswith(".postgresql"):
        raise BackupError(f"Solo se copian bases de datos Postgres (esta es {db['ENGINE']})")
    out = target / f"postgres_{db['NAME']}.pgdump"
    env = {**os.environ, "PGPASSWORD": str(db.get("PASSWORD") or "")}
    cmd = ["pg_dump", "-Fc", "-Z", "6", "-h", db.get("HOST") or "localhost", "-p", str(db.get("PORT") or 5432),
           "-U", db["USER"], "-d", db["NAME"], "-f", str(out)]
    result = subprocess.run(cmd, env=env, capture_output=True, text=True)
    if result.returncode != 0:
        raise BackupError(f"pg_dump falló: {result.stderr.strip()[:500]}")
    return out


def media_tar(target: Path) -> Path | None:
    root = Path(settings.MEDIA_ROOT)
    if not root.is_dir() or not any(p.is_file() for p in root.rglob("*")):
        return None
    out = target / "media.tar"
    with tarfile.open(out, "w") as tar:
        tar.add(root, arcname="media")
    return out


def storage_tar(target: Path) -> Path | None:
    """Objetos del storage cuando no es el sistema de ficheros (S3/MinIO): MEDIA_ROOT ya va en media.tar."""
    if isinstance(default_storage, FileSystemStorage):
        return None
    out = target / "storage.tar"
    count = 0
    with tarfile.open(out, "w") as tar:
        pending = [""]
        while pending:
            prefix = pending.pop()
            dirs, files = default_storage.listdir(prefix)
            pending += [f"{prefix}{d}/" for d in dirs]
            for name in files:
                key = f"{prefix}{name}"
                with default_storage.open(key, "rb") as fh:
                    data = fh.read()
                info = tarfile.TarInfo(f"storage/{key}")
                info.size = len(data)
                info.mtime = int(time.time())
                tar.addfile(info, fileobj=io.BytesIO(data))
                count += 1
    if not count:
        out.unlink()
        return None
    return out


def encrypt_and_split(source: Path, kind: str, recipients: list[str], dest: Path) -> Entry:
    entry = Entry(name=source.name, kind=kind, bytes=source.stat().st_size, sha256=sha256_of(source))
    encrypted = source.with_name(source.name + ".age")
    cmd = ["age", "--encrypt", *[arg for r in recipients for arg in ("-r", r)], "-o", str(encrypted), str(source)]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise BackupError(f"age falló: {result.stderr.strip()[:500]}")
    source.unlink()
    with open(encrypted, "rb") as fh:
        index = 0
        while chunk := fh.read(PART_SIZE):
            part = dest / f"{entry.name}.age.part-{suffix(index)}"
            part.write_bytes(chunk)
            entry.parts.append(part)
            index += 1
    encrypted.unlink()
    return entry


def suffix(index: int) -> str:
    """aaa, aab, ... como `split -a 3` (el orden alfabético es el orden de las partes)."""
    letters = "abcdefghijklmnopqrstuvwxyz"
    return "".join(letters[(index // 26**p) % 26] for p in (2, 1, 0))


def create(work: Path, cfg: dict) -> Snapshot:
    if not cfg["recipients"]:
        raise BackupError("No hay claves públicas age (DATA_BACKUP_RECIPIENTS o recipients.txt del repo)")
    name = timezone.localtime().strftime("%Y-%m-%d_%H%M")
    raw = work / "raw"
    snap = work / name
    raw.mkdir()
    snap.mkdir()
    sources = [(pg_dump(raw), "file")]
    sources += [(p, "dir") for p in (media_tar(raw), storage_tar(raw)) if p]
    entries = [encrypt_and_split(path, kind, cfg["recipients"], snap) for path, kind in sources]
    manifest = ["nombre\ttipo\tbytes\tsha256\tpartes"]
    manifest += [f"{e.name}\t{e.kind}\t{e.bytes}\t{e.sha256}\t{len(e.parts)}" for e in entries]
    (snap / "MANIFEST.tsv").write_text("\n".join(manifest) + "\n")
    sums = [f"{sha256_of(p)}  ./{p.name}" for e in entries for p in e.parts]
    (snap / "SHA256SUMS").write_text("\n".join(sums) + "\n")
    return Snapshot(folder=f"{cfg['folder']}/{name}", directory=snap, entries=entries)


# --- subir a GitHub -------------------------------------------------------------------------------------------
def github(cfg: dict, method: str, path: str, **kwargs) -> dict:
    headers = {"Authorization": f"Bearer {cfg['token']}", "Accept": "application/vnd.github+json",
               "X-GitHub-Api-Version": "2022-11-28"}
    response = requests.request(method, f"{API}{path}", headers=headers, timeout=300, **kwargs)
    if response.status_code >= 400:
        raise BackupError(f"GitHub {method} {path}: {response.status_code} {response.text[:300]}")
    return response.json()


def upload(snapshot: Snapshot, cfg: dict, attempts: int = 3) -> str:
    """Un commit con la instantánea en la rama. Si otra app sube a la vez, se rehace el commit sobre la nueva punta."""
    repo = cfg["repo"]
    branch = cfg["branch"] or github(cfg, "GET", f"/repos/{repo}")["default_branch"]
    tree_items = []
    for path in snapshot.files():
        blob = github(cfg, "POST", f"/repos/{repo}/git/blobs",
                      json={"content": base64.b64encode(path.read_bytes()).decode(), "encoding": "base64"})
        tree_items.append({"path": f"{snapshot.folder}/{path.name}", "mode": "100644", "type": "blob",
                           "sha": blob["sha"]})
    for attempt in range(attempts):
        head = github(cfg, "GET", f"/repos/{repo}/git/ref/heads/{branch}")["object"]["sha"]
        base_tree = github(cfg, "GET", f"/repos/{repo}/git/commits/{head}")["tree"]["sha"]
        tree = github(cfg, "POST", f"/repos/{repo}/git/trees", json={"base_tree": base_tree, "tree": tree_items})
        commit = github(cfg, "POST", f"/repos/{repo}/git/commits", json={
            "message": f"backup({cfg['folder']}): {snapshot.folder.split('/')[-1]}", "tree": tree["sha"],
            "parents": [head]})
        try:
            github(cfg, "PATCH", f"/repos/{repo}/git/refs/heads/{branch}", json={"sha": commit["sha"], "force": False})
            return commit["sha"]
        except BackupError:
            if attempt == attempts - 1:
                raise
            logger.warning("data-backup: la rama %s ha cambiado mientras se subía; se reintenta", branch)
    raise BackupError("no se pudo actualizar la rama")


# --- carpeta local ----------------------------------------------------------------------------------------------
SNAPSHOT_NAME = re.compile(r"^\d{4}-\d{2}-\d{2}_\d{4}$")


def store_in_dir(snapshot: Snapshot, cfg: dict) -> Path:
    """Copia la instantánea a DATA_BACKUP_DIR/<app>/<fecha> (primero a una carpeta temporal al lado y luego un rename,
    para que una copia a medias nunca parezca completa) y borra las más antiguas hasta dejar cfg["keep"]."""
    root = Path(cfg["dir"])
    if not root.is_dir():
        raise BackupError(f"DATA_BACKUP_DIR={root} no existe en el contenedor (¿falta montar la carpeta data-backup?)")
    target = root / snapshot.folder
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(f".{target.name}.partial")
    shutil.rmtree(partial, ignore_errors=True)
    shutil.copytree(snapshot.directory, partial)
    if target.exists():  # dos copias en el mismo minuto: gana la última
        shutil.rmtree(target)
    partial.rename(target)
    prune(target.parent, cfg["keep"])
    return target


def prune(folder: Path, keep: int) -> list[str]:
    """Borra las instantáneas más antiguas de `folder` (las carpetas AAAA-MM-DD_HHMM) hasta dejar `keep`."""
    snapshots = sorted(p for p in folder.iterdir() if p.is_dir() and SNAPSHOT_NAME.match(p.name))
    removed = []
    for old in snapshots[:-keep] if keep else snapshots:
        shutil.rmtree(old)
        removed.append(old.name)
    if removed:
        logger.info("data-backup: borradas las copias antiguas %s", ", ".join(removed))
    return removed


# --- punto de entrada -----------------------------------------------------------------------------------------
def run(*, upload_to_github: bool | None = None, output: Path | None = None) -> dict:
    """Hace la copia y la deja en DATA_BACKUP_DIR, la sube a GitHub (si DATA_BACKUP_REPO y DATA_BACKUP_TOKEN están
    configurados y upload_to_github no es False) y/o la deja en `output`. Guarda el resultado en la caché para el
    admin."""
    cfg = config()
    started = timezone.now()
    status = {"started": started.isoformat(), "ok": False}
    if upload_to_github is None:
        upload_to_github = bool(cfg["repo"] and cfg["token"])
    try:
        if upload_to_github and not (cfg["repo"] and cfg["token"]):
            raise BackupError("Faltan DATA_BACKUP_REPO y DATA_BACKUP_TOKEN")
        if not (cfg["dir"] or upload_to_github or output):
            raise BackupError("No hay destino: define DATA_BACKUP_DIR (o DATA_BACKUP_REPO y DATA_BACKUP_TOKEN)")
        if not cfg["recipients"] and cfg["dir"]:
            cfg["recipients"] = recipients_from_dir(cfg)
        if not cfg["recipients"] and cfg["repo"]:
            cfg["recipients"] = recipients_from_repo(cfg)
        with tempfile.TemporaryDirectory(prefix="data-backup-", dir=os.environ.get("DATA_BACKUP_TMPDIR")) as tmp:
            snapshot = create(Path(tmp), cfg)
            status["folder"] = snapshot.folder
            status["files"] = {e.name: {"bytes": e.bytes, "parts": len(e.parts)} for e in snapshot.entries}
            if cfg["dir"]:
                status["path"] = str(store_in_dir(snapshot, cfg))
                status["kept"] = cfg["keep"]
            if upload_to_github:
                status["commit"] = upload(snapshot, cfg)
                status["url"] = f"https://github.com/{cfg['repo']}/tree/HEAD/{snapshot.folder}"
            if output:
                target = Path(output) / snapshot.folder
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copytree(snapshot.directory, target)
                status["output"] = str(target)
        status["ok"] = True
        logger.info("data-backup: copia %s hecha", status.get("folder"))
    except BackupError as exc:
        status["error"] = str(exc)
        logger.error("data-backup: %s", exc)
    finally:
        status["seconds"] = round((timezone.now() - started).total_seconds())
        cache.set(STATUS_KEY, status, timeout=None)
    return status


def last_status() -> dict | None:
    return cache.get(STATUS_KEY)
