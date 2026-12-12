import os

import pytest

from docreg import status as st
from docreg.storage import ROLE_ATTACH, ROLE_SIGNED, ROLE_SOURCE

from conftest import make_values


def test_default_types(reg):
    names = [t["name"] for t in reg.types()]
    assert "Служебная записка" in names and "Приказ" in names


def test_save_locks_and_logs(reg, type_ids):
    doc_id = reg.save_document(None, make_values(type_ids["Приказ"], "П-1", "2026-03-10"), {}, "П-1")
    d = reg.document(doc_id)
    assert d.locked == 1
    assert d.status == st.STATUS_PERMANENT
    assert [h["action"] for h in reg.history(doc_id)] == ["Создан"]


def test_cancel_by_other_document(reg, type_ids):
    t = type_ids["Приказ"]
    new = reg.save_document(None, make_values(t, "П-45", "2026-03-10"), {})
    old = reg.save_document(None, make_values(t, "П-07", "2025-05-15", cancelled_by=new,
                                              cancel_date="2026-03-10"), {})
    d = reg.document(old)
    assert d.status == st.STATUS_CANCELLED
    assert "П-45" in d.cancelled_by_label
    assert [x.id for x in reg.cancels_of(new)] == [old]


def test_delete_clears_cancel_reference(reg, type_ids):
    t = type_ids["Приказ"]
    new = reg.save_document(None, make_values(t, "П-45", "2026-03-10"), {})
    old = reg.save_document(None, make_values(t, "П-07", "2025-05-15", cancelled_by=new), {})
    reg.trash_document(new)
    assert reg.document(old).cancelled_by == new          # в корзине ссылка сохраняется
    reg.purge_document(new)
    assert reg.document(old).cancelled_by is None


def test_attach_copies_files(reg, type_ids, tmp_path):
    src = tmp_path / "СЗ-1.docx"
    src.write_text("x")
    pdf = tmp_path / "СЗ-1.pdf"
    pdf.write_text("y")
    doc_id = reg.save_document(None, make_values(type_ids["Служебная записка"], "СЗ-1"), {})
    reg.attach(doc_id, ROLE_SOURCE, str(src))
    reg.attach(doc_id, ROLE_SIGNED, str(pdf))
    reg.attach(doc_id, ROLE_ATTACH, str(pdf))
    d = reg.document(doc_id)
    assert len(d.files) == 3
    for f in d.files:
        assert os.path.exists(reg.abs_path(f))
    src.unlink()  # оригинал больше не нужен
    assert os.path.exists(reg.abs_path(d.file_of(ROLE_SOURCE)))
    reg.remove_file(d.file_of(ROLE_SIGNED)["id"])
    assert reg.document(doc_id).file_of(ROLE_SIGNED) is None


def test_custom_fields(reg, type_ids):
    t = type_ids["Служебная записка"]
    reg.save_field(None, "Подразделение", "text", None)
    reg.save_field(None, "Адресат", "text", t)
    common, own = [f["id"] for f in reg.fields(all_types=True)]
    assert [f["name"] for f in reg.fields(type_ids["Приказ"])] == ["Подразделение"]
    doc_id = reg.save_document(None, make_values(t, "СЗ-2"), {common: "ОТК", own: "Главному инженеру"})
    assert reg.document(doc_id).custom == {common: "ОТК", own: "Главному инженеру"}
    reg.delete_field(own)
    assert reg.document(doc_id).custom == {common: "ОТК"}


def test_warn_days_setting(reg, type_ids):
    reg.set_setting("warn_days", 30)
    assert reg.warn_days == 30


def test_daily_backup(tmp_path):
    from docreg.storage import Registry
    data = tmp_path / "data"
    Registry(data_dir=str(data)).con.close()
    Registry(data_dir=str(data)).con.close()
    assert len(os.listdir(data / "backup")) == 1


def test_field_names_are_unique(reg, type_ids):
    from docreg.storage import RegistryError
    fid = reg.save_field(None, "Сумма", "number", None)
    with pytest.raises(RegistryError, match="уже есть"):
        reg.save_field(None, " сумма ", "text", type_ids["Приказ"])
    reg.save_field(fid, "Сумма", "text", None)          # то же поле можно сохранить под своим именем


def test_newer_database_is_not_opened(tmp_path):
    import sqlite3
    from docreg.storage import SCHEMA_VERSION, Registry, RegistryError
    data = tmp_path / "data"
    Registry(data_dir=str(data)).close()
    con = sqlite3.connect(data / "registry.db")
    con.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    con.commit()
    con.close()
    with pytest.raises(RegistryError, match="более новой версией"):
        Registry(data_dir=str(data))


def test_type_change_drops_values_of_foreign_fields(reg, type_ids):
    t, p = type_ids["Приказ"], type_ids["Письмо"]
    f_all = reg.save_field(None, "Отдел", "text", None)
    f_order = reg.save_field(None, "Основание", "text", t)
    doc_id = reg.save_document(None, make_values(t, "1"), {f_all: "Кадры", f_order: "служебная записка"})
    reg.save_document(doc_id, make_values(p, "1"), {f_all: "Кадры"})
    assert reg.document(doc_id).custom == {f_all: "Кадры"}
