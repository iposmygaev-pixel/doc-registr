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


# ---------------------------------------------------------------- отбор по дате и ответственному
def test_filter_bar(qapp, reg, type_ids, no_dialogs):
    from PySide6.QtCore import QDate
    t = type_ids["Приказ"]
    reg.save_document(None, make_values(t, "П-1", "2026-01-15", responsible="Иванов"), {})
    reg.save_document(None, make_values(t, "П-2", "2026-06-01", responsible="Петров"), {})
    win = MainWindow(reg)
    assert win.filter_bar.isHidden()
    win.act_filter.setChecked(True)
    assert not win.filter_bar.isHidden()
    fb = win.filter_bar
    assert [fb.resp_cb.itemText(i) for i in range(fb.resp_cb.count())][1:] == ["Иванов", "Петров"]

    fb.from_chk.setChecked(True)
    fb.from_de.setDate(QDate(2026, 3, 1))
    assert _numbers(win) == ["П-2"]
    assert "дата подписания с 01.03.2026" in win.shown_scope()
    assert "отбор:" in win.statusBar().currentMessage()

    fb.from_chk.setChecked(False)
    fb.resp_cb.setEditText("иванов")
    assert _numbers(win) == ["П-1"]
    assert win.shown_scope().endswith("ответственный «иванов»")

    win.act_filter.setChecked(False)          # скрытие сбрасывает отбор
    assert not fb.is_active() and win.proxy.rowCount() == 2
    win.close()


# ---------------------------------------------------------------- версии файлов в карточке
def test_dialog_replace_keeps_version(qapp, reg, type_ids, tmp_path, monkeypatch, no_dialogs):
    from PySide6.QtWidgets import QFileDialog
    v1, v2 = tmp_path / "v1.pdf", tmp_path / "v2.pdf"
    v1.write_text("1")
    v2.write_text("2")
    doc_id = reg.save_document(None, make_values(type_ids["Приказ"], "П-1"), {})
    reg.attach(doc_id, ROLE_SIGNED, str(v1))

    dlg = DocDialog(reg, doc_id=doc_id)
    assert dlg.versions_box.isHidden()
    dlg.unlock.setChecked(True)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: (str(v2), "")))
    dlg._pick(ROLE_SIGNED, "")
    assert "v2.pdf" in dlg.slot_widgets[ROLE_SIGNED][0].text()
    assert dlg.tabs.tabText(1) == "Файлы (1)"
    dlg.save()
    d = reg.document(doc_id)
    assert d.file_of(ROLE_SIGNED)["orig_name"] == "v2.pdf"
    assert [f["orig_name"] for f in d.versions()] == ["v1.pdf"]

    dlg = DocDialog(reg, doc_id=doc_id)
    assert not dlg.versions_box.isHidden() and dlg.versions_list.count() == 1
    assert not dlg.b_ver_current.isEnabled()          # карточка защищена
    dlg.unlock.setChecked(True)
    dlg.versions_list.setCurrentRow(0)
    assert dlg.b_ver_current.isEnabled()
    dlg._make_version_current()
    assert reg.document(doc_id).file_of(ROLE_SIGNED)["orig_name"] == "v1.pdf"
    assert "v1.pdf" in dlg.slot_widgets[ROLE_SIGNED][0].text()
    dlg.versions_list.setCurrentRow(0)
    dlg._delete_version()
    assert reg.document(doc_id).versions() == [] and dlg.versions_box.isHidden()


# ---------------------------------------------------------------- связи: продление и изменения
def test_link_dialog(qapp, reg, type_ids, no_dialogs):
    from docreg.storage import LINK_AMEND, LINK_EXTEND
    from docreg.ui.link_dialog import LinkDialog
    t = type_ids["Приказ"]
    a = reg.save_document(None, make_values(t, "Д-1", "2026-01-01", 180), {})
    b = reg.save_document(None, make_values(t, "Д-2", "2026-01-01", 180), {})
    dlg = LinkDialog(reg, doc_id=a)
    assert [dlg.doc_cb.itemData(i) for i in range(dlg.doc_cb.count())] == [b]   # себя в списке нет
    dlg._accept()
    assert no_dialogs and dlg.result() != QDialog.Accepted                     # документ не выбран
    dlg.doc_cb.setCurrentIndex(0)
    dlg.permanent.setChecked(True)
    assert not dlg.new_end.isEnabled()
    assert dlg.link() == {"kind": LINK_EXTEND, "target_id": b, "new_end": None, "permanent": True}
    dlg.kind_cb.setCurrentIndex(dlg.kind_cb.findData(LINK_AMEND))
    assert dlg.end_row.isHidden()
    assert dlg.link() == {"kind": LINK_AMEND, "target_id": b, "new_end": None, "permanent": False}
    # Связь с документом в корзине остаётся выбранной.
    reg.trash_document(b)
    dlg = LinkDialog(reg, doc_id=a, link={"kind": LINK_EXTEND, "target_id": b,
                                          "new_end": "2027-03-31", "permanent": False})
    assert dlg.link()["target_id"] == b and dlg.link()["new_end"] == "2027-03-31"
    assert "корзине" in dlg.doc_cb.currentText()


def test_dialog_links_tab(qapp, reg, type_ids, monkeypatch, no_dialogs):
    from docreg.storage import LINK_EXTEND
    from docreg.ui import link_dialog
    t = type_ids["Приказ"]
    base = reg.save_document(None, make_values(t, "Д-1", "2026-01-01", 30), {})
    link = {"kind": LINK_EXTEND, "target_id": base, "new_end": "2099-12-31", "permanent": False}
    monkeypatch.setattr(link_dialog.LinkDialog, "exec", lambda self: QDialog.Accepted)
    monkeypatch.setattr(link_dialog.LinkDialog, "link", lambda self: dict(link))

    dlg = DocDialog(reg, type_id=t)
    dlg.number.setText("ДС-1")
    dlg._add_link()
    assert dlg.links_table.rowCount() == 1 and "31.12.2099" in dlg.links_table.item(0, 2).text()
    assert dlg.tabs.tabText(dlg.tabs.indexOf(dlg.links_tab)) == "Связи (1)"
    dlg.save()
    ext = next(d for d in reg.documents() if d.number == "ДС-1")
    assert reg.links_of(ext.id) == [link]
    assert "Связь добавлена" in reg.history(ext.id)[-1]["details"]

    # В карточке продлённого документа — входящая связь, без права её менять.
    dlg = DocDialog(reg, doc_id=base)
    assert "ДС-1" in dlg.incoming_label.text() and not dlg.incoming_box.isHidden()
    assert dlg.links_table.rowCount() == 0

    # Удаление связи в карточке продления.
    dlg = DocDialog(reg, doc_id=ext.id)
    assert not dlg.b_link_add.isEnabled()          # карточка защищена
    dlg.unlock.setChecked(True)
    dlg.links_table.selectRow(0)
    dlg._del_link()
    dlg.save()
    assert reg.links_of(ext.id) == []
    assert "Связь удалена" in reg.history(ext.id)[0]["details"]


def test_main_window_links_column(qapp, reg, type_ids, no_dialogs):
    from docreg.storage import LINK_EXTEND
    from docreg.ui.main_window import COL_END, COL_LINKS
    t = type_ids["Приказ"]
    base = reg.save_document(None, make_values(t, "Д-1", "2020-01-01", 30), {})
    reg.save_document(None, make_values(t, "ДС-1", "2020-01-20"), {}, links=[
        {"kind": LINK_EXTEND, "target_id": base, "new_end": "2099-12-31", "permanent": False}])
    win = MainWindow(reg)
    row = _numbers(win).index("Д-1")
    assert "продлён до 31.12.2099" in win.proxy.index(row, COL_LINKS).data()
    assert win.proxy.index(row, COL_END).data() == "31.12.2099"
    assert "по сроку — до 31.01.2020" in win.proxy.index(row, COL_END).data(Qt.ToolTipRole)


# ---------------------------------------------------------------- загрузка из Excel
def test_import_dialog(qapp, reg, type_ids, tmp_path, monkeypatch, no_dialogs):
    import datetime as dt

    from openpyxl import Workbook

    from docreg.ui.import_dialog import ImportDialog
    wb = Workbook()
    ws = wb.active
    ws.title = "Договоры"
    ws.append(["Список договоров"])
    ws.append(["Рег. номер", "Дата", "Окончание", "Контрагент"])
    ws.append(["Д-1", dt.datetime(2026, 1, 1), dt.datetime(2026, 12, 31), "ООО Ромашка"])
    ws.append(["Д-2", "01.02.2026", None, "ИП Петров"])
    ws.append(["", "01.02.2026", None, "без номера"])
    wb.create_sheet("Пусто")
    path = tmp_path / "договоры.xlsx"
    wb.save(path)

    dlg = ImportDialog(reg, str(path), default_type_id=None)
    assert dlg.sheet_cb.currentData() == "Договоры" and dlg.header_sb.value() == 2
    assert dlg.mapping() == ["number", "sign_date", "end_date", ""]
    assert "ООО Ромашка" in dlg.map_table.item(3, 1).text()
    assert not dlg.btn_load.isEnabled() and "вид по умолчанию" in dlg.problems.toPlainText()

    dlg.type_cb.setCurrentIndex(dlg.type_cb.findText("Письмо"))
    dlg.set_mapping(3, "subject")
    assert dlg.btn_load.isEnabled() and "<b>2</b>" in dlg.summary.text()
    assert "Строка 5: нет номера" in dlg.problems.toPlainText()
    dlg.set_mapping(0, "subject")             # поле занято другим столбцом — там выбор снимается
    assert dlg.mapping()[3] == "" and not dlg.btn_load.isEnabled()
    dlg.set_mapping(0, "number")
    dlg.set_mapping(3, "subject")

    dlg.load()
    assert dlg.result() == QDialog.Accepted and len(dlg.imported) == 2
    assert os.path.basename(dlg.safety).startswith("before_excel_")
    d1 = next(d for d in reg.documents() if d.number == "Д-1")
    assert d1.type_name == "Письмо" and d1.subject == "ООО Ромашка" and d1.term_days == 364

    # Повторная загрузка того же файла — номера уже есть, загружать нечего.
    dlg = ImportDialog(reg, str(path), default_type_id=type_ids["Письмо"])
    dlg.set_mapping(3, "subject")
    assert not dlg.btn_load.isEnabled() and "уже есть в реестре" in dlg.problems.toPlainText()


def test_main_window_load_excel_errors(qapp, reg, tmp_path, monkeypatch, no_dialogs):
    from PySide6.QtWidgets import QFileDialog
    bad = tmp_path / "old.xls"
    bad.write_text("x")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: (str(bad), "")))
    win = MainWindow(reg)
    win.load_excel()
    assert no_dialogs[-1][0] == "warning" and ".xlsx" in no_dialogs[-1][1]


# ---------------------------------------------------------------- автонумерация, «на основе», список, перетаскивание
def test_dialog_auto_number(qapp, reg, type_ids, no_dialogs):
    t, p = type_ids["Приказ"], type_ids["Письмо"]
    reg.set_type_pattern(t, "П-{N}/{ГГГГ}")
    reg.save_document(None, make_values(t, "П-4/2026", "2026-02-01"), {})
    dlg = DocDialog(reg, type_id=t)
    dlg.sign_date.setDate(dlg.sign_date.date().fromString("2026-05-01", "yyyy-MM-dd"))
    assert dlg.number.text() == "П-5/2026" and not dlg.b_next_number.isHidden()
    assert "П-{N}/{ГГГГ}" in dlg.number_hint.text()
    dlg.sign_date.setDate(dlg.sign_date.date().fromString("2027-01-15", "yyyy-MM-dd"))
    assert dlg.number.text() == "П-1/2027"                       # новый год — с единицы
    dlg.type_cb.setCurrentIndex(dlg.type_cb.findData(p))         # у вида нет шаблона
    assert dlg.number.text() == "" and dlg.b_next_number.isHidden()
    dlg.type_cb.setCurrentIndex(dlg.type_cb.findData(t))
    dlg.number.setText("П-100/2027")                             # вписан вручную — не трогаем
    dlg.sign_date.setDate(dlg.sign_date.date().fromString("2026-06-01", "yyyy-MM-dd"))
    assert dlg.number.text() == "П-100/2027"
    dlg._apply_auto_number(force=True)
    assert dlg.number.text() == "П-5/2026"
    dlg.save()
    assert reg.find_number(t, "П-5/2026")
    # В карточке сохранённого документа кнопки нет.
    dlg = DocDialog(reg, doc_id=reg.find_number(t, "П-5/2026").id)
    assert dlg.b_next_number.isHidden() and dlg.number_hint.isHidden()


def test_pattern_dialog(qapp, reg, type_ids, no_dialogs):
    from docreg.ui.settings_dialog import PatternDialog
    t = type_ids["Приказ"]
    dlg = PatternDialog(reg, t, "Приказ")
    assert "выключена" in dlg.preview.text()
    dlg.edit.setText("{N:3}")
    assert dlg.preview.text() == "001"
    dlg.edit.setText("П-")
    assert "ровно одна" in dlg.preview.text()
    dlg._accept()
    assert no_dialogs and reg.type_pattern(t) == "" and dlg.result() != QDialog.Accepted
    dlg.edit.setText("П-{N}")
    dlg._accept()
    assert reg.type_pattern(t) == "П-{N}" and dlg.result() == QDialog.Accepted


def test_settings_list_field(qapp, reg, monkeypatch, no_dialogs):
    def fill(dlg):
        dlg.name_edit.setText("Отдел")
        dlg.kind_cb.setCurrentIndex(dlg.kind_cb.findData("list"))
        assert not dlg.options_edit.isHidden()
        dlg.options_edit.setPlainText("Кадры\nIT")
        return QDialog.Accepted
    monkeypatch.setattr(QDialog, "exec", fill)
    s = SettingsDialog(reg)
    s.add_field()
    (f,) = reg.fields(all_types=True)
    assert f["kind"] == "list" and f["options"] == "Кадры\nIT"
    assert "Кадры, IT" in s.fields_tbl.item(0, 1).text()


def test_dialog_list_field(qapp, reg, type_ids, no_dialogs):
    t = type_ids["Приказ"]
    fid = reg.save_field(None, "Отдел", "list", None, ["Кадры", "IT"])
    dlg = DocDialog(reg, type_id=t)
    cb = dlg.custom_widgets[fid]
    assert [cb.itemText(i) for i in range(cb.count())] == ["", "Кадры", "IT"]
    dlg.number.setText("П-1")
    cb.setCurrentIndex(2)
    dlg.save()
    doc_id = reg.find_number(t, "П-1").id
    assert reg.document(doc_id).custom == {fid: "IT"}
    reg.save_field(fid, "Отдел", "list", None, ["Кадры"])          # вариант убрали
    dlg = DocDialog(reg, doc_id=doc_id)
    assert dlg.custom_widgets[fid].currentText() == "IT (нет в списке)"
    dlg.unlock.setChecked(True)
    dlg.subject.setPlainText("x")
    dlg.save()
    assert reg.document(doc_id).custom == {fid: "IT"}


def test_create_based_on(qapp, reg, type_ids, monkeypatch, no_dialogs):
    t = type_ids["Распоряжение"]
    fid = reg.save_field(None, "Отдел", "list", None, ["Кадры", "IT"])
    reg.set_type_pattern(t, "Р-{N}")
    base = reg.save_document(None, make_values(t, "Р-1", "2026-01-01", 90, subject="О дежурстве",
                                               responsible="Иванов", note="только для образца",
                                               cancel_other="Р-0"), {fid: "IT"})
    dlg = DocDialog(reg, base_id=base)
    assert "на основе" in dlg.windowTitle()
    assert dlg.type_cb.currentData() == t and dlg.number.text() == "Р-2"
    assert dlg.term.value() == 90 and not dlg.permanent.isChecked()
    assert dlg.subject.toPlainText() == "О дежурстве" and dlg.responsible.text() == "Иванов"
    assert dlg.note.toPlainText() == "" and dlg.cancel_other.text() == ""
    assert dlg.custom_widgets[fid].currentData() == "IT"
    dlg.save()
    new = reg.find_number(t, "Р-2")
    assert new.custom == {fid: "IT"} and new.files == [] and new.cancel_other == ""
    assert "на основе Распоряжение № Р-1" in reg.history(new.id)[0]["details"]

    win = MainWindow(reg)
    win.view.selectRow(0)
    opened = []
    monkeypatch.setattr(DocDialog, "exec", lambda self: opened.append(self.base.id) or 0)
    win.new_doc_based_on()
    assert opened and opened[0] in (base, new.id)


def test_drag_and_drop_files(qapp, reg, type_ids, tmp_path, no_dialogs):
    from PySide6.QtCore import QMimeData, QPointF, QUrl
    from PySide6.QtGui import QDropEvent
    from docreg.storage import ROLE_ATTACH, ROLE_SOURCE
    files = {}
    for name in ("приказ.docx", "скан.pdf", "второй.pdf", "смета.xlsx"):
        files[name] = tmp_path / name
        files[name].write_text(name)
    dlg = DocDialog(reg, type_id=type_ids["Приказ"])
    dlg.add_dropped_files([str(files[n]) for n in ("приказ.docx", "скан.pdf", "второй.pdf", "смета.xlsx")])
    assert dlg.tabs.currentIndex() == 1
    roles = sorted((r, os.path.basename(p)) for r, p in dlg.pending_add)
    assert roles == [(ROLE_ATTACH, "второй.pdf"), (ROLE_ATTACH, "смета.xlsx"),
                     (ROLE_SIGNED, "скан.pdf"), (ROLE_SOURCE, "приказ.docx")]
    # Брошенный на поле PDF заменяет выбранный файл этой роли.
    dlg.add_dropped_files([str(files["второй.pdf"])], ROLE_SIGNED)
    assert [os.path.basename(p) for r, p in dlg.pending_add if r == ROLE_SIGNED] == ["второй.pdf"]
    # Настоящее событие: папки и не-файлы пропускаются; защищённая карточка файлы не принимает.
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(files["смета.xlsx"])), QUrl.fromLocalFile(str(tmp_path)),
                  QUrl("https://example.org/a.pdf")])
    ev = QDropEvent(QPointF(5, 5), Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
    n = len(dlg.pending_add)
    dlg.dropEvent(ev)
    assert len(dlg.pending_add) == n + 1 and dlg.pending_add[-1] == (ROLE_ATTACH, str(files["смета.xlsx"]))
    dlg.number.setText("П-1")
    dlg.save()
    d = reg.documents()[0]
    assert d.file_of(ROLE_SIGNED)["orig_name"] == "второй.pdf" and d.file_of(ROLE_SOURCE)

    locked = DocDialog(reg, doc_id=d.id)
    locked.dropEvent(QDropEvent(QPointF(5, 5), Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier))
    assert locked.pending_add == []


# ---------------------------------------------------------------- исправления 1.5.1
def test_history_shows_custom_values_readably(qapp, reg, type_ids, no_dialogs):
    t = type_ids["Приказ"]
    f_chk = reg.save_field(None, "Срочно", "check", None)
    f_date = reg.save_field(None, "Дата приёма", "date", None)
    doc_id = reg.save_document(None, make_values(t, "П-1"), {f_date: "2026-03-01"})
    dlg = DocDialog(reg, doc_id=doc_id)
    dlg.unlock.setChecked(True)
    dlg.custom_widgets[f_chk].setChecked(True)
    dlg.custom_widgets[f_date].de.setDate(dlg.custom_widgets[f_date].de.date().fromString("2026-04-02", "yyyy-MM-dd"))
    dlg.save()
    details = reg.history(doc_id)[0]["details"]
    assert "Срочно: — → да" in details and "Дата приёма: 01.03.2026 → 02.04.2026" in details


def test_history_records_dropped_foreign_field(qapp, reg, type_ids, no_dialogs):
    t, p = type_ids["Приказ"], type_ids["Письмо"]
    f_order = reg.save_field(None, "Основание", "text", t)
    doc_id = reg.save_document(None, make_values(t, "1"), {f_order: "записка"})
    dlg = DocDialog(reg, doc_id=doc_id)
    dlg.unlock.setChecked(True)
    dlg.type_cb.setCurrentIndex(dlg.type_cb.findData(p))
    dlg.save()
    assert reg.document(doc_id).custom == {}
    assert "Основание: записка → —" in reg.history(doc_id)[0]["details"]


def test_preview_ignores_cancel_by_trashed_document(qapp, reg, type_ids, no_dialogs):
    t = type_ids["Приказ"]
    canc = reg.save_document(None, make_values(t, "О-1", "2026-01-01"), {})
    doc_id = reg.save_document(None, make_values(t, "П-1", "2026-01-01", cancelled_by=canc), {})
    reg.trash_document(canc)
    assert reg.document(doc_id).status != st.STATUS_CANCELLED
    dlg = DocDialog(reg, doc_id=doc_id)
    assert st.STATUS_CANCELLED not in dlg.calc_label.text()
