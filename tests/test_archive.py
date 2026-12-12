import datetime as dt
import os
import sqlite3
import zipfile

import pytest

from docreg import archive
from docreg.storage import ROLE_SOURCE, Registry

from conftest import make_values


def _fill(reg, type_ids, tmp_path):
    src = tmp_path / "СЗ-1.docx"
    src.write_text("исходник")
    doc_id = reg.save_document(None, make_values(type_ids["Служебная записка"], "СЗ-1", "2026-11-01", 30), {})
    reg.attach(doc_id, ROLE_SOURCE, str(src))
    return doc_id


def test_export_contains_db_and_files(reg, type_ids, tmp_path):
    _fill(reg, type_ids, tmp_path)
    path = tmp_path / "out" / "a.zip"
    m = archive.export_archive(reg, str(path))
    assert m["documents"] == 1 and m["files"] == 1
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
    assert "registry.db" in names and "manifest.json" in names
    assert any(n.startswith("files/") for n in names)


def test_restore_on_other_device(reg, type_ids, tmp_path):
    _fill(reg, type_ids, tmp_path)
    path = str(tmp_path / "a.zip")
    archive.export_archive(reg, path)

    other = Registry(data_dir=str(tmp_path / "other"))   # «другой компьютер»
    other.set_setting("backup_dir", "/my/local/folder")
    manifest, safety = archive.import_archive(other, path)
    assert manifest["documents"] == 1
    assert os.path.exists(safety)
    d = other.documents()[0]
    assert d.number == "СЗ-1"
    f = d.file_of(ROLE_SOURCE)
    assert open(other.abs_path(f), encoding="utf-8").read() == "исходник"
    # локальные настройки резервного копирования не перезаписаны
    assert other.setting("backup_dir") == "/my/local/folder"
    other.close()


def test_restore_replaces_existing_data(reg, type_ids, tmp_path):
    path = str(tmp_path / "empty.zip")
    archive.export_archive(reg, path)          # пустой реестр
    _fill(reg, type_ids, tmp_path)
    archive.import_archive(reg, path)
    assert reg.documents() == []
    assert os.listdir(reg.files_dir) == []


def test_reject_not_zip(tmp_path):
    p = tmp_path / "x.zip"
    p.write_text("не архив")
    with pytest.raises(archive.ArchiveError):
        archive.read_manifest(str(p))


def test_reject_path_traversal(tmp_path):
    p = tmp_path / "evil.zip"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("registry.db", "x")
        z.writestr("../evil.txt", "x")
    with pytest.raises(archive.ArchiveError):
        archive.read_manifest(str(p))


def test_reject_without_db(tmp_path):
    p = tmp_path / "nodb.zip"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("files/1/a.txt", "x")
    with pytest.raises(archive.ArchiveError):
        archive.read_manifest(str(p))


def test_reject_broken_db(reg, tmp_path):
    p = tmp_path / "bad.zip"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("registry.db", "это не база")
    with pytest.raises(archive.ArchiveError):
        archive.import_archive(reg, str(p))
    assert reg.documents() == []      # реестр остался рабочим


def test_backup_due_and_prune(reg, tmp_path):
    reg.set_setting("backup_dir", str(tmp_path / "bk"))
    reg.set_setting("backup_keep", 2)
    assert archive.backup_due(reg)
    archive.run_backup(reg)
    assert not archive.backup_due(reg)
    assert archive.backup_due(reg, now=dt.datetime.now() + dt.timedelta(days=8))
    folder = tmp_path / "bk"
    for i in range(3):
        (folder / f"docreg_2000-01-0{i + 1}_000000.zip").write_text("x")
    archive.prune(str(folder), 2)
    assert len(os.listdir(folder)) == 2


def test_backup_disabled(reg):
    reg.set_setting("backup_every_days", 0)
    assert not archive.backup_due(reg)


def test_unavailable_backup_dir_falls_back(reg, tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    reg.set_setting("backup_dir", str(blocker / "sub"))
    assert archive.backup_dir(reg) == reg.backup_dir


# ---------------------------------------------------------------- дополнительные проверки
def _zip(path, entries):
    with zipfile.ZipFile(path, "w") as z:
        for name, data in entries.items():
            z.writestr(name, data)
    return str(path)


@pytest.mark.parametrize("name", [
    "files/1/a.txt:stream",      # альтернативный поток NTFS
    "C:/Windows/a.txt",
    "/etc/passwd",
    "files/../../a.txt",
    "other/a.txt",               # посторонняя папка
])
def test_reject_bad_names(tmp_path, name):
    p = _zip(tmp_path / "bad.zip", {"registry.db": "x", name: "x"})
    with pytest.raises(archive.ArchiveError):
        archive.read_manifest(p)


@pytest.mark.parametrize("manifest", ["[1, 2]", "не json", b"\xff\xfe"])
def test_reject_broken_manifest(tmp_path, manifest):
    p = _zip(tmp_path / "m.zip", {"registry.db": "x", "manifest.json": manifest})
    with pytest.raises(archive.ArchiveError):
        archive.read_manifest(p)


def test_reject_newer_format(tmp_path):
    p = _zip(tmp_path / "new.zip", {"registry.db": "x",
                                    "manifest.json": '{"format": 99, "app_version": "9.0"}'})
    with pytest.raises(archive.ArchiveError, match="более новой"):
        archive.read_manifest(p)


def test_manifest_without_description(tmp_path):
    p = _zip(tmp_path / "old.zip", {"registry.db": "x", "files/1/a.pdf": "x", "files/1/": ""})
    assert archive.read_manifest(p) == {"format": None, "files": 1}


def test_reject_db_without_documents_table(reg, tmp_path):
    db = tmp_path / "other.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE t(x)")
    con.commit()
    con.close()
    p = _zip(tmp_path / "x.zip", {"registry.db": db.read_bytes()})
    with pytest.raises(archive.ArchiveError):
        archive.import_archive(reg, p)


def test_manifest_document_count_comes_from_db(reg, type_ids, tmp_path):
    _fill(reg, type_ids, tmp_path)
    src = str(tmp_path / "a.zip")
    archive.export_archive(reg, src)
    path = str(tmp_path / "b.zip")
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(path, "w") as zout:   # подменённое описание
        for name in zin.namelist():
            if name != "manifest.json":
                zout.writestr(name, zin.read(name))
        zout.writestr("manifest.json", '{"format": 1, "documents": 500}')
    other = Registry(data_dir=str(tmp_path / "other"))
    manifest, _ = archive.import_archive(other, path)
    assert manifest["documents"] == 1
    other.close()


def test_failed_swap_keeps_current_data(reg, type_ids, tmp_path, monkeypatch):
    """Если папку files не удалось убрать (открыт файл в Word), данные остаются прежними."""
    empty = str(tmp_path / "empty.zip")
    archive.export_archive(reg, empty)
    doc_id = _fill(reg, type_ids, tmp_path)

    real_replace = os.replace

    def locked(src, dst):
        if os.path.abspath(src) == os.path.abspath(reg.files_dir):
            raise PermissionError("файл открыт другой программой")
        return real_replace(src, dst)

    monkeypatch.setattr(archive.os, "replace", locked)
    with pytest.raises(archive.ArchiveError, match="Закройте"):
        archive.import_archive(reg, empty)
    d = reg.document(doc_id)
    assert d is not None and os.path.exists(reg.abs_path(d.file_of(ROLE_SOURCE)))


def test_failed_db_copy_rolls_back(reg, type_ids, tmp_path, monkeypatch):
    """Сбой на копировании базы возвращает прежние базу и файлы."""
    empty = str(tmp_path / "empty.zip")
    archive.export_archive(reg, empty)
    doc_id = _fill(reg, type_ids, tmp_path)

    def broken_copy(*a, **kw):
        raise OSError("диск переполнен")

    monkeypatch.setattr(archive.shutil, "copy2", broken_copy)
    with pytest.raises(OSError):
        archive.import_archive(reg, empty)
    d = reg.document(doc_id)
    assert d is not None and os.path.exists(reg.abs_path(d.file_of(ROLE_SOURCE)))
    leftovers = [n for n in os.listdir(reg.data_dir) if n.startswith("docreg_import_")]
    assert leftovers == []


def test_restore_twice_and_back(reg, type_ids, tmp_path):
    """Восстановление из страховочного архива возвращает данные до импорта."""
    _fill(reg, type_ids, tmp_path)
    empty_reg = Registry(data_dir=str(tmp_path / "empty"))
    empty = str(tmp_path / "empty.zip")
    archive.export_archive(empty_reg, empty)
    empty_reg.close()
    _, safety = archive.import_archive(reg, empty)
    assert reg.documents() == []
    archive.import_archive(reg, safety)
    d = reg.documents()[0]
    assert d.number == "СЗ-1" and os.path.exists(reg.abs_path(d.file_of(ROLE_SOURCE)))


def test_safety_archives_pruned(reg, tmp_path):
    path = str(tmp_path / "a.zip")
    archive.export_archive(reg, path)
    os.makedirs(reg.backup_dir, exist_ok=True)
    for i in range(archive.SAFETY_KEEP + 2):
        name = f"{archive.SAFETY_PREFIX}{archive.ARCHIVE_PREFIX}2000-01-0{i + 1}_000000.zip"
        (tmp_path / "data" / "backup" / name).write_text("x")
    archive.import_archive(reg, path)
    safety = [n for n in os.listdir(reg.backup_dir) if n.startswith(archive.SAFETY_PREFIX)]
    assert len(safety) == archive.SAFETY_KEEP


def test_export_into_files_dir_refused(reg):
    with pytest.raises(archive.ArchiveError):
        archive.export_archive(reg, os.path.join(reg.files_dir, "a.zip"))


def test_export_no_part_file_left_on_error(reg, tmp_path, monkeypatch):
    path = tmp_path / "a.zip"

    def boom(*a, **kw):
        raise OSError("нет места")

    monkeypatch.setattr(archive.os, "replace", boom)
    with pytest.raises(OSError):
        archive.export_archive(reg, str(path))
    assert os.listdir(tmp_path / "data") and not (tmp_path / "a.zip.part").exists()


def test_backup_due_with_clock_moved_back(reg):
    future = dt.datetime.now() + dt.timedelta(days=30)
    reg.set_setting("last_backup_at", future.strftime("%Y-%m-%d %H:%M:%S"))
    assert archive.backup_due(reg)
    reg.set_setting("last_backup_at", "мусор")
    assert archive.backup_due(reg)


def test_keep_count_and_every_days_defaults(reg):
    reg.set_setting("backup_keep", "abc")
    reg.set_setting("backup_every_days", "")
    assert archive.keep_count(reg) == archive.DEFAULT_KEEP
    assert archive.every_days(reg) == archive.DEFAULT_EVERY_DAYS
    reg.set_setting("backup_keep", -3)
    assert archive.keep_count(reg) == 1


def test_prune_only_own_prefix(tmp_path):
    for n in ("docreg_2000-01-01_000000.zip", "docreg_2000-01-02_000000.zip",
              "before_import_docreg_2000-01-01_000000.zip", "моё.zip"):
        (tmp_path / n).write_text("x")
    assert archive.prune(str(tmp_path), 1) == ["docreg_2000-01-01_000000.zip"]
    assert sorted(os.listdir(tmp_path)) == sorted(
        ["docreg_2000-01-02_000000.zip", "before_import_docreg_2000-01-01_000000.zip", "моё.zip"])
    assert archive.prune(str(tmp_path / "нет"), 1) == []


def test_archive_with_newer_database_is_refused(reg, type_ids, tmp_path):
    import sqlite3
    import zipfile
    from docreg.storage import SCHEMA_VERSION
    reg.save_document(None, make_values(type_ids["Приказ"], "П-1"), {})
    path = str(tmp_path / "a.zip")
    archive.export_archive(reg, path)
    db = tmp_path / "registry.db"
    with zipfile.ZipFile(path) as z:
        db.write_bytes(z.read("registry.db"))
        manifest = z.read("manifest.json")
    con = sqlite3.connect(db)
    con.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    con.commit()
    con.close()
    newer = str(tmp_path / "newer.zip")
    with zipfile.ZipFile(newer, "w") as z:
        z.write(db, "registry.db")
        z.writestr("manifest.json", manifest)
    with pytest.raises(archive.ArchiveError, match="более новой версией"):
        archive.import_archive(reg, newer)
    assert [d.number for d in reg.documents()] == ["П-1"]     # данные не тронуты, база открыта


def test_safety_copy_goes_to_backup_folder(reg, tmp_path):
    folder = tmp_path / "архивы"
    reg.set_setting("backup_dir", str(folder))
    path = archive.save_safety_copy(reg, archive.EXCEL_SAFETY_PREFIX)
    assert os.path.dirname(path) == str(folder)
