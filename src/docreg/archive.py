"""Архивы реестра: экспорт, восстановление и автоматическое резервное копирование.

Архив — обычный .zip:
    manifest.json   — версия программы, дата, количество документов и файлов
    registry.db     — база (согласованная копия через sqlite backup API)
    files/...       — все прикреплённые файлы (как в data/files)

Модуль не зависит от Qt.
"""
import datetime as dt
import json
import os
import shutil
import sqlite3
import tempfile
import zipfile

from . import __version__

MANIFEST = "manifest.json"
DB_NAME = "registry.db"
FILES_DIR = "files"
ARCHIVE_PREFIX = "docreg_"
SAFETY_PREFIX = "before_import_"
ARCHIVE_FORMAT = 1

# Настройки, которые относятся к конкретному компьютеру и не переносятся при восстановлении
LOCAL_SETTINGS = ("backup_dir", "backup_every_days", "backup_keep", "last_backup_at")

DEFAULT_EVERY_DAYS = 7
DEFAULT_KEEP = 10
SAFETY_KEEP = 5


class ArchiveError(Exception):
    """Архив повреждён или не является архивом реестра."""


def archive_name(now=None, prefix=ARCHIVE_PREFIX):
    now = now or dt.datetime.now()
    return f"{prefix}{now:%Y-%m-%d_%H%M%S}.zip"


# ---------------------------------------------------------------- экспорт
def export_archive(reg, path):
    """Сохраняет базу и все файлы реестра в zip. Возвращает manifest."""
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    tmp_dir = tempfile.mkdtemp(prefix="docreg_")
    part = path + ".part"
    try:
        tmp_db = os.path.join(tmp_dir, DB_NAME)
        dst = sqlite3.connect(tmp_db)
        reg.con.commit()
        reg.con.backup(dst)
        dst.close()

        n_docs = reg.con.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
        n_files = 0
        with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(tmp_db, DB_NAME)
            for root, _, names in os.walk(reg.files_dir):
                for name in names:
                    full = os.path.join(root, name)
                    rel = os.path.relpath(full, reg.data_dir).replace(os.sep, "/")
                    z.write(full, rel)
                    n_files += 1
            manifest = {
                "format": ARCHIVE_FORMAT,
                "app_version": __version__,
                "created_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "documents": n_docs,
                "files": n_files,
            }
            z.writestr(MANIFEST, json.dumps(manifest, ensure_ascii=False, indent=2))
        os.replace(part, path)
        return manifest
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        if os.path.exists(part):
            os.remove(part)


# ---------------------------------------------------------------- проверка
def _check_names(z):
    """Защита от путей вида ../ и абсолютных путей внутри архива."""
    for name in z.namelist():
        parts = name.replace("\\", "/").split("/")
        if name.startswith(("/", "\\")) or ".." in parts or ":" in parts[0]:
            raise ArchiveError(f"Недопустимый путь в архиве: {name}")
        if name not in (MANIFEST, DB_NAME) and parts[0] != FILES_DIR:
            raise ArchiveError(f"Посторонний файл в архиве: {name}")


def read_manifest(path):
    """Проверяет архив и возвращает его описание (manifest)."""
    try:
        with zipfile.ZipFile(path) as z:
            _check_names(z)
            names = z.namelist()
            if DB_NAME not in names:
                raise ArchiveError("В архиве нет базы реестра (registry.db).")
            if MANIFEST in names:
                try:
                    return json.loads(z.read(MANIFEST).decode("utf-8"))
                except ValueError as e:
                    raise ArchiveError("Описание архива повреждено.") from e
            return {"format": None, "files": sum(1 for n in names if n.startswith(FILES_DIR + "/"))}
    except zipfile.BadZipFile as e:
        raise ArchiveError("Файл повреждён или не является zip-архивом.") from e


def _check_db(db_path):
    try:
        con = sqlite3.connect(db_path)
        try:
            con.execute("SELECT COUNT(*) FROM documents").fetchone()
            return con.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
        finally:
            con.close()
    except sqlite3.DatabaseError as e:
        raise ArchiveError("База в архиве повреждена или не является базой реестра.") from e


# ---------------------------------------------------------------- восстановление
def import_archive(reg, path):
    """Заменяет текущие данные содержимым архива.

    Перед заменой текущее состояние сохраняется архивом before_import_*.zip
    в папку резервных копий. Возвращает (manifest, путь к страховочному архиву).
    """
    manifest = read_manifest(path)
    tmp_dir = tempfile.mkdtemp(prefix="docreg_import_")
    try:
        with zipfile.ZipFile(path) as z:
            z.extractall(tmp_dir)
        new_db = os.path.join(tmp_dir, DB_NAME)
        manifest.setdefault("documents", _check_db(new_db))
        _check_db(new_db)

        local = {k: reg.setting(k) for k in LOCAL_SETTINGS}
        os.makedirs(reg.backup_dir, exist_ok=True)
        safety = os.path.join(reg.backup_dir, archive_name(prefix=SAFETY_PREFIX + ARCHIVE_PREFIX))
        export_archive(reg, safety)
        prune(reg.backup_dir, SAFETY_KEEP, prefix=SAFETY_PREFIX)

        reg.close()
        try:
            shutil.rmtree(reg.files_dir, ignore_errors=True)
            new_files = os.path.join(tmp_dir, FILES_DIR)
            if os.path.isdir(new_files):
                shutil.move(new_files, reg.files_dir)
            else:
                os.makedirs(reg.files_dir, exist_ok=True)
            shutil.copy2(new_db, reg.db_path)
        finally:
            reg._open()
        for k, v in local.items():
            if v is None:
                reg.con.execute("DELETE FROM settings WHERE key=?", (k,))
            else:
                reg.con.execute("INSERT OR REPLACE INTO settings(key, value) VALUES (?,?)", (k, v))
        reg.con.commit()
        return manifest, safety
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


# ---------------------------------------------------------------- автокопии
def backup_dir(reg):
    """Папка архивов из настроек; если она недоступна — папка по умолчанию."""
    custom = (reg.setting("backup_dir") or "").strip()
    if custom:
        try:
            os.makedirs(custom, exist_ok=True)
            return custom
        except OSError:
            pass
    os.makedirs(reg.backup_dir, exist_ok=True)
    return reg.backup_dir


def _int_setting(reg, key, default):
    try:
        return int(reg.setting(key, default))
    except (TypeError, ValueError):
        return default


def every_days(reg):
    return _int_setting(reg, "backup_every_days", DEFAULT_EVERY_DAYS)


def keep_count(reg):
    return max(1, _int_setting(reg, "backup_keep", DEFAULT_KEEP))


def last_backup(reg):
    s = reg.setting("last_backup_at")
    try:
        return dt.datetime.strptime(s, "%Y-%m-%d %H:%M:%S") if s else None
    except ValueError:
        return None


def backup_due(reg, now=None):
    days = every_days(reg)
    if days <= 0:
        return False
    last = last_backup(reg)
    now = now or dt.datetime.now()
    return last is None or (now - last) >= dt.timedelta(days=days)


def prune(folder, keep, prefix=ARCHIVE_PREFIX):
    """Оставляет в папке только `keep` последних архивов с указанным префиксом."""
    try:
        names = sorted(n for n in os.listdir(folder) if n.startswith(prefix) and n.endswith(".zip"))
    except OSError:
        return []
    removed = []
    for n in names[:-keep] if keep > 0 else names:
        try:
            os.remove(os.path.join(folder, n))
            removed.append(n)
        except OSError:
            pass
    return removed


def run_backup(reg):
    """Создаёт архив в папке резервных копий и удаляет лишние старые. Возвращает путь."""
    folder = backup_dir(reg)
    path = os.path.join(folder, archive_name())
    export_archive(reg, path)
    reg.set_setting("last_backup_at", dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    prune(folder, keep_count(reg))
    return path
