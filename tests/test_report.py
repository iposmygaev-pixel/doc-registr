"""Отчёт в Excel: содержимое листов, типы ячеек, защита от формул, ошибки записи."""
import datetime as dt
import os

import pytest
from openpyxl import load_workbook

from docreg import report
from docreg import status as st
from docreg.storage import ROLE_ATTACH, ROLE_SIGNED, ROLE_SOURCE

from conftest import make_values

TODAY = dt.date(2026, 12, 12)
HR = 4                       # строка заголовков на листах


def _rows(ws, start=HR):
    return [list(r) for r in ws.iter_rows(min_row=start, values_only=True)]


def _col(ws, title):
    header = [c.value for c in ws[HR]]
    return header.index(title) + 1


@pytest.fixture
def filled(reg, type_ids, tmp_path):
    t, p = type_ids["Приказ"], type_ids["Письмо"]
    f_sum = reg.save_field(None, "Сумма", "number", None)
    f_date = reg.save_field(None, "Дата приёма", "date", None)
    f_chk = reg.save_field(None, "Срочно", "check", None)
    src = tmp_path / "a.docx"
    src.write_text("x")
    a = reg.save_document(None, make_values(t, "П-1", "2026-11-12", 40, subject="Об отпуске",
                                            responsible="Иванов"),
                          {f_sum: "1234567.89", f_date: "2026-12-01", f_chk: "1"})
    reg.attach(a, ROLE_SOURCE, str(src))
    reg.attach(a, ROLE_ATTACH, str(src))
    reg.attach(a, ROLE_ATTACH, str(src))
    reg.save_document(None, make_values(t, "П-2", "2026-11-01", 30), {f_sum: "около ста"})   # истёк 01.12
    reg.save_document(None, make_values(p, "ПС-1", "2026-12-01"), {})                         # бессрочный
    reg.save_document(None, make_values(p, "ПС-2", "2026-01-01", cancel_other="Письмо № 9"), {})
    gone = reg.save_document(None, make_values(p, "В корзине"), {})
    reg.trash_document(gone)
    return {"a": a, "sum": f_sum, "date": f_date, "chk": f_chk}


def test_register_sheet(reg, filled, tmp_path):
    path = tmp_path / "r.xlsx"
    assert report.build_report(reg, str(path), today=TODAY) == 4
    wb = load_workbook(path)
    assert wb.sheetnames == ["Реестр", "Сводка", "Сроки"]
    ws = wb["Реестр"]
    assert ws["A1"].value == "Реестр документов на 12.12.2026"
    assert "Документов: 4" in ws["A2"].value and "все документы реестра" in ws["A2"].value
    rows = _rows(ws)
    header = rows[0]
    assert header[:3] == ["Вид", "Номер", "Статус"] and header[-1] == "Примечание"
    assert {"Сумма", "Дата приёма", "Срочно"} <= set(header)
    by_number = {r[1]: dict(zip(header, r)) for r in rows[1:]}
    assert set(by_number) == {"П-1", "П-2", "ПС-1", "ПС-2"}        # корзины нет

    p1 = by_number["П-1"]
    assert p1["Статус"] == st.STATUS_EXPIRING and p1["Осталось дн."] == 10
    assert p1["Дата подписания"] == dt.datetime(2026, 11, 12)
    assert p1["Действует до"] == dt.datetime(2026, 12, 22)
    assert p1["Сумма"] == 1234567.89                                  # число, а не текст
    assert p1["Дата приёма"] == dt.datetime(2026, 12, 1)
    assert p1["Срочно"] == "да"
    assert (p1["Исходник"], p1["PDF"], p1["Приложений"]) == ("есть", "нет", 2)
    assert by_number["П-2"]["Сумма"] == "около ста"                  # нечисловое значение не теряется
    assert by_number["ПС-1"]["Срок, дн."] == "бессрочно"
    assert by_number["ПС-2"]["Отменён документом"] == "Письмо № 9"
    assert by_number["ПС-2"]["Осталось дн."] is None

    r = next(i for i, row in enumerate(rows) if row[1] == "П-1") + HR
    assert ws.cell(row=r, column=_col(ws, "Дата подписания")).number_format == report.DATE_FORMAT
    assert ws.cell(row=r, column=3).fill.fgColor.rgb.endswith("FFE9CC")
    assert ws.freeze_panes == f"C{HR + 1}"
    assert ws.auto_filter.ref.startswith(f"A{HR}:")


def test_summary_sheet(reg, filled, tmp_path):
    path = tmp_path / "r.xlsx"
    report.build_report(reg, str(path), today=TODAY)
    rows = _rows(load_workbook(path)["Сводка"])
    header = rows[0]
    data = {r[0]: dict(zip(header, r)) for r in rows[1:]}
    assert set(data) == {"Приказ", "Письмо", "Итого"}                 # пустые виды не показываются
    assert data["Приказ"][st.STATUS_EXPIRING] == 1 and data["Приказ"][st.STATUS_EXPIRED] == 1
    assert data["Письмо"][st.STATUS_PERMANENT] == 1 and data["Письмо"][st.STATUS_CANCELLED] == 1
    assert data["Итого"]["Всего"] == 4 and data["Итого"]["Из них действуют"] == 2


def test_deadlines_sheet(reg, filled, tmp_path):
    path = tmp_path / "r.xlsx"
    report.build_report(reg, str(path), today=TODAY)
    rows = _rows(load_workbook(path)["Сроки"])
    numbers = [r[1] for r in rows if r[1] and r[1] != "Номер"]
    assert numbers == ["П-1", "П-2"]
    p1 = next(r for r in rows if r[1] == "П-1")
    p2 = next(r for r in rows if r[1] == "П-2")
    assert p1[4] == 10 and p2[4] == 11          # осталось 10 дн., просрочен на 11 дн.


def test_only_selected_documents(reg, type_ids, filled, tmp_path):
    path = tmp_path / "r.xlsx"
    docs = [d for d in reg.documents(today=TODAY) if d.type_id == type_ids["Письмо"]]
    assert report.build_report(reg, str(path), docs, scope="вид «Письмо»", today=TODAY) == 2
    ws = load_workbook(path)["Реестр"]
    assert "вид «Письмо»" in ws["A2"].value
    header = [c.value for c in ws[HR]]
    assert "Сумма" in header                     # общие поля остаются
    assert [r[1] for r in _rows(ws)[1:]] == ["ПС-1", "ПС-2"]   # порядок как передан


def test_type_specific_fields(reg, type_ids, tmp_path):
    t, p = type_ids["Приказ"], type_ids["Письмо"]
    reg.save_field(None, "Только для писем", "text", p)
    reg.save_document(None, make_values(t, "П-1"), {})
    path = tmp_path / "r.xlsx"
    report.build_report(reg, str(path), reg.documents())
    assert "Только для писем" not in [c.value for c in load_workbook(path)["Реестр"][HR]]


def test_text_is_never_a_formula(reg, type_ids, tmp_path):
    reg.save_document(None, make_values(type_ids["Приказ"], "=HYPERLINK(\"http://x\")",
                                        subject="=1+1\x07\x1b"), {})
    path = tmp_path / "r.xlsx"
    report.build_report(reg, str(path))
    ws = load_workbook(path)["Реестр"]
    num, subj = ws.cell(row=HR + 1, column=2), ws.cell(row=HR + 1, column=8)
    assert num.data_type == "s" and subj.data_type == "s"
    assert subj.value == "=1+1"                  # управляющие символы убраны


def test_empty_registry(reg, tmp_path):
    path = tmp_path / "sub" / "r.xlsx"
    assert report.build_report(reg, str(path)) == 0
    wb = load_workbook(path)
    assert [r[0] for r in _rows(wb["Сводка"])[1:]] == ["Итого"]
    assert "нет" in [r[0] for r in _rows(wb["Сроки"])]


def test_file_open_in_excel(reg, tmp_path, monkeypatch):
    path = tmp_path / "r.xlsx"

    def locked(*a, **k):
        raise PermissionError("файл занят")

    monkeypatch.setattr(report.os, "replace", locked)
    with pytest.raises(report.ReportError, match="открыт в Excel"):
        report.build_report(reg, str(path))
    assert os.listdir(tmp_path) == ["data"]       # ни отчёта, ни временного .part


def test_default_name():
    assert report.default_name(TODAY) == "Реестр документов 2026-12-12.xlsx"


def test_signed_file_column(reg, type_ids, tmp_path):
    pdf = tmp_path / "a.pdf"
    pdf.write_text("x")
    doc_id = reg.save_document(None, make_values(type_ids["Приказ"], "П-1"), {})
    reg.attach(doc_id, ROLE_SIGNED, str(pdf))
    path = tmp_path / "r.xlsx"
    report.build_report(reg, str(path))
    ws = load_workbook(path)["Реестр"]
    assert ws.cell(row=HR + 1, column=_col(ws, "PDF")).value == "есть"


def test_links_column(reg, type_ids, tmp_path):
    from docreg.storage import LINK_EXTEND
    t = type_ids["Приказ"]
    base = reg.save_document(None, make_values(t, "Д-1", "2026-01-01", 30), {})
    reg.save_document(None, make_values(t, "ДС-1", "2026-01-20"), {}, links=[
        {"kind": LINK_EXTEND, "target_id": base, "new_end": "2027-06-30", "permanent": False}])
    path = tmp_path / "r.xlsx"
    report.build_report(reg, str(path), today=TODAY)
    ws = load_workbook(path)["Реестр"]
    rows = {ws.cell(row=r, column=_col(ws, "Номер")).value: r for r in range(HR + 1, ws.max_row + 1)}
    cell = ws.cell(row=rows["Д-1"], column=_col(ws, "Продлён / изменён"))
    assert cell.value.startswith("продлён до 30.06.2027: Приказ № ДС-1") and cell.alignment.wrap_text
    assert ws.cell(row=rows["Д-1"], column=_col(ws, "Действует до")).value == dt.datetime(2027, 6, 30)
