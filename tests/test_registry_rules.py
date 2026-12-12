"""Проверки данных, целостность базы, пути файлов, выборки для интерфейса."""
import datetime as dt
import os
import sqlite3

import pytest

from docreg import status as st
from docreg.storage import (
    FILTER_VALID, ROLE_ATTACH, ROLE_SIGNED, ROLE_SOURCE, SCHEMA_VERSION, Registry, RegistryError,
    filter_documents, reminders,
)

from conftest import make_values

TODAY = dt.date(2026, 12, 12)


# ---------------------------------------------------------------- проверка значений
@pytest.mark.parametrize("bad", [
    {"number": "  "},
    {"type_id": 9999},
    {"term_days": 0},
    {"term_days": -5},
    {"term_days": "много"},
    {"term_days": 40000},
    {"sign_date": "31.12.2026"},
    {"cancel_date": "завтра"},
    {"cancelled_by": 9999},
])
def test_invalid_values_rejected(reg, type_ids, bad):
    v = make_values(type_ids["Приказ"], "П-1", "2026-01-01", 30)
    v.update(bad)
    with pytest.raises(RegistryError):
        reg.save_document(None, v, {})
    assert reg.documents() == []


def test_values_normalized(reg, type_ids):
    v = make_values(type_ids["Приказ"], "  П-1 ", "2026-01-01", "30",
                    subject=None, responsible="  Иванов ", cancel_date="")
    d = reg.document(reg.save_document(None, v, {}))
    assert d.number == "П-1" and d.term_days == 30 and d.subject == ""
    assert d.responsible == "Иванов" and d.cancel_date is None


def test_missing_keys_rejected(reg, type_ids):
    with pytest.raises(RegistryError):
        reg.save_document(None, {"type_id": type_ids["Приказ"], "number": "1"}, {})


def test_cannot_cancel_itself(reg, type_ids):
    t = type_ids["Приказ"]
    a = reg.save_document(None, make_values(t, "П-1", "2026-01-01"), {})
    with pytest.raises(RegistryError):
        reg.save_document(a, make_values(t, "П-1", "2026-01-01", cancelled_by=a), {})


def test_cancel_cycle_rejected(reg, type_ids):
    t = type_ids["Приказ"]
    a = reg.save_document(None, make_values(t, "П-1", "2026-01-01"), {})
    b = reg.save_document(None, make_values(t, "П-2", "2026-02-01"), {})
    c = reg.save_document(None, make_values(t, "П-3", "2026-03-01", cancelled_by=b), {})
    reg.save_document(b, make_values(t, "П-2", "2026-02-01", cancelled_by=a), {})
    # a ← b ← c: если a отменить документом c, получится круг
    with pytest.raises(RegistryError):
        reg.save_document(a, make_values(t, "П-1", "2026-01-01", cancelled_by=c), {})
    assert reg.document(a).cancelled_by is None


def test_update_missing_document(reg, type_ids):
    with pytest.raises(RegistryError):
        reg.save_document(12345, make_values(type_ids["Приказ"], "П-1"), {})


def test_save_is_atomic(reg, type_ids):
    """Ошибка в своих полях не должна оставлять половину документа в базе."""
    with pytest.raises(sqlite3.IntegrityError):
        reg.save_document(None, make_values(type_ids["Приказ"], "П-1"), {999: "нет такого поля"})
    reg.set_setting("x", 1)   # раньше этот commit сохранял «висящий» документ
    assert reg.documents() == []
    assert reg.con.execute("SELECT COUNT(*) FROM history").fetchone()[0] == 0


def test_update_keeps_history_and_custom(reg, type_ids):
    t = type_ids["Приказ"]
    fid = reg.save_field(None, "Подразделение", "text", None)
    doc_id = reg.save_document(None, make_values(t, "П-1"), {fid: "ОТК"})
    reg.save_document(doc_id, make_values(t, "П-1", "2026-01-01", 10), {fid: "  "}, "Дата")
    d = reg.document(doc_id)
    assert d.custom == {} and d.sign_date == "2026-01-01"
    assert [h["action"] for h in reg.history(doc_id)] == ["Изменён", "Создан"]


# ---------------------------------------------------------------- виды и поля
def test_type_names_unique_case_insensitive(reg):
    with pytest.raises(RegistryError):
        reg.add_type("приказ")
    with pytest.raises(RegistryError):
        reg.add_type("   ")
    tid = reg.add_type("  Акт  ")
    assert any(t["id"] == tid and t["name"] == "Акт" for t in reg.types())
    reg.rename_type(tid, "АКТ")           # сам себе не мешает
    with pytest.raises(RegistryError):
        reg.rename_type(tid, "Письмо")


def test_delete_type_with_documents_refused(reg, type_ids):
    t = type_ids["Письмо"]
    reg.save_document(None, make_values(t, "1"), {})
    with pytest.raises(RegistryError):
        reg.delete_type(t)
    assert any(x["id"] == t for x in reg.types())


def test_delete_type_removes_its_fields(reg):
    tid = reg.add_type("Акт")
    reg.save_field(None, "Объект", "text", tid)
    reg.save_field(None, "Общее", "text", None)
    reg.delete_type(tid)
    assert [f["name"] for f in reg.fields(all_types=True)] == ["Общее"]


def test_field_validation(reg):
    with pytest.raises(RegistryError):
        reg.save_field(None, "", "text", None)
    with pytest.raises(RegistryError):
        reg.save_field(None, "Сумма", "money", None)
    with pytest.raises(RegistryError):
        reg.save_field(None, "Сумма", "number", 9999)


def test_reorder(reg):
    ids = [t["id"] for t in reg.types()]
    reg.reorder("doc_types", list(reversed(ids)))
    assert [t["id"] for t in reg.types()] == list(reversed(ids))
    with pytest.raises(ValueError):
        reg.reorder("documents; DROP TABLE documents", ids)


# ---------------------------------------------------------------- чтение
def test_document_loads_single_and_cancel_label(reg, type_ids):
    t = type_ids["Приказ"]
    new = reg.save_document(None, make_values(t, "П-45", "2026-03-10"), {})
    old = reg.save_document(None, make_values(t, "П-07", "2025-05-15", cancelled_by=new), {})
    d = reg.document(old)
    assert d.cancelled_by_label == "Приказ № П-45 от 10.03.2026"
    assert reg.document(999) is None
    assert reg.cancels_of(old) == []


def test_cancel_other_label_and_status(reg, type_ids):
    t = type_ids["Приказ"]
    doc_id = reg.save_document(None, make_values(t, "П-1", "2026-01-01", cancel_other="Приказ министерства № 5"), {})
    d = reg.document(doc_id)
    assert d.status == st.STATUS_CANCELLED and d.cancelled_by_label == "Приказ министерства № 5"


def test_null_text_columns_read_as_empty(reg, type_ids):
    reg.con.execute("INSERT INTO documents(type_id, number, subject, responsible, note, cancel_other) "
                    "VALUES (?, 'X', NULL, NULL, NULL, NULL)", (type_ids["Приказ"],))
    reg.con.commit()
    d = reg.documents()[0]
    assert d.subject == "" and d.note == "" and d.status == st.STATUS_DRAFT
    assert filter_documents([d], query="x") == [d]


def test_status_uses_warn_days_setting(reg, type_ids):
    doc_id = reg.save_document(None, make_values(type_ids["Приказ"], "П-1", "2026-11-12", 40), {})
    assert reg.document(doc_id, today=TODAY).status == st.STATUS_EXPIRING     # осталось 10 дн.
    reg.set_setting("warn_days", 5)
    assert reg.document(doc_id, today=TODAY).status == st.STATUS_ACTIVE
    reg.set_setting("warn_days", "abc")
    assert reg.warn_days == 14


def test_find_number_case_insensitive(reg, type_ids):
    t = type_ids["Приказ"]
    a = reg.save_document(None, make_values(t, "П-1а"), {})
    assert reg.find_number(t, " п-1А ").id == a
    assert reg.find_number(t, "п-1а", exclude_id=a) is None
    assert reg.find_number(type_ids["Письмо"], "П-1а") is None
    assert reg.find_number(t, "") is None


def test_responsibles(reg, type_ids):
    t = type_ids["Приказ"]
    for n, r in (("1", "Петров"), ("2", "иванов"), ("3", "Петров"), ("4", "")):
        reg.save_document(None, make_values(t, n, responsible=r), {})
    assert reg.responsibles() == ["иванов", "Петров"]


# ---------------------------------------------------------------- файлы
def test_attach_name_collisions_and_paths(reg, type_ids, tmp_path):
    src = tmp_path / "a.docx"
    src.write_text("1")
    doc_id = reg.save_document(None, make_values(type_ids["Приказ"], "П-1"), {})
    reg.attach(doc_id, ROLE_ATTACH, str(src))
    reg.attach(doc_id, ROLE_ATTACH, str(src))
    reg.attach(doc_id, ROLE_SOURCE, str(src))
    names = sorted(os.path.basename(reg.abs_path(f)) for f in reg.document(doc_id).files)
    assert names == ["a (2).docx", "a.docx", "исходник_a.docx"]
    for f in reg.document(doc_id).files:
        assert "\\" not in f["stored_path"]          # в базе всегда «/»


def test_attach_errors(reg, type_ids, tmp_path):
    doc_id = reg.save_document(None, make_values(type_ids["Приказ"], "П-1"), {})
    with pytest.raises(FileNotFoundError):
        reg.attach(doc_id, ROLE_SOURCE, str(tmp_path / "нет.docx"))
    src = tmp_path / "a.pdf"
    src.write_text("x")
    with pytest.raises(RegistryError):
        reg.attach(doc_id, "unknown", str(src))
    with pytest.raises(RegistryError):
        reg.attach(9999, ROLE_SIGNED, str(src))
    assert not os.path.exists(os.path.join(reg.files_dir, "9999"))


def test_file_of_returns_latest(reg, type_ids, tmp_path):
    src = tmp_path / "a.pdf"
    src.write_text("x")
    doc_id = reg.save_document(None, make_values(type_ids["Приказ"], "П-1"), {})
    reg.attach(doc_id, ROLE_SIGNED, str(src))
    second = reg.attach(doc_id, ROLE_SIGNED, str(src))
    assert reg.document(doc_id).file_of(ROLE_SIGNED)["id"] == second


def test_windows_paths_open_on_mac(tmp_path):
    """База с путями вида files\\1\\x.pdf (записана на Windows) читается на любом компьютере."""
    data = tmp_path / "data"
    reg = Registry(data_dir=str(data))
    tid = reg.types()[0]["id"]
    doc_id = reg.save_document(None, make_values(tid, "1"), {})
    os.makedirs(data / "files" / str(doc_id))
    (data / "files" / str(doc_id) / "x.pdf").write_text("pdf")
    reg.con.execute("INSERT INTO files(doc_id, role, orig_name, stored_path) VALUES (?,?,?,?)",
                    (doc_id, ROLE_SIGNED, "x.pdf", f"files\\{doc_id}\\x.pdf"))
    reg.con.execute("PRAGMA user_version = 0")          # база старой версии
    reg.con.commit()
    f = reg.document(doc_id).file_of(ROLE_SIGNED)
    assert os.path.exists(reg.abs_path(f))               # чтение понимает оба разделителя
    reg.close()

    reg = Registry(data_dir=str(data))                   # миграция при открытии
    assert reg.document(doc_id).file_of(ROLE_SIGNED)["stored_path"] == f"files/{doc_id}/x.pdf"
    assert reg.con.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    reg.close()


def test_remove_file_never_deletes_outside_files_dir(reg, type_ids, tmp_path):
    """Путь из чужой (импортированной) базы не должен удалить файл вне папки files."""
    victim = tmp_path / "важный.txt"
    victim.write_text("не трогать")
    doc_id = reg.save_document(None, make_values(type_ids["Приказ"], "П-1"), {})
    with reg.con:
        fid = reg.con.execute("INSERT INTO files(doc_id, role, orig_name, stored_path) VALUES (?,?,?,?)",
                              (doc_id, ROLE_ATTACH, "x", "../../важный.txt")).lastrowid
    reg.remove_file(fid)
    assert victim.exists()
    assert reg.document(doc_id).files == []


def test_delete_document_removes_everything(reg, type_ids, tmp_path):
    src = tmp_path / "a.pdf"
    src.write_text("x")
    fid = reg.save_field(None, "Поле", "text", None)
    doc_id = reg.save_document(None, make_values(type_ids["Приказ"], "П-1"), {fid: "1"})
    reg.attach(doc_id, ROLE_SIGNED, str(src))
    reg.trash_document(doc_id)
    reg.purge_document(doc_id)
    for table in ("documents", "files", "history", "custom_values"):
        assert reg.con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
    assert not os.path.exists(os.path.join(reg.files_dir, str(doc_id)))


def test_daily_backup_keeps_last(tmp_path):
    data = tmp_path / "data"
    Registry(data_dir=str(data)).close()
    bdir = data / "backup"
    bdir.mkdir(exist_ok=True)
    for i in range(20):
        (bdir / f"registry_2000{i + 1:04d}.db").write_text("x")
    (bdir / "registry_notes.txt").write_text("x")          # чужой файл не трогаем
    Registry(data_dir=str(data)).close()
    dbs = [n for n in os.listdir(bdir) if n.endswith(".db")]
    assert len(dbs) == 15
    assert (bdir / "registry_notes.txt").exists()


# ---------------------------------------------------------------- фильтр и напоминание
@pytest.fixture
def sample(reg, type_ids):
    t, p = type_ids["Приказ"], type_ids["Письмо"]
    reg.save_document(None, make_values(t, "П-1", "2026-11-12", 40, subject="Об отпуске"), {})   # истекает
    reg.save_document(None, make_values(t, "П-2", "2026-01-01", 30), {})                         # истёк давно
    reg.save_document(None, make_values(t, "П-3", "2026-11-01", 30, responsible="Иванов"), {})   # истёк 01.12
    reg.save_document(None, make_values(p, "ПС-1", "2026-12-01"), {})                            # бессрочный
    reg.save_document(None, make_values(p, "ПС-2"), {})                                          # не подписан
    return reg.documents(today=TODAY)


def test_filter_documents(sample, type_ids):
    assert len(filter_documents(sample)) == 5
    assert {d.number for d in filter_documents(sample, type_ids["Письмо"])} == {"ПС-1", "ПС-2"}
    assert [d.number for d in filter_documents(sample, query="отпуск")] == ["П-1"]
    assert [d.number for d in filter_documents(sample, query="ИВАНОВ п-3")] == ["П-3"]
    assert {d.number for d in filter_documents(sample, status=FILTER_VALID)} == {"П-1", "ПС-1"}
    assert [d.number for d in filter_documents(sample, status=st.STATUS_DRAFT)] == ["ПС-2"]


def test_reminders(sample):
    expiring, recent = reminders(sample)
    assert [d.number for d in expiring] == ["П-1"]
    assert [d.number for d in recent] == ["П-3"]        # П-2 истёк больше 30 дней назад
