"""SQLite-safe backup and restore helpers using the built-in backup API."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path


IST = timezone(timedelta(hours=5, minutes=30), "IST")


def backup_database(source: str | Path, destination: str | Path) -> Path:
    source_path = Path(source)
    destination_path = Path(destination)
    if not source_path.is_file():
        raise FileNotFoundError(f"Database not found: {source_path}")
    if source_path.resolve() == destination_path.resolve():
        raise ValueError("Backup destination must differ from the live database.")
    destination_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = destination_path.with_name(destination_path.name + ".tmp")
    live = sqlite3.connect(source_path)
    copy = sqlite3.connect(temporary_path)
    try:
        live.backup(copy)
        copy.commit()
    finally:
        copy.close()
        live.close()
    try:
        temporary_path.replace(destination_path)
    finally:
        temporary_path.unlink(missing_ok=True)
    return destination_path


def restore_database(
    backup: str | Path,
    destination: str | Path,
    operator: str,
    second_person: str,
) -> Path | None:
    backup_path = Path(backup)
    destination_path = Path(destination)
    clean_operator = operator.strip()
    clean_second = second_person.strip()
    if not clean_operator or not clean_second or clean_operator.casefold() == clean_second.casefold():
        raise ValueError("A different second person must confirm the restore.")
    if not backup_path.is_file():
        raise FileNotFoundError(f"Backup not found: {backup_path}")
    if backup_path.resolve() == destination_path.resolve():
        raise ValueError("Restore source must differ from the live database.")
    safety_copy = None
    if destination_path.is_file():
        stamp = datetime.now(IST).strftime("%Y%m%d-%H%M%S")
        safety_copy = destination_path.with_name(f"{destination_path.stem}.before-restore-{stamp}{destination_path.suffix}")
        backup_database(destination_path, safety_copy)
    destination_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = destination_path.with_name(destination_path.name + ".restore.tmp")
    saved = sqlite3.connect(backup_path)
    restored = sqlite3.connect(temporary_path)
    try:
        saved.backup(restored)
        restored.commit()
    finally:
        restored.close()
        saved.close()
    try:
        temporary_path.replace(destination_path)
    finally:
        temporary_path.unlink(missing_ok=True)
    return safety_copy
