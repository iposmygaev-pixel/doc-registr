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
from .storage import SCHEMA_VERSION

MANIFEST = "manifest.json"
DB_NAME = "registry.db"
FILES_DIR = "files"
ARCHIVE_PREFIX = "docreg_"
SAFETY_PREFIX = "before_import_"
EXCEL_SAFETY_PREFIX = "before_excel_"
# 2 — база с корзиной (documents.deleted_at). Версия 1.1.1 и старше такой архив не принимает.
# 3 — версии файлов (files.replaced_at) и связи doc_links. Версия 1.3.0 и старше такой архив не принимает:
#     прежние версии файлов она показала бы как текущие.
ARCHIVE_FORMAT = 3

# Настройки, которые относятся к конкретному компьютеру и не переносятся при восстановлении
LOCAL_SETTINGS = ("backup_dir", "backup_every_days", "backup_keep", "last_backup_at", "report_dir",
                  "import_dir")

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
    if reg._inside_files(path):
        raise ArchiveError("Нельзя сохранять архив в папку с файлами реестра. Выберите другую папку.")
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    tmp_dir = tempfile.mkdtemp(prefix="docreg_")
    part = path + ".part"
    try:
        tmp_db = os.path.join(tmp_dir, DB_NAME)
        dst = sqlite3.connect(tmp_db)
        reg.con.commit()
        reg.con.backup(dst)
        dst.close()

        n_docs = _count_documents(reg.con)
        n_files = 0
        with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(tmp_db, DB_NAME)
            for root, dirs, names in os.walk(reg.files_dir):
                dirs.sort()
                for name in sorted(names):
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
        if name.startswith(("/", "\\")) or ".." in parts or any(":" in x for x in parts):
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
            n_files = sum(1 for n in names if n.startswith(FILES_DIR + "/") and not n.endswith("/"))
            if MANIFEST not in names:
                return {"format": None, "files": n_files}
            try:
                manifest = json.loads(z.read(MANIFEST).decode("utf-8"))
            except ValueError as e:      # в т.ч. UnicodeDecodeError
                raise ArchiveError("Описание архива повреждено.") from e
    except (zipfile.BadZipFile, OSError) as e:
        raise ArchiveError("Файл повреждён или не является zip-архивом.") from e
    if not isinstance(manifest, dict):
        raise ArchiveError("Описание архива повреждено.")
    fmt = manifest.get("format")
    if isinstance(fmt, int) and fmt > ARCHIVE_FORMAT:
        raise ArchiveError("Архив создан более новой версией программы "
                           f"({manifest.get('app_version', '?')}). Обновите программу.")
    manifest.setdefault("files", n_files)
    return manifest


def _count_documents(con):
    """Число документов без корзины (в базах до версии 1.2 корзины нет)."""
    cols = {r[1] for r in con.execute("PRAGMA table_info(documents)")}
    where = " WHERE deleted_at IS NULL" if "deleted_at" in cols else ""
    return con.execute(f"SELECT COUNT(*) FROM documents{where}").fetchone()[0]


def _check_db(db_path):
    """Проверяет, что файл — целая база реестра, которую эта версия программы может открыть.
    Возвращает число документов."""
    try:
        con = sqlite3.connect(db_path)
        try:
            if con.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ArchiveError("База в архиве повреждена.")
            if con.execute("PRAGMA user_version").fetchone()[0] > SCHEMA_VERSION:
                raise ArchiveError("База в архиве создана более новой версией программы. Обновите программу.")
            return _count_documents(con)
        finally:
            con.close()
    except sqlite3.DatabaseError as e:
        raise ArchiveError("База в архиве повреждена или не является базой реестра.") from e


def save_safety_copy(reg, prefix):
    """Архив текущего состояния перед заменой или загрузкой данных — в папку резервных копий
    (как и автоматические архивы). Хранятся последние SAFETY_KEEP. Возвращает путь."""
    folder = backup_dir(reg)
    path = os.path.join(folder, archive_name(prefix=prefix + ARCHIVE_PREFIX))
    export_archive(reg, path)
    prune(folder, SAFETY_KEEP, prefix=prefix)
    return path


# ---------------------------------------------------------------- восстановление
def import_archive(reg, path):
    """Заменяет текущие данные содержимым архива.

    Перед заменой текущее состояние сохраняется архивом before_import_*.zip
    в папку резервных копий. Если заменить данные не удалось, прежние данные
    возвращаются на место. Возвращает (manifest, путь к страховочному архиву).
    """
    manifest = read_manifest(path)
    tmp_dir = tempfile.mkdtemp(prefix="docreg_import_", dir=reg.data_dir)
    try:
        with zipfile.ZipFile(path) as z:
            z.extractall(tmp_dir)
        new_db = os.path.join(tmp_dir, DB_NAME)
        manifest["documents"] = _check_db(new_db)

        local = {k: reg.setting(k) for k in LOCAL_SETTINGS}
        safety = save_safety_copy(reg, SAFETY_PREFIX)

        new_files = os.path.join(tmp_dir, FILES_DIR)
        if not os.path.isdir(new_files):
            os.makedirs(new_files)
        _swap_data(reg, new_db, new_files, tmp_dir)

        for k, v in local.items():
            if v is None:
                reg.delete_setting(k)
            else:
                reg.set_setting(k, v)
        return manifest, safety
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _swap_data(reg, new_db, new_files, tmp_dir):
    """Подменяет базу и папку файлов. Старые убираются переименованием, чтобы их можно было вернуть.

    Переименование папки не удаётся, если какой-то файл открыт в другой программе
    (Windows) — тогда ничего не меняется и выдаётся понятная ошибка.
    """
    old_db = os.path.join(tmp_dir, "old_" + DB_NAME)
    old_files = os.path.join(tmp_dir, "old_" + FILES_DIR)
    reg.close()
    moved_files = moved_db = False
    try:
        try:
            if os.path.exists(reg.files_dir):
                os.replace(reg.files_dir, old_files)
                moved_files = True
        except OSError as e:
            raise ArchiveError("Не удалось заменить папку с файлами. Закройте открытые документы "
                               f"реестра (Word, PDF) и повторите.\n{e}") from e
        os.replace(new_files, reg.files_dir)
        if os.path.exists(reg.db_path):
            os.replace(reg.db_path, old_db)
            moved_db = True
        shutil.copy2(new_db, reg.db_path)
    except Exception:
        # откат: возвращаем прежние данные
        if moved_db:
            os.replace(old_db, reg.db_path)
        if moved_files:
            if os.path.exists(reg.files_dir):
                shutil.rmtree(reg.files_dir, ignore_errors=True)
            os.replace(old_files, reg.files_dir)
        raise
    finally:
        os.makedirs(reg.files_dir, exist_ok=True)
        reg._open()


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
    # дата из будущего (часы переводили назад) — считаем, что копия нужна
    return last is None or last > now or (now - last) >= dt.timedelta(days=days)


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
