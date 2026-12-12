"""Проверки окон без показа на экране (Qt offscreen).

Если Qt не может запуститься (нет системных библиотек), тесты пропускаются.
"""
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QDialog, QMessageBox
except ImportError as e:   # pragma: no cover - зависит от окружения
    pytest.skip(f"Qt недоступен: {e}", allow_module_level=True)

from docreg import status as st
from docreg.storage import ROLE_SIGNED
from docreg.ui.doc_dialog import DocDialog
from docreg.ui.main_window import COL_NUMBER, COL_TYPE, MainWindow
from docreg.ui.settings_dialog import SettingsDialog

from conftest import make_values


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def no_dialogs(monkeypatch):
    """Окна-сообщения не открываются, а запоминаются."""
    shown = []
    for name in ("information", "warning", "critical"):
        monkeypatch.setattr(QMessageBox, name,
                            staticmethod(lambda *a, _n=name, **k: shown.append((_n, a[2] if len(a) > 2 else ""))))
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes))
    return shown


def _numbers(win):
    return [win.proxy.index(r, COL_NUMBER).data() for r in range(win.proxy.rowCount())]


def test_main_window_lists_and_filters(qapp, reg, type_ids, no_dialogs):
    t = type_ids["Приказ"]
    for n in ("П-10", "П-2", "П-1"):
        reg.save_document(None, make_values(t, n, "2026-01-01"), {})
    reg.save_document(None, make_values(type_ids["Письмо"], "ПС-1"), {})
    win = MainWindow(reg)
    assert win.proxy.rowCount() == 4
    win.view.sortByColumn(COL_NUMBER, Qt.AscendingOrder)
    assert _numbers(win) == ["П-1", "П-2", "П-10", "ПС-1"]      # естественный порядок номеров

    win.search.setText("пс-1")
    assert _numbers(win) == ["ПС-1"]
    win.search.clear()
    win.status_cb.setCurrentIndex(win.status_cb.findData(st.STATUS_DRAFT))
    assert _numbers(win) == ["ПС-1"]
    win.status_cb.setCurrentIndex(0)

    row = next(i for i in range(win.nav.count()) if win.nav.item(i).data(Qt.UserRole) == t)
    win.nav.setCurrentRow(row)
    assert win.proxy.rowCount() == 3 and win.view.isColumnHidden(COL_TYPE)
    assert win.nav.item(row).text() == "Приказ (3)"
    win.close()


def test_selection_kept_after_refresh(qapp, reg, type_ids, no_dialogs):
    t = type_ids["Приказ"]
    ids = [reg.save_document(None, make_values(t, n), {}) for n in ("1", "2", "3")]
    win = MainWindow(reg)
    win._select_id(ids[1])
    win.refresh()
    assert win.selected_id() == ids[1]
    win.close()


def test_column_settings_survive_broken_json(qapp, reg, no_dialogs):
    reg.set_setting("cols_all", "[1, 2, 3]")
    win = MainWindow(reg)              # раньше падало на saved.get(...)
    win._toggle_col("Примечание", False)
    assert win._col_settings()["hidden"] == ["Примечание"]
    win.close()


def test_remind_escapes_html(qapp, reg, type_ids, monkeypatch):
    shown = []
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: shown.append(a[2])))
    import datetime as dt
    sign = (dt.date.today() - dt.timedelta(days=25)).isoformat()
    reg.save_document(None, make_values(type_ids["Приказ"], "<b>1</b>", sign, 30), {})
    win = MainWindow(reg)
    win.remind(force=True)
    assert "&lt;b&gt;1&lt;/b&gt;" in shown[0]
    win.close()


def test_new_document_dialog_saves(qapp, reg, type_ids, tmp_path, no_dialogs):
    pdf = tmp_path / "скан.pdf"
    pdf.write_text("pdf")
    dlg = DocDialog(reg, type_id=type_ids["Приказ"])
    dlg.number.setText("П-5")
    dlg.permanent.setChecked(True)
    dlg.pending_add.append((ROLE_SIGNED, str(pdf)))
    dlg.save()
    assert dlg.result() == QDialog.Accepted
    d = reg.documents()[0]
    assert d.number == "П-5" and d.term_days is None and d.locked == 1
    assert d.file_of(ROLE_SIGNED)["orig_name"] == "скан.pdf"


def test_dialog_requires_number(qapp, reg, type_ids, no_dialogs):
    dlg = DocDialog(reg, type_id=type_ids["Приказ"])
    dlg.save()
    assert reg.documents() == [] and no_dialogs[0][0] == "warning"


def test_dialog_reports_cancel_cycle(qapp, reg, type_ids, no_dialogs):
    t = type_ids["Приказ"]
    a = reg.save_document(None, make_values(t, "П-1", "2026-01-01"), {})
    b = reg.save_document(None, make_values(t, "П-2", "2026-02-01", cancelled_by=a), {})
    dlg = DocDialog(reg, doc_id=a)
    dlg.unlock.setChecked(True)
    dlg.cancel_cb.setCurrentIndex(dlg.cancel_cb.findData(b))
    dlg.save()                             # не падает, а объясняет
    assert no_dialogs and "круг" in no_dialogs[-1][1]
    assert reg.document(a).cancelled_by is None


def test_number_field_keeps_precision(qapp, reg, type_ids, no_dialogs):
    fid = reg.save_field(None, "Сумма", "number", None)
    dlg = DocDialog(reg, type_id=type_ids["Приказ"])
    dlg.number.setText("П-1")
    dlg.custom_widgets[fid].setValue(1234567.89)
    dlg.save()
    assert reg.documents()[0].custom[fid] == "1234567.89"


def test_untouched_custom_values_are_preserved(qapp, reg, type_ids, no_dialogs):
    """Поле сменило тип (текст → число/дата/да-нет): открыть и сохранить документ — значения целы."""
    t = type_ids["Приказ"]
    f_num = reg.save_field(None, "Сумма", "text", None)
    f_date = reg.save_field(None, "Срок", "text", None)
    f_chk = reg.save_field(None, "Срочно", "text", None)
    doc_id = reg.save_document(None, make_values(t, "П-1"),
                               {f_num: "около ста", f_date: "до конца года", f_chk: "да"})
    reg.save_field(f_num, "Сумма", "number", None)
    reg.save_field(f_date, "Срок", "date", None)
    reg.save_field(f_chk, "Срочно", "check", None)

    dlg = DocDialog(reg, doc_id=doc_id)
    dlg.unlock.setChecked(True)
    dlg.subject.setPlainText("изменено")
    dlg.save()
    d = reg.document(doc_id)
    assert d.subject == "изменено"
    assert d.custom == {f_num: "около ста", f_date: "до конца года", f_chk: "да"}
    assert "Сумма" not in reg.history(doc_id)[0]["details"]


def test_locked_dialog_is_read_only(qapp, reg, type_ids, no_dialogs):
    doc_id = reg.save_document(None, make_values(type_ids["Приказ"], "П-1"), {})
    dlg = DocDialog(reg, doc_id=doc_id)
    assert not dlg.btn_save.isEnabled() and not dlg.number.isEnabled()
    dlg.unlock.setChecked(True)
    assert dlg.btn_save.isEnabled() and dlg.number.isEnabled()


def test_settings_dialog_messages(qapp, reg, monkeypatch, no_dialogs):
    from PySide6.QtWidgets import QInputDialog
    monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *a, **k: ("приказ", True)))
    dlg = SettingsDialog(reg)
    dlg.add_type()
    assert no_dialogs[-1][0] == "warning" and "уже есть" in no_dialogs[-1][1]
    dlg.warn.setValue(3)
    dlg.accept_settings()
    assert reg.warn_days == 3


# ---------------------------------------------------------------- корзина и проверка файлов
from docreg.ui.files_dialog import FilesCheckDialog   # noqa: E402
from docreg.ui.trash_dialog import TrashDialog        # noqa: E402


def test_delete_moves_to_trash(qapp, reg, type_ids, no_dialogs):
    doc_id = reg.save_document(None, make_values(type_ids["Приказ"], "П-1"), {})
    win = MainWindow(reg)
    win._select_id(doc_id)
    win.delete_doc()
    assert win.proxy.rowCount() == 0
    assert reg.document(doc_id).in_trash
    assert win.act_trash.text() == "Корзина (1)"
    win.close()


def test_delete_cancelled_by_warning(qapp, reg, type_ids, monkeypatch):
    asked = []
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: asked.append(a[2]) or QMessageBox.No))
    t = type_ids["Приказ"]
    new = reg.save_document(None, make_values(t, "П-2", "2026-02-01"), {})
    reg.save_document(None, make_values(t, "П-1", "2026-01-01", cancelled_by=new), {})
    win = MainWindow(reg)
    win._select_id(new)
    win.delete_doc()
    assert "снова считаются действующими" in asked[0]
    assert not reg.document(new).in_trash          # ответили «Нет»
    win.close()


def test_trash_dialog_restore_and_purge(qapp, reg, type_ids, no_dialogs):
    t = type_ids["Приказ"]
    a = reg.save_document(None, make_values(t, "П-1"), {})
    b = reg.save_document(None, make_values(t, "П-2"), {})
    reg.trash_document(a)
    reg.trash_document(b)
    dlg = TrashDialog(reg)
    assert dlg.table.rowCount() == 2 and dlg.tabs.tabText(0) == "Документы в корзине (2)"

    row_a = next(r for r in range(2) if dlg.table.item(r, 0).data(Qt.UserRole) == a)
    dlg.table.selectRow(row_a)
    dlg.restore()
    assert not reg.document(a).in_trash and dlg.changed and dlg.table.rowCount() == 1

    dlg.table.selectRow(0)
    dlg.purge()
    assert reg.document(b) is None and dlg.table.rowCount() == 0
    assert dlg.log_table.rowCount() == 1


def test_trash_dialog_warns_about_duplicate_number(qapp, reg, type_ids, no_dialogs):
    t = type_ids["Приказ"]
    a = reg.save_document(None, make_values(t, "П-1"), {})
    reg.trash_document(a)
    reg.save_document(None, make_values(t, "п-1"), {})
    dlg = TrashDialog(reg)
    dlg.table.selectRow(0)
    dlg.restore()
    assert no_dialogs and "номера совпадают" in no_dialogs[-1][1]


def test_trash_dialog_empty(qapp, reg, type_ids, no_dialogs):
    for n in ("1", "2"):
        reg.trash_document(reg.save_document(None, make_values(type_ids["Письмо"], n), {}))
    dlg = TrashDialog(reg)
    dlg.empty()
    assert reg.trash_count() == 0 and not dlg.b_empty.isEnabled()


def test_trashed_document_dialog_read_only(qapp, reg, type_ids, no_dialogs):
    doc_id = reg.save_document(None, make_values(type_ids["Приказ"], "П-1"), {})
    reg.trash_document(doc_id)
    dlg = DocDialog(reg, doc_id=doc_id)
    assert not dlg.btn_save.isEnabled() and dlg.unlock.isHidden()
    assert "в корзине" in dlg.windowTitle() and "корзине" in dlg.lock_banner.text()


def test_cancel_link_to_trashed_document_kept_on_save(qapp, reg, type_ids, no_dialogs):
    t = type_ids["Приказ"]
    new = reg.save_document(None, make_values(t, "П-2", "2026-02-01"), {})
    old = reg.save_document(None, make_values(t, "П-1", "2026-01-01", cancelled_by=new), {})
    reg.trash_document(new)
    dlg = DocDialog(reg, doc_id=old)
    assert dlg.cancel_cb.currentData() == new
    dlg.unlock.setChecked(True)
    dlg.note.setPlainText("правка")
    dlg.save()
    assert reg.document(old).cancelled_by == new


def test_files_check_dialog(qapp, reg, type_ids, tmp_path, no_dialogs):
    src = tmp_path / "a.pdf"
    src.write_text("x")
    doc_id = reg.save_document(None, make_values(type_ids["Приказ"], "П-1"), {})
    reg.attach(doc_id, ROLE_SIGNED, str(src))
    os.remove(reg.abs_path(reg.document(doc_id).file_of(ROLE_SIGNED)))
    orphan = os.path.join(reg.files_dir, "500", "лишний.txt")
    os.makedirs(os.path.dirname(orphan))
    open(orphan, "w").close()

    dlg = FilesCheckDialog(reg)
    assert dlg.missing.rowCount() == 1 and dlg.orphans.rowCount() == 1
    assert "Нет на диске: 1" in dlg.summary.text()

    dlg.missing.selectRow(0)
    dlg.forget_missing()
    dlg.move_orphans()                 # ничего не выбрано — переносятся все
    assert dlg.result_check.ok and "Все файлы на месте" in dlg.summary.text()
    assert dlg.missing_box.isHidden() and dlg.orphans_box.isHidden()
    assert not os.path.exists(orphan)


def test_startup_purges_trash_and_warns_about_files(qapp, reg, type_ids, tmp_path, no_dialogs):
    import datetime as dt
    reg.set_setting("backup_every_days", 0)
    t = type_ids["Приказ"]
    old = reg.save_document(None, make_values(t, "старый"), {})
    reg.trash_document(old)
    with reg.con:
        reg.con.execute("UPDATE documents SET deleted_at=? WHERE id=?",
                        ((dt.datetime.now() - dt.timedelta(days=40)).strftime("%Y-%m-%d %H:%M:%S"), old))
    src = tmp_path / "a.pdf"
    src.write_text("x")
    doc_id = reg.save_document(None, make_values(t, "П-1"), {})
    reg.attach(doc_id, ROLE_SIGNED, str(src))
    os.remove(reg.abs_path(reg.document(doc_id).file_of(ROLE_SIGNED)))

    win = MainWindow(reg)
    assert win.files_warn.isHidden()
    win.startup()
    assert reg.document(old) is None and win.act_trash.text() == "Корзина"
    assert not win.files_warn.isHidden() and "Не найдено файлов: 1" in win.files_warn.text()
    win.close()


def test_settings_trash_days(qapp, reg, no_dialogs):
    dlg = SettingsDialog(reg)
    assert dlg.trash_days.value() == 30
    dlg.trash_days.setValue(0)
    dlg.accept_settings()
    assert reg.trash_days == 0


# ---------------------------------------------------------------- отчёт в Excel
def test_export_report_shown_documents(qapp, reg, type_ids, tmp_path, monkeypatch, no_dialogs):
    from openpyxl import load_workbook
    from PySide6.QtWidgets import QFileDialog
    from docreg.ui import main_window as mw
    from docreg.ui.report_dialog import ReportDialog

    t = type_ids["Приказ"]
    for n in ("П-10", "П-2"):
        reg.save_document(None, make_values(t, n, "2026-01-01"), {})
    reg.save_document(None, make_values(type_ids["Письмо"], "ПС-1"), {})
    win = MainWindow(reg)
    row = next(i for i in range(win.nav.count()) if win.nav.item(i).data(Qt.UserRole) == t)
    win.nav.setCurrentRow(row)
    win.view.sortByColumn(COL_NUMBER, Qt.AscendingOrder)
    assert [d.number for d in win.shown_documents()] == ["П-2", "П-10"]
    assert win.shown_scope() == "Приказ"
    win.search.setText("10")
    assert win.shown_scope() == "Приказ, поиск «10»"
    win.search.clear()

    created = []

    def fake_exec(self):
        created.append(self)
        assert self.rb_shown.isChecked() and self.rb_shown.isEnabled()
        self.open_after.setChecked(False)
        return 1

    out = tmp_path / "отчёт"                      # без расширения — программа добавит .xlsx
    monkeypatch.setattr(ReportDialog, "exec", fake_exec)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (str(out), "")))
    opened = []
    monkeypatch.setattr(mw, "open_path", lambda p: opened.append(p))
    win.export_report()
    ws = load_workbook(str(out) + ".xlsx")["Реестр"]
    assert [r[1] for r in ws.iter_rows(min_row=5, values_only=True)] == ["П-2", "П-10"]
    assert opened == [] and reg.setting("report_open") == "0"
    assert reg.setting("report_dir") == str(tmp_path)
    win.close()


def test_report_dialog_without_filter(qapp):
    from docreg.ui.report_dialog import ReportDialog
    dlg = ReportDialog(5, 5, "все виды")
    assert dlg.rb_all.isChecked() and not dlg.rb_shown.isEnabled() and not dlg.only_shown
