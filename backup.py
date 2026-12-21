"""Respaldo y restauración: base, claves y registro de auditoría en un solo .tar.gz."""
import os
import shutil
import sqlite3
import tarfile
import tempfile
from pathlib import Path


BACKUP_FILES = ("keys.json", "keys-usage.json")


def backup(data, target):
    """Un .tar.gz (0600) con la base, las claves y el registro de auditoría: sin las claves nadie entra al restaurar."""
    source_path = data / "engram" / "engram.db"
    if not source_path.is_file():
        raise ValueError(f"no hay base en {source_path}")
    if target.exists():
        raise ValueError(f"{target} ya existe")
    with tempfile.TemporaryDirectory() as tmp:
        copy_path = Path(tmp) / "engram.db"
        source, copy = sqlite3.connect(str(source_path)), sqlite3.connect(str(copy_path))
        try:
            source.backup(copy)  # copia coherente aunque engram esté escribiendo
        finally:
            copy.close()
            source.close()
        with os.fdopen(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out, \
                tarfile.open(fileobj=out, mode="w:gz") as tar:
            tar.add(copy_path, "engram.db")
            for name in BACKUP_FILES:
                if (data / name).is_file():
                    tar.add(data / name, name)
            if (data / "audit").is_dir():
                tar.add(data / "audit", "audit")


def restore(archive, data):
    """Deja en `data` lo que respaldó `backup`. No pisa una carpeta que ya tenga datos."""
    if (data / "keys.json").exists() or (data / "engram" / "engram.db").exists():
        raise ValueError(f"{data} ya tiene datos; restaura en una carpeta vacía")
    with tarfile.open(archive) as tar:
        members = tar.getmembers()
        names = {m.name for m in members}
        for member in members:
            ok = member.name in ("engram.db", "audit", *BACKUP_FILES) or \
                (member.name.startswith("audit/") and ".." not in Path(member.name).parts)
            if not ok or not (member.isfile() or member.isdir()):
                raise ValueError(f"el respaldo trae algo inesperado: {member.name}")
        if "engram.db" not in names:
            raise ValueError("el respaldo no trae engram.db")
        (data / "engram").mkdir(parents=True, exist_ok=True)
        for member in members:
            dest = data / "engram" / "engram.db" if member.name == "engram.db" else data / member.name
            if member.isdir():
                dest.mkdir(parents=True, exist_ok=True)
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            with tar.extractfile(member) as src, open(dest, "wb") as out:
                shutil.copyfileobj(src, out)
            os.chmod(dest, 0o600)
