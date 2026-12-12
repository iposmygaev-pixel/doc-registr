"""Корзина: перенос, восстановление, окончательное удаление, журнал, автоочистка, миграция."""
import datetime as dt
import os
import sqlite3
import zipfile

import pytest

from docreg import archive
from docreg import status as st
from docreg.storage import ROLE_SIGNED, SCHEMA_VERSION, Registry, RegistryError

from conftest import make_values


@pytest.fixture
def doc_with_file(reg, type_ids, tmp_path):
    src = tmp_path / "скан.pdf"
    src.write_text("pdf")
    doc_id = reg.save_document(None, make_values(type_ids["Приказ"], "П-1", "2026-01-01", subject="Об отпуске"), {})
    reg.attach(doc_id, ROLE_SIGNED, str(src))
    return doc_id


def test_trash_hides_and_restore_returns(reg, doc_with_file):
    reg.trash_document(doc_with_file)
    assert reg.documents() == []
    assert [d.id for d in reg.trash()] == [doc_with_file] and reg.trash_count() == 1
    d = reg.document(doc_with_file)
    assert d.in_trash and d.deleted_by
    assert os.path.exists(reg.abs_path(d.file_of(ROLE_SIGNED)))      # файлы на месте

    reg.restore_document(doc_with_file)
    d = reg.document(doc_with_file)
    assert not d.in_trash and d.deleted_by is None and reg.trash_count() == 0
    assert [h["action"] for h in reg.history(doc_with_file)][:2] == ["Восстановлен из корзины",
                                                                     "Перемещён в корзину"]


def test_trash_twice_is_harmless(reg, doc_with_file):
    reg.trash_document(doc_with_file)
    reg.trash_document(doc_with_file)
    assert sum(h["action"] == "Перемещён в корзину" for h in reg.history(doc_with_file)) == 1
    with pytest.raises(RegistryError):
        reg.trash_document(9999)


def test_restore_only_from_trash(reg, doc_with_file):
    with pytest.raises(RegistryError):
        reg.restore_document(doc_with_file)


def test_trashed_document_is_read_only(reg, type_ids, doc_with_file, tmp_path):
    reg.trash_document(doc_with_file)
    with pytest.raises(RegistryError, match="корзин"):
        reg.save_document(doc_with_file, make_values(type_ids["Приказ"], "П-1"), {})
    src = tmp_path / "a.docx"
    src.write_text("x")
    with pytest.raises(RegistryError, match="корзин"):
        reg.attach(doc_with_file, ROLE_SIGNED, str(src))


def test_cancelling_document_in_trash_stops_cancellation(reg, type_ids):
    t = type_ids["Приказ"]
    new = reg.save_document(None, make_values(t, "П-45", "2026-03-10"), {})
    old = reg.save_document(None, make_values(t, "П-07", "2025-05-15", cancelled_by=new), {})
    assert reg.document(old).status == st.STATUS_CANCELLED
    assert [d.id for d in reg.cancels_of(new)] == [old]

    reg.trash_document(new)
    d = reg.document(old)
    assert d.status == st.STATUS_PERMANENT
    assert d.cancelled_by == new and d.cancelled_by_label.endswith("(в корзине)")

    reg.restore_document(new)
    assert reg.document(old).status == st.STATUS_CANCELLED


def test_trashed_document_not_cancelling_while_itself_in_trash(reg, type_ids):
    """Документ в корзине не отменяет других, а свой статус «Отменён» сохраняет."""
    t = type_ids["Приказ"]
    new = reg.save_document(None, make_values(t, "П-2", "2026-03-10"), {})
    old = reg.save_document(None, make_values(t, "П-1", "2025-05-15", cancelled_by=new), {})
    reg.trash_document(old)
    assert reg.trash()[0].status == st.STATUS_CANCELLED
    assert reg.cancels_of(new) == []


def test_trash_ignored_by_number_check_and_lists(reg, type_ids, doc_with_file):
    t = type_ids["Приказ"]
    reg.save_document(doc_with_file, make_values(t, "П-1", "2026-01-01", responsible="Иванов"), {})
    reg.trash_document(doc_with_file)
    assert reg.find_number(t, "П-1") is None
    assert reg.responsibles() == []


def test_purge_only_from_trash(reg, doc_with_file):
    with pytest.raises(RegistryError):
        reg.purge_document(doc_with_file)
    assert reg.document(doc_with_file) is not None
    reg.purge_document(12345)        # нет такого — ничего не происходит


def test_purge_removes_everything_and_logs(reg, type_ids, doc_with_file):
    t = type_ids["Приказ"]
    old = reg.save_document(None, make_values(t, "П-0", "2025-01-01", cancelled_by=doc_with_file), {})
    folder = os.path.join(reg.files_dir, str(doc_with_file))
    reg.trash_document(doc_with_file)
    reg.purge_document(doc_with_file)
    assert reg.document(doc_with_file) is None
    assert not os.path.exists(folder)
    assert reg.document(old).cancelled_by is None
    assert reg.con.execute("SELECT COUNT(*) FROM history WHERE doc_id=?", (doc_with_file,)).fetchone()[0] == 0
    log = reg.deletion_log()
    assert len(log) == 1
    assert log[0]["doc_label"] == "Приказ № П-1 от 01.01.2026"
    assert "файлов: 1" in log[0]["details"] and "вручную" in log[0]["details"]


def test_empty_trash(reg, type_ids):
    t = type_ids["Письмо"]
    ids = [reg.save_document(None, make_values(t, str(i)), {}) for i in range(3)]
    keep = reg.save_document(None, make_values(t, "оставить"), {})
    for i in ids:
        reg.trash_document(i)
    assert reg.empty_trash() == 3
    assert [d.id for d in reg.documents()] == [keep] and reg.trash() == []
    assert len(reg.deletion_log()) == 3


def test_purge_expired_trash(reg, type_ids):
    t = type_ids["Письмо"]
    a = reg.save_document(None, make_values(t, "старый"), {})
    b = reg.save_document(None, make_values(t, "свежий"), {})
    reg.trash_document(a)
    reg.trash_document(b)
    long_ago = (dt.datetime.now() - dt.timedelta(days=31)).strftime("%Y-%m-%d %H:%M:%S")
    with reg.con:
        reg.con.execute("UPDATE documents SET deleted_at=? WHERE id=?", (long_ago, a))
    assert reg.trash_expires(reg.document(a)) == (dt.datetime.now() - dt.timedelta(days=1)).date()
    assert reg.purge_expired_trash() == 1
    assert [d.id for d in reg.trash()] == [b]
    assert "автоматически" in reg.deletion_log()[0]["details"]


def test_purge_expired_disabled(reg, type_ids):
    a = reg.save_document(None, make_values(type_ids["Письмо"], "1"), {})
    reg.trash_document(a)
    reg.set_setting("trash_days", 0)
    assert reg.purge_expired_trash(now=dt.datetime.now() + dt.timedelta(days=9999)) == 0
    assert reg.trash_expires(reg.document(a)) is None
    reg.set_setting("trash_days", "abc")
    assert reg.trash_days == 30


def test_delete_type_with_trashed_documents(reg):
    tid = reg.add_type("Акт")
    doc_id = reg.save_document(None, make_values(tid, "1"), {})
    reg.trash_document(doc_id)
    with pytest.raises(RegistryError, match="в корзине: 1"):
        reg.delete_type(tid)
    reg.purge_document(doc_id)
    reg.delete_type(tid)


def test_new_document_does_not_inherit_stale_folder(reg, type_ids):
    """SQLite выдаёт новому документу номер удалённого; старые файлы не должны к нему попасть."""
    t = type_ids["Письмо"]
    doc_id = reg.save_document(None, make_values(t, "1"), {})
    reg.trash_document(doc_id)
    reg.purge_document(doc_id)
    stale = os.path.join(reg.files_dir, str(doc_id))
    os.makedirs(stale)                                     # как будто папку не удалось стереть
    with open(os.path.join(stale, "старый.pdf"), "w") as f:
        f.write("x")
    new_id = reg.save_document(None, make_values(t, "2"), {})
    assert new_id == doc_id
    assert not os.path.exists(os.path.join(stale, "старый.pdf"))
    lost = [os.path.join(r, n) for r, _, ns in os.walk(reg.lost_files_dir) for n in ns]
    assert [os.path.basename(p) for p in lost] == ["старый.pdf"]


# ---------------------------------------------------------------- миграция и архивы
OLD_DOCUMENTS = """CREATE TABLE documents (
    id INTEGER PRIMARY KEY, type_id INTEGER NOT NULL, number TEXT NOT NULL DEFAULT '',
    sign_date TEXT, term_days INTEGER, subject TEXT DEFAULT '', responsible TEXT DEFAULT '',
    note TEXT DEFAULT '', cancelled_by INTEGER, cancel_other TEXT DEFAULT '', cancel_date TEXT,
    locked INTEGER DEFAULT 0, created_at TEXT, updated_at TEXT)"""


def _old_db(path):
    """База версии 1.1.x: без столбцов корзины."""
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE doc_types (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, sort INTEGER DEFAULT 0)")
    con.execute("INSERT INTO doc_types(name) VALUES ('Приказ')")
    con.execute(OLD_DOCUMENTS)
    con.execute("INSERT INTO documents(type_id, number, sign_date) VALUES (1, 'П-1', '2026-01-01')")
    con.execute("PRAGMA user_version = 1")
    con.commit()
    con.close()


def test_migration_adds_trash_columns(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    _old_db(data / "registry.db")
    reg = Registry(data_dir=str(data))
    assert reg.con.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    d = reg.documents()[0]
    assert d.number == "П-1" and not d.in_trash
    reg.trash_document(d.id)
    assert reg.trash_count() == 1
    reg.close()
    reg = Registry(data_dir=str(data))                   # повторное открытие не ломает базу
    assert reg.trash_count() == 1
    reg.close()


def test_import_archive_from_old_version(reg, tmp_path):
    db = tmp_path / "old.db"
    _old_db(db)
    p = tmp_path / "old.zip"
    with zipfile.ZipFile(p, "w") as z:
        z.write(db, "registry.db")
        z.writestr("manifest.json", '{"format": 1, "app_version": "1.1.1"}')
    manifest, _ = archive.import_archive(reg, str(p))
    assert manifest["documents"] == 1
    assert [d.number for d in reg.documents()] == ["П-1"]


def test_archive_keeps_trash_and_counts_active(reg, type_ids, tmp_path):
    t = type_ids["Приказ"]
    reg.save_document(None, make_values(t, "1"), {})
    gone = reg.save_document(None, make_values(t, "2"), {})
    reg.trash_document(gone)
    path = str(tmp_path / "a.zip")
    m = archive.export_archive(reg, path)
    assert m["documents"] == 1 and m["format"] == archive.ARCHIVE_FORMAT == 3
    other = Registry(data_dir=str(tmp_path / "other"))
    manifest, _ = archive.import_archive(other, path)
    assert manifest["documents"] == 1
    assert [d.number for d in other.trash()] == ["2"]
    other.close()
