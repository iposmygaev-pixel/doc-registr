"""Загрузка документов из Excel и CSV."""
import datetime as dt

import pytest
from openpyxl import Workbook, load_workbook

from docreg import importer as im
from docreg import report
from docreg import status as st
from docreg.storage import RegistryError

from conftest import make_values


def _xlsx(path, rows, title="Лист1"):
    wb = Workbook()
    ws = wb.active
    ws.title = title
    for r in rows:
        ws.append(r)
    wb.save(path)
    return str(path)


def _plan(reg, rows, **kw):
    hr = im.find_header_row(rows, reg.fields(all_types=True))
    mapping = im.guess_mapping(rows[hr], reg.fields(all_types=True))
    return im.prepare(reg, rows, hr, mapping, **kw), mapping


# ---------------------------------------------------------------- значения
@pytest.mark.parametrize("value, expected", [
    (dt.datetime(2026, 3, 5, 10, 30), dt.date(2026, 3, 5)),
    (dt.date(2026, 3, 5), dt.date(2026, 3, 5)),
    (46086, dt.date(2026, 3, 5)),
    ("05.03.2026", dt.date(2026, 3, 5)),
    ("5.3.26", dt.date(2026, 3, 5)),
    ("05/03/2026", dt.date(2026, 3, 5)),
    ("2026-03-05", dt.date(2026, 3, 5)),
    ("05.03.2026 г.", dt.date(2026, 3, 5)),
    ("05.03.2026 12:00", dt.date(2026, 3, 5)),
    ("", None), (None, None),
])
def test_to_date(value, expected):
    assert im.to_date(value) == expected


@pytest.mark.parametrize("value", ["31.02.2026", "завтра", "2026", True])
def test_to_date_errors(value):
    with pytest.raises(ValueError):
        im.to_date(value)


def test_to_term():
    sign = dt.date(2026, 1, 31)
    assert im.to_term(30, sign) == (30, False)
    assert im.to_term(30.0, None) == (30, False)
    assert im.to_term("45 дней", None) == (45, False)
    assert im.to_term("1 месяц", sign) == (28, False)          # до 28.02.2026
    assert im.to_term("1 год", sign) == (365, False)
    assert im.to_term("2 года", dt.date(2024, 1, 1)) == (731, False)
    assert im.to_term("Бессрочно", None) == (None, True)
    assert im.to_term(None, None) == (None, False)
    with pytest.raises(LookupError):
        im.to_term("6 мес", None)
    for bad in ("полгода", "1.5 дня", 2.5):
        with pytest.raises(ValueError):
            im.to_term(bad, sign)


def test_custom_value():
    assert im.custom_value("number", 1234567.89) == ("1234567.89", True)
    assert im.custom_value("number", "1 234,5") == ("1234.5", True)
    assert im.custom_value("number", "около ста") == ("около ста", False)
    assert im.custom_value("date", "01.02.2026") == ("2026-02-01", True)
    assert im.custom_value("check", "Да") == ("1", True)
    assert im.custom_value("check", "нет") == ("", True)
    assert im.custom_value("check", "может быть") == ("", False)
    assert im.custom_value("text", 15.0) == ("15", True)


def test_guess_mapping_and_header(reg):
    fid = reg.save_field(None, "Сумма договора", "number", None)
    rows = [["Реестр договоров"], [], ["№", "Дата", "Срок действия, дн.", "Содержание", "сумма договора",
                                      "Что-то ещё", "Номер"]]
    fields = reg.fields(all_types=True)
    assert im.find_header_row(rows, fields) == 2
    assert im.guess_mapping(rows[2], fields) == [
        "number", "sign_date", "term_days", "subject", f"custom:{fid}", im.SKIP, im.SKIP]
    assert im.column_letter(0) == "A" and im.column_letter(27) == "AB"


# ---------------------------------------------------------------- проверка строк
def test_prepare_and_import(reg, type_ids, tmp_path):
    f_chk = reg.save_field(None, "Срочно", "check", None)
    reg.save_document(None, make_values(type_ids["Приказ"], "П-1"), {})
    rows = [
        ["Вид", "Номер", "Дата подписания", "Срок", "Действует до", "Тема", "Срочно"],
        ["Приказ", "П-1", "01.01.2026", 30, None, "дубль", None],             # уже есть
        ["приказ", "П-2", "01.01.2026", None, "31.12.2026", "по дате окончания", "да"],
        [None, "Д-1", dt.datetime(2026, 2, 1), "1 год", None, "вид по умолчанию", "x"],
        ["Договор", "Д-2", None, "бессрочно", None, "новый вид", "непонятно"],
        [None, None, None, None, None, None, None],                            # пустая — без замечаний
        ["Приказ", "", "01.01.2026", 30, None, "нет номера", None],
        ["Приказ", "П-3", "32.01.2026", 30, None, "плохая дата", None],
        ["Приказ", "П-4", "01.01.2026", "много", None, "плохой срок", None],
        ["Приказ", "П-5", "01.03.2026", None, "01.02.2026", "конец раньше начала", None],
        ["Приказ", "П-2", "01.01.2026", 30, None, "повтор в файле", None],
    ]
    plan, _ = _plan(reg, rows, default_type_id=type_ids["Письмо"])
    assert [it["row"] for it in plan.items] == [3, 4, 5]
    assert plan.skipped == 6 and plan.new_types == ["Договор"]
    texts = [str(p) for p in plan.problems]
    assert any("Строка 2:" in t and "уже есть в реестре" in t for t in texts)
    assert any("Строка 11:" in t and "встречался в строке 3" in t for t in texts)
    assert [str(p) for p in plan.warnings] == ["Строка 5: «Срочно»: непонятное значение «непонятно», поле не заполнено"]

    ids = reg.import_documents(plan.items, "реестр.xlsx")
    docs = {d.number: d for d in reg.documents()}
    assert len(ids) == 3
    assert docs["П-2"].type_name == "Приказ" and docs["П-2"].end_date == dt.date(2026, 12, 31)
    assert docs["П-2"].custom == {f_chk: "1"}
    assert docs["Д-1"].type_name == "Письмо" and docs["Д-1"].term_days == 365
    assert docs["Д-2"].type_name == "Договор" and docs["Д-2"].term_days is None
    assert docs["Д-2"].status == st.STATUS_DRAFT
    (h,) = reg.history(docs["П-2"].id)
    assert h["action"] == "Загружен из Excel" and h["details"] == "из файла реестр.xlsx, строка 3"


def test_prepare_options(reg, type_ids):
    reg.save_document(None, make_values(type_ids["Приказ"], "П-1"), {})
    rows = [["Вид", "Номер"], ["Приказ", "п-1"], ["Договор", "Д-1"]]
    plan, _ = _plan(reg, rows, skip_duplicates=False, create_types=False)
    assert [it["row"] for it in plan.items] == [2]
    assert "будет добавлен ещё один" in str(plan.warnings[0])
    assert "нет вида документа «Договор»" in str(plan.problems[-1])


def test_prepare_needs_number_and_type(reg):
    plan = im.prepare(reg, [["А", "Б"], ["1", "2"]], 0, ["subject", im.SKIP])
    assert plan.items == [] and "номером" in str(plan.problems[0])
    plan = im.prepare(reg, [["Номер"], ["1"]], 0, ["number"])
    assert plan.items == [] and "вид по умолчанию" in str(plan.problems[0])


def test_import_is_all_or_nothing(reg, type_ids):
    items = [{"values": {**make_values(None, "А-1"), "type_name": "Новый вид"}, "row": 2},
             {"values": make_values(type_ids["Приказ"], ""), "row": 3}]
    with pytest.raises(RegistryError, match="Строка 3"):
        reg.import_documents(items)
    assert reg.documents() == [] and "Новый вид" not in [t["name"] for t in reg.types()]


# ---------------------------------------------------------------- файлы
def test_read_xlsx_with_several_sheets(tmp_path):
    path = _xlsx(tmp_path / "a.xlsx", [["Номер", "Дата"], ["1", dt.datetime(2026, 1, 2)], [None, None]])
    wb = load_workbook(path)
    wb.create_sheet("Пустой")
    wb.save(path)
    t = im.read_table(path)
    assert t.names == ["Лист1", "Пустой"]
    assert t.sheets["Лист1"] == [["Номер", "Дата"], ["1", dt.datetime(2026, 1, 2)]]
    assert t.sheets["Пустой"] == []


@pytest.mark.parametrize("encoding, sep", [("utf-8-sig", ";"), ("cp1251", ";"), ("utf-8", ",")])
def test_read_csv(tmp_path, encoding, sep):
    p = tmp_path / "a.csv"
    p.write_bytes(f"Номер{sep}Тема\nП-1{sep}Об отпуске\n".encode(encoding))
    assert im.read_table(str(p)).sheets["a.csv"] == [["Номер", "Тема"], ["П-1", "Об отпуске"]]


def test_read_errors(tmp_path):
    with pytest.raises(im.ImportFileError, match="xlsx"):
        im.read_table(str(tmp_path / "old.xls"))
    with pytest.raises(im.ImportFileError, match="не найден"):
        im.read_table(str(tmp_path / "нет.xlsx"))
    bad = tmp_path / "bad.xlsx"
    bad.write_text("не excel")
    with pytest.raises(im.ImportFileError):
        im.read_table(str(bad))


def test_own_report_loads_back(reg, type_ids, tmp_path):
    """Отчёт программы загружается в пустой реестр без ручной настройки столбцов."""
    t = type_ids["Приказ"]
    f_sum = reg.save_field(None, "Сумма", "number", None)
    reg.save_document(None, make_values(t, "П-1", "2026-01-10", 90, subject="Об отпуске",
                                        responsible="Иванов", note="заметка"), {f_sum: "1500.5"})
    reg.save_document(None, make_values(t, "П-2", "2026-02-01"), {})
    reg.save_document(None, make_values(type_ids["Письмо"], "ПС-1", "2026-01-05", 10,
                                         cancel_other="Письмо № 9", cancel_date="2026-01-08"), {})
    path = str(tmp_path / "r.xlsx")
    report.build_report(reg, path)

    rows = im.read_table(path).sheets["Реестр"]
    fields = reg.fields(all_types=True)
    hr = im.find_header_row(rows, fields)
    assert hr == 3
    mapping = im.guess_mapping(rows[hr], fields)
    for target in ("type", "number", "sign_date", "term_days", "end_date", "subject", "responsible",
                   "note", "cancel_other", "cancel_date", f"custom:{f_sum}"):
        assert target in mapping

    before = {(d.type_name, d.number, d.sign_date, d.term_days, d.subject, d.responsible, d.note,
               d.cancel_other, d.cancel_date, d.status, tuple(d.custom.values())) for d in reg.documents()}
    for d in reg.documents():
        reg.trash_document(d.id)
    plan = im.prepare(reg, rows, hr, mapping)
    assert plan.problems == []
    reg.import_documents(plan.items, "r.xlsx")
    after = {(d.type_name, d.number, d.sign_date, d.term_days, d.subject, d.responsible, d.note,
              d.cancel_other, d.cancel_date, d.status, tuple(d.custom.values())) for d in reg.documents()}
    assert after == before


def test_template(reg, tmp_path):
    reg.save_field(None, "Сумма", "number", None)
    path = str(tmp_path / "t.xlsx")
    im.write_template(reg, path)
    rows = im.read_table(path).sheets["Документы"]
    fields = reg.fields(all_types=True)
    mapping = im.guess_mapping(rows[0], fields)
    assert all(mapping) and len(mapping) == len(im.TEMPLATE_COLS) + 1


def test_skipped_row_does_not_block_same_number(reg, type_ids):
    """Строка с ошибкой не «занимает» номер: следующая строка с тем же номером загружается."""
    rows = [["Номер", "Дата подписания"], ["П-1", "32.01.2026"], ["П-1", "01.02.2026"]]
    plan = im.prepare(reg, rows, 0, ["number", "sign_date"], default_type_id=type_ids["Приказ"])
    assert [it["row"] for it in plan.items] == [3]


def test_field_of_other_type_is_not_loaded(reg, type_ids):
    fid = reg.save_field(None, "Контрагент", "text", type_ids["Письмо"])
    rows = [["Вид", "Номер", "Контрагент"], ["Приказ", "П-1", "ООО Ромашка"], ["Письмо", "ПС-1", "ИП Петров"]]
    plan = im.prepare(reg, rows, 0, ["type", "number", f"custom:{fid}"])
    assert [it["custom"] for it in plan.items] == [{}, {fid: "ИП Петров"}]
    assert "не относится к виду «Приказ»" in str(plan.warnings[0])


@pytest.mark.parametrize("value", [5, 100, 3000000])
def test_small_numbers_are_not_dates(value):
    with pytest.raises(ValueError):
        im.to_date(value)
