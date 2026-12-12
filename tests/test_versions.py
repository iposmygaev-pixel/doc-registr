"""Прежние версии исходника и подписанного PDF."""
import os
import sqlite3

import pytest

from docreg import archive, storage
from docreg.storage import ROLE_ATTACH, ROLE_SIGNED, ROLE_SOURCE, Registry, RegistryError

from conftest import make_values


def _file(tmp_path, name, text):
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return str(p)


@pytest.fixture
def doc_id(reg, type_ids):
    return reg.save_document(None, make_values(type_ids["Приказ"], "П-1"), {})


def test_replacing_keeps_previous_version(reg, doc_id, tmp_path):
    first = reg.attach(doc_id, ROLE_SIGNED, _file(tmp_path, "скан.pdf", "v1"))
    second = reg.attach(doc_id, ROLE_SIGNED, _file(tmp_path, "скан.pdf", "v2"))
    d = reg.document(doc_id)
    assert d.file_of(ROLE_SIGNED)["id"] == second
    (old,) = d.versions(ROLE_SIGNED)
    assert old["id"] == first and old["replaced_at"] and old["replaced_by"]
    assert open(reg.abs_path(old), encoding="utf-8").read() == "v1"
    assert open(reg.abs_path(d.file_of(ROLE_SIGNED)), encoding="utf-8").read() == "v2"
    h = reg.history(doc_id)[0]
    assert h["action"] == "Файл заменён" and "прежняя версия сохранена" in h["details"]


def test_versions_per_role_and_order(reg, doc_id, tmp_path):
    for i in range(3):
        reg.attach(doc_id, ROLE_SOURCE, _file(tmp_path, f"v{i}.docx", str(i)))
    reg.attach(doc_id, ROLE_SIGNED, _file(tmp_path, "a.pdf", "x"))
    d = reg.document(doc_id)
    assert [f["orig_name"] for f in d.versions(ROLE_SOURCE)] == ["v1.docx", "v0.docx"]   # новые первыми
    assert d.versions(ROLE_SIGNED) == []
    assert len(d.current_files) == 2 and len(d.files) == 4


def test_attachments_are_not_versioned(reg, doc_id, tmp_path):
    reg.attach(doc_id, ROLE_ATTACH, _file(tmp_path, "a.xlsx", "1"))
    reg.attach(doc_id, ROLE_ATTACH, _file(tmp_path, "b.xlsx", "2"))
    d = reg.document(doc_id)
    assert d.versions() == [] and len(d.current_files) == 2


def test_make_current(reg, doc_id, tmp_path):
    first = reg.attach(doc_id, ROLE_SOURCE, _file(tmp_path, "a.docx", "1"))
    second = reg.attach(doc_id, ROLE_SOURCE, _file(tmp_path, "b.docx", "2"))
    reg.make_current(first)
    d = reg.document(doc_id)
    assert d.file_of(ROLE_SOURCE)["id"] == first
    assert [f["id"] for f in d.versions(ROLE_SOURCE)] == [second]
    assert reg.history(doc_id)[0]["action"] == "Возвращена прежняя версия файла"
    with pytest.raises(RegistryError):
        reg.make_current(first)            # уже текущий


def test_make_current_refused_in_trash(reg, doc_id, tmp_path):
    first = reg.attach(doc_id, ROLE_SOURCE, _file(tmp_path, "a.docx", "1"))
    reg.attach(doc_id, ROLE_SOURCE, _file(tmp_path, "b.docx", "2"))
    reg.trash_document(doc_id)
    with pytest.raises(RegistryError, match="корзин"):
        reg.make_current(first)


def test_delete_version(reg, doc_id, tmp_path):
    first = reg.attach(doc_id, ROLE_SIGNED, _file(tmp_path, "a.pdf", "1"))
    reg.attach(doc_id, ROLE_SIGNED, _file(tmp_path, "b.pdf", "2"))
    path = reg.abs_path(reg.document(doc_id).versions()[0])
    reg.remove_file(first)
    assert reg.document(doc_id).versions() == [] and not os.path.exists(path)
    assert reg.history(doc_id)[0]["action"] == "Прежняя версия файла удалена"


def test_versions_are_checked_and_archived(reg, doc_id, tmp_path):
    reg.attach(doc_id, ROLE_SIGNED, _file(tmp_path, "a.pdf", "1"))
    reg.attach(doc_id, ROLE_SIGNED, _file(tmp_path, "a.pdf", "2"))
    assert reg.check_files().ok                       # прежняя версия не «лишний» файл
    path = str(tmp_path / "a.zip")
    assert archive.export_archive(reg, path)["files"] == 2
    other = Registry(data_dir=str(tmp_path / "other"))
    archive.import_archive(other, path)
    d = other.document(doc_id)
    assert len(d.versions(ROLE_SIGNED)) == 1
    assert open(other.abs_path(d.versions()[0]), encoding="utf-8").read() == "1"
    other.close()


def test_migration_adds_version_columns(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    con = sqlite3.connect(data / "registry.db")
    con.execute("CREATE TABLE files (id INTEGER PRIMARY KEY, doc_id INTEGER NOT NULL, role TEXT NOT NULL, "
                "orig_name TEXT NOT NULL, stored_path TEXT NOT NULL, added_at TEXT, added_by TEXT)")
    con.execute("PRAGMA user_version = 2")
    con.commit()
    con.close()
    reg = Registry(data_dir=str(data))
    assert reg._has_column("files", "replaced_at") and reg._has_column("files", "replaced_by")
    assert reg.con.execute("PRAGMA user_version").fetchone()[0] == storage.SCHEMA_VERSION
    reg.close()
