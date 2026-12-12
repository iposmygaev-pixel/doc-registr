"""Своё поле «Список»."""
import pytest

from docreg import importer as im
from docreg.storage import RegistryError, field_options

from conftest import make_values


def test_list_field_options(reg):
    with pytest.raises(RegistryError, match="вариант"):
        reg.save_field(None, "Отдел", "list", None, "  \n ")
    fid = reg.save_field(None, "Отдел", "list", None, "Кадры\n бухгалтерия \nкадры\n\nIT")
    (f,) = reg.fields(all_types=True)
    assert field_options(f) == ["Кадры", "бухгалтерия", "IT"]
    reg.save_field(fid, "Подразделение", "list", None)            # варианты не переданы — прежние
    assert field_options(reg.fields(all_types=True)[0]) == ["Кадры", "бухгалтерия", "IT"]
    reg.save_field(fid, "Подразделение", "text", None)            # смена типа значения не теряет
    assert field_options(reg.fields(all_types=True)[0]) == ["Кадры", "бухгалтерия", "IT"]
    assert field_options({"name": "x"}) == []


def test_list_value_saved_as_text(reg, type_ids):
    fid = reg.save_field(None, "Отдел", "list", None, ["Кадры", "IT"])
    doc_id = reg.save_document(None, make_values(type_ids["Приказ"], "П-1"), {fid: "IT"})
    assert reg.document(doc_id).custom == {fid: "IT"}


def test_import_list_values(reg, type_ids):
    fid = reg.save_field(None, "Отдел", "list", None, ["Кадры", "IT"])
    assert im.custom_value("list", "кадры", ["Кадры", "IT"]) == ("Кадры", True)
    assert im.custom_value("list", "Склад", ["Кадры", "IT"]) == ("Склад", False)
    rows = [["Номер", "Отдел"], ["1", "it"], ["2", "Склад"]]
    plan = im.prepare(reg, rows, 0, ["number", f"custom:{fid}"], default_type_id=type_ids["Приказ"])
    assert [it["custom"] for it in plan.items] == [{fid: "IT"}, {fid: "Склад"}]
    assert [str(p) for p in plan.warnings] == [
        "Строка 3: «Отдел»: значения «Склад» нет в списке вариантов, записано как есть"]
