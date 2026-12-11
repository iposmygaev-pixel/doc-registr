import datetime as dt
import os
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
