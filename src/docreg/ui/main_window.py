"""Главное окно: список видов документов слева, таблица справа, поиск, напоминание."""
import html
import json
import os

from PySide6.QtCore import QSortFilterProxyModel, Qt, QTimer
from PySide6.QtGui import QAction, QBrush, QColor, QKeySequence, QStandardItemModel
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QComboBox, QFileDialog, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMainWindow, QMenu, QMessageBox, QSizePolicy, QSplitter,
    QTableView, QToolBar, QVBoxLayout, QWidget,
)

from .. import APP_NAME, __version__
from .. import archive, importer, report
from .. import status as st
from ..formats import fmt_date, natural_key, parse_number
from ..storage import (
    FILTER_VALID, ROLE_ATTACH, ROLE_SIGNED, ROLE_SOURCE, custom_text, extension_text, filter_documents,
    links_summary, reminders,
)
from .common import STATUS_COLORS, SortItem, open_path
from .doc_dialog import DocDialog
from .files_dialog import FilesCheckDialog
from .filter_bar import FilterBar
from .report_dialog import ReportDialog
from .settings_dialog import SettingsDialog
from .trash_dialog import TrashDialog


# Номера базовых столбцов таблицы
COL_TYPE, COL_NUMBER, COL_STATUS, COL_SIGN, COL_TERM, COL_END, COL_LEFT, COL_SUBJECT, \
    COL_RESP, COL_SOURCE, COL_SIGNED, COL_ATTACH, COL_CANCEL, COL_LINKS = range(14)

DEFAULT_WIDTHS = {"Вид": 140, "Номер": 90, "Статус": 105, "Дата подписания": 110, "Срок, дн.": 75,
                  "Действует до": 100, "Осталось дн.": 90, "Краткое содержание": 300,
                  "Ответственный": 140, "Исходник": 75, "PDF": 60, "Приложений": 85,
                  "Отменён документом": 200, "Продлён / изменён": 220, "Примечание": 220}

NO_VALUE_KEY = 10 ** 9      # ключ сортировки для пустых сроков/дат: в конце списка


def _bold(font):
    font.setBold(True)
    return font


class MainWindow(QMainWindow):
    BASE_COLS = ["Вид", "Номер", "Статус", "Дата подписания", "Срок, дн.", "Действует до",
                 "Осталось дн.", "Краткое содержание", "Ответственный", "Исходник", "PDF",
                 "Приложений", "Отменён документом", "Продлён / изменён"]

    def __init__(self, reg):
        super().__init__()
        self.reg = reg
        self.setWindowTitle(f"{APP_NAME} {__version__}")
        self.resize(1280, 720)

        self._build_menu()

        tb = QToolBar("Основные действия")
        tb.setMovable(False)
        tb.setToolButtonStyle(Qt.ToolButtonTextOnly)
        self.addToolBar(tb)
        tb.addAction(self.act_new)
        tb.addAction(self.act_open)
        tb.addAction(self.act_delete)
        tb.addAction(self.act_trash)
        tb.addSeparator()
        tb.addWidget(QLabel("  Найти: "))
        self.search = QLineEdit()
        self.search.setPlaceholderText("номер, содержание, ответственный…")
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumWidth(260)
        self.search.setMaximumWidth(360)
        self.search.textChanged.connect(self.refresh)
        tb.addWidget(self.search)
        tb.addWidget(QLabel("   Статус: "))
        self.status_cb = QComboBox()
        self.status_cb.addItem("Все", None)
        self.status_cb.addItem("Действующие (все)", FILTER_VALID)
        for s in st.ALL_STATUSES:
            self.status_cb.addItem(s, s)
        self.status_cb.currentIndexChanged.connect(self.refresh)
        tb.addWidget(self.status_cb)
        self.act_filter = QAction("Отбор по дате…", self)
        self.act_filter.setCheckable(True)
        self.act_filter.setToolTip("Отбор по периоду дат и по ответственному")
        self.act_filter.toggled.connect(self._toggle_filter)
        tb.addAction(self.act_filter)
        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        tb.addWidget(spacer)
        tb.addAction(self.act_report)
        tb.addSeparator()
        tb.addAction(self.act_export)
        tb.addAction(self.act_import)

        # слева — список видов документов, справа — таблица
        self.nav = QListWidget()
        self.nav.setMinimumWidth(170)
        self.nav.setSpacing(3)
        self.nav.currentRowChanged.connect(self._nav_changed)
        nav_box = QWidget()
        nv = QVBoxLayout(nav_box)
        nv.setContentsMargins(6, 4, 0, 4)
        nv.addWidget(QLabel("Виды документов"))
        nv.addWidget(self.nav)

        central = QWidget()
        v = QVBoxLayout(central)
        v.setContentsMargins(0, 4, 6, 4)
        self.view = QTableView()
        self.model = QStandardItemModel()
        self.proxy = QSortFilterProxyModel()
        self.proxy.setSourceModel(self.model)
        self.proxy.setSortRole(Qt.UserRole + 1)
        self.view.setModel(self.proxy)
        self.view.setSortingEnabled(True)
        self.view.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.view.setSelectionMode(QAbstractItemView.SingleSelection)
        self.view.setAlternatingRowColors(True)
        self.view.verticalHeader().hide()
        self.view.setWordWrap(False)
        self.view.doubleClicked.connect(self.open_doc)
        self.view.setContextMenuPolicy(Qt.CustomContextMenu)
        self.view.customContextMenuRequested.connect(self._row_menu)
        hh = self.view.horizontalHeader()
        hh.setSortIndicator(COL_SIGN, Qt.DescendingOrder)
        hh.setContextMenuPolicy(Qt.CustomContextMenu)
        hh.customContextMenuRequested.connect(self._header_menu)
        hh.sectionResized.connect(lambda *_: self._save_widths_later())
        self.filter_bar = FilterBar()
        self.filter_bar.setVisible(False)
        self.filter_bar.changed.connect(self.refresh)
        v.addWidget(self.filter_bar)
        v.addWidget(self.view)
        splitter = QSplitter(Qt.Horizontal)
        splitter.addWidget(nav_box)
        splitter.addWidget(central)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([210, 1070])
        splitter.setChildrenCollapsible(False)
        self.setCentralWidget(splitter)
        self._width_timer = QTimer(self, singleShot=True, interval=600, timeout=self._save_widths)
        self._loading = False
        # предупреждение о проблемах с файлами — постоянно справа в строке состояния
        self.files_warn = QLabel()
        self.files_warn.setStyleSheet("QLabel { color: #9b1c1c; }")
        self.files_warn.setVisible(False)
        self.statusBar().addPermanentWidget(self.files_warn)
        self.rebuild_tabs()

    # ---------- меню ----------
    def _action(self, text, fn, shortcut=None, tip=None):
        a = QAction(text, self)
        a.triggered.connect(lambda checked=False: fn())
        if shortcut:
            a.setShortcut(QKeySequence(shortcut))
        if tip:
            a.setStatusTip(tip)
            a.setToolTip(tip)
        return a

    def _build_menu(self):
        self.act_new = self._action("Новый документ", self.new_doc, "Ctrl+N",
                                    "Добавить документ выбранного слева вида")
        self.act_open = self._action("Открыть", self.open_doc, None,
                                     "Открыть карточку выбранного документа")
        self.act_based_on = self._action("Создать на основе…", self.new_doc_based_on, "Ctrl+Shift+N",
                                         "Новый документ с видом, сроком, содержанием, ответственным "
                                         "и своими полями выбранного документа")
        self.act_delete = self._action("Удалить", self.delete_doc, "Del",
                                       "Перенести выбранный документ в корзину (его можно восстановить)")
        self.act_trash = self._action("Корзина", self.open_trash, None,
                                      "Удалённые документы: восстановить или удалить навсегда")
        self.act_export = self._action("Экспорт базы…", self.export_archive, "Ctrl+E",
                                       "Сохранить всю базу с файлами в один zip-архив "
                                       "(резервная копия или перенос на другой компьютер)")
        self.act_import = self._action("Импорт базы…", self.import_archive, "Ctrl+I",
                                       "Загрузить базу из zip-архива (текущие данные будут заменены)")
        self.act_report = self._action("Отчёт в Excel…", self.export_report, "Ctrl+R",
                                       "Сохранить реестр, сводку по статусам и сроки в файл Excel")
        self.act_load_excel = self._action("Загрузить из Excel…", self.load_excel, None,
                                           "Добавить в реестр документы из таблицы Excel или CSV")

        mb = self.menuBar()
        m = mb.addMenu("Файл")
        m.addAction(self.act_report)
        m.addAction(self.act_load_excel)
        m.addAction(self._action("Шаблон для загрузки из Excel…", self.save_import_template))
        m.addSeparator()
        m.addAction(self.act_export)
        m.addAction(self.act_import)
        m.addAction(self._action("Открыть папку резервных копий", self.open_backup_dir))
        m.addSeparator()
        m.addAction(self._action("Выход", self.close, "Ctrl+Q"))

        m = mb.addMenu("Документ")
        for a in (self.act_new, self.act_based_on, self.act_open, self.act_delete, self.act_trash):
            m.addAction(a)
        m.addSeparator()
        m.addAction(self._action("Найти…", lambda: self.search.setFocus(), "Ctrl+F"))

        m = mb.addMenu("Сервис")
        m.addAction(self._action("Настройки…", self.settings, None,
                                 "Срок предупреждения, виды документов, свои поля, резервные копии"))
        m.addAction(self._action("Показать истекающие документы", lambda: self.remind(force=True)))
        m.addAction(self._action("Проверить файлы…", self.check_files, None,
                                 "Найти отсутствующие файлы и лишние файлы в папке данных"))

        m = mb.addMenu("Справка")
        m.addAction(self._action("Где хранятся данные", self.show_data_location))
        m.addAction(self._action("О программе", self.about))

    # ---------- список видов слева ----------
    def rebuild_tabs(self):
        """Перестраивает список видов документов (после изменения настроек, восстановления)."""
        cur = self.current_type() if self.nav.count() else None
        self.nav.blockSignals(True)
        self.nav.clear()
        it = QListWidgetItem("Все документы")
        it.setData(Qt.UserRole, None)
        self.nav.addItem(it)
        for t in self.reg.types():
            it = QListWidgetItem(t["name"])
            it.setData(Qt.UserRole, t["id"])
            it.setData(Qt.UserRole + 1, t["name"])
            self.nav.addItem(it)
        row = next((i for i in range(self.nav.count())
                    if self.nav.item(i).data(Qt.UserRole) == cur), 0)
        self.nav.setCurrentRow(row)
        self.nav.blockSignals(False)
        self.refresh()

    def _nav_changed(self, _):
        self.refresh()

    def current_type(self):
        it = self.nav.currentItem()
        return it.data(Qt.UserRole) if it else None

    def _update_nav_counts(self, all_docs):
        for i in range(self.nav.count()):
            it = self.nav.item(i)
            tid = it.data(Qt.UserRole)
            n = sum(1 for d in all_docs if tid is None or d.type_id == tid)
            name = "Все документы" if tid is None else it.data(Qt.UserRole + 1)
            it.setText(f"{name} ({n})")

    def _tab_key(self):
        return f"cols_{self.current_type() or 'all'}"

    # ---------- таблица ----------
    @staticmethod
    def _field_item(kind, val):
        val = val or ""
        text = custom_text(kind, val)
        if kind == "check":
            return SortItem(text, 1 if text else 0)
        if kind == "number":
            num = parse_number(val)
            return SortItem(text, num if num is not None else -1e18)
        return SortItem(text, val)

    def _make_row(self, d, fields):
        src, sig = d.file_of(ROLE_SOURCE), d.file_of(ROLE_SIGNED)
        n_att = sum(1 for f in d.files if f["role"] == ROLE_ATTACH)
        cancelled = d.status == st.STATUS_CANCELLED
        row = [
            SortItem(d.type_name),
            SortItem(d.number, natural_key(d.number)),
            SortItem(d.status, st.ALL_STATUSES.index(d.status)),
            SortItem(fmt_date(d.sign_date), d.sign_date or ""),
            SortItem(str(d.term_days) if d.term_days else "бессрочно", d.term_days or NO_VALUE_KEY),
            SortItem(fmt_date(d.end_date), d.end_date.isoformat() if d.end_date else "9999"),
            SortItem("" if d.days_left is None or cancelled else str(d.days_left),
                     d.days_left if d.days_left is not None and not cancelled else NO_VALUE_KEY),
            SortItem(d.subject.replace("\n", " ")),
            SortItem(d.responsible),
            SortItem("есть" if src else "—", 1 if src else 0),
            SortItem("есть" if sig else "—", 1 if sig else 0),
            SortItem(str(n_att) if n_att else "", n_att),
            SortItem(d.cancelled_by_label),
            SortItem(links_summary(d)),
        ]
        row += [self._field_item(f["kind"], d.custom.get(f["id"])) for f in fields]
        row.append(SortItem(d.note.replace("\n", " ")))
        row[COL_TYPE].setData(d.id, Qt.UserRole)
        if src:
            row[COL_SOURCE].setToolTip(src["orig_name"] + "\nДвойной щелчок — открыть")
        if sig:
            row[COL_SIGNED].setToolTip(sig["orig_name"] + "\nДвойной щелчок — открыть")
        if d.subject:
            row[COL_SUBJECT].setToolTip(d.subject)
        if d.extended_by:
            base = f"по сроку — до {fmt_date(d.base_end_date)}\n" if d.base_end_date else ""
            row[COL_END].setToolTip(f"{base}продлён {extension_text(d.extended_by)}: {d.extended_by['label']}")
            row[COL_END].setFont(_bold(row[COL_END].font()))
        if row[COL_LINKS].text():
            row[COL_LINKS].setToolTip(row[COL_LINKS].text().replace("; ", "\n"))
        bg, fg = STATUS_COLORS[d.status]
        row[COL_STATUS].setBackground(QBrush(QColor(bg)))
        row[COL_STATUS].setForeground(QBrush(QColor(fg)))
        font = row[COL_STATUS].font()
        font.setBold(True)
        row[COL_STATUS].setFont(font)
        if d.days_left is not None and d.days_left < 0 and not cancelled:
            row[COL_LEFT].setForeground(QBrush(QColor("#b42318")))
        if cancelled:
            for i, it in enumerate(row):
                if i != COL_STATUS:
                    it.setForeground(QBrush(QColor("#8a8a8a")))
        for i in (COL_NUMBER, COL_SIGN, COL_TERM, COL_END, COL_LEFT, COL_SOURCE, COL_SIGNED, COL_ATTACH):
            row[i].setTextAlignment(Qt.AlignCenter)
        return row

    def refresh(self):
        self._loading = True
        keep_id = self.selected_id()
        tid = self.current_type()
        all_docs = self.reg.documents()
        fields = self.reg.fields(all_types=True) if tid is None else self.reg.fields(tid)
        cols = self.BASE_COLS + [f["name"] for f in fields] + ["Примечание"]
        self.filter_bar.set_responsibles(self.reg.responsibles())
        docs = filter_documents(all_docs, tid, self.search.text(), self.status_cb.currentData(),
                                **self.filter_bar.criteria())

        hh = self.view.horizontalHeader()
        sort_col, sort_ord = hh.sortIndicatorSection(), hh.sortIndicatorOrder()
        self.model.clear()
        self.model.setHorizontalHeaderLabels(cols)
        for d in docs:
            self.model.appendRow(self._make_row(d, fields))

        self.view.setColumnHidden(COL_TYPE, tid is not None)
        self._restore_columns(cols)
        if 0 <= sort_col < len(cols):
            self.view.sortByColumn(sort_col, sort_ord)
        else:
            self.view.sortByColumn(COL_SIGN, Qt.DescendingOrder)
        self._select_id(keep_id)
        n_trash = self.reg.trash_count()
        self.act_trash.setText(f"Корзина ({n_trash})" if n_trash else "Корзина")
        self._update_status(all_docs)
        self._update_nav_counts(all_docs)
        self._loading = False

    def _select_id(self, doc_id):
        if doc_id is None:
            return
        for r in range(self.model.rowCount()):
            if self.model.item(r, COL_TYPE).data(Qt.UserRole) == doc_id:
                idx = self.proxy.mapFromSource(self.model.index(r, COL_NUMBER))
                self.view.setCurrentIndex(idx)
                self.view.scrollTo(idx)
                return

    def _update_status(self, all_docs):
        scope = filter_documents(all_docs, self.current_type())
        cnt = {s: sum(1 for d in scope if d.status == s) for s in st.ALL_STATUSES}
        parts = [f"{s}: {cnt[s]}" for s in st.ALL_STATUSES if cnt[s]]
        shown = self.proxy.rowCount()
        extra = f"   |   отбор: {self.filter_bar.describe()}" if self.filter_bar.is_active() else ""
        self.statusBar().showMessage(f"Показано {shown} из {len(scope)}   |   " + "   ".join(parts) + extra)

    # ---------- настройки столбцов (скрытые, ширина) ----------
    def _col_settings(self):
        try:
            saved = json.loads(self.reg.setting(self._tab_key(), "{}") or "{}")
        except ValueError:
            saved = {}
        if not isinstance(saved, dict):
            saved = {}
        if not isinstance(saved.get("hidden"), list):
            saved["hidden"] = []
        if not isinstance(saved.get("widths"), dict):
            saved["widths"] = {}
        return saved

    def _store_col_settings(self, saved):
        self.reg.set_setting(self._tab_key(), json.dumps(saved, ensure_ascii=False))

    def _restore_columns(self, cols):
        saved = self._col_settings()
        hidden, widths = saved["hidden"], saved["widths"]
        for i, name in enumerate(cols):
            if i == COL_TYPE and self.current_type() is not None:
                continue
            self.view.setColumnHidden(i, name in hidden)
            try:
                width = int(widths.get(name, DEFAULT_WIDTHS.get(name, 130)))
            except (TypeError, ValueError):
                width = DEFAULT_WIDTHS.get(name, 130)
            self.view.setColumnWidth(i, max(30, width))

    def _save_widths_later(self):
        if not self._loading:
            self._width_timer.start()

    def _save_widths(self):
        saved = self._col_settings()
        for i in range(self.model.columnCount()):
            if not self.view.isColumnHidden(i):
                saved["widths"][self.model.headerData(i, Qt.Horizontal)] = self.view.columnWidth(i)
        self._store_col_settings(saved)

    def _header_menu(self, pos):
        menu = QMenu(self)
        hidden = set(self._col_settings()["hidden"])
        menu.addSection("Показывать столбцы")
        for i in range(self.model.columnCount()):
            if i == COL_TYPE and self.current_type() is not None:
                continue
            name = self.model.headerData(i, Qt.Horizontal)
            a = menu.addAction(name)
            a.setCheckable(True)
            a.setChecked(name not in hidden)
            a.toggled.connect(lambda on, n=name: self._toggle_col(n, on))
        menu.addSeparator()
        menu.addAction("Добавить своё поле…", self.settings)
        menu.exec(self.view.horizontalHeader().mapToGlobal(pos))

    def _toggle_col(self, name, on):
        saved = self._col_settings()
        hidden = set(saved["hidden"])
        if on:
            hidden.discard(name)
        else:
            hidden.add(name)
        saved["hidden"] = sorted(hidden)
        self._store_col_settings(saved)
        self.refresh()

    # ---------- действия ----------
    def selected_id(self):
        idx = self.view.currentIndex()
        if not idx.isValid():
            return None
        src = self.proxy.mapToSource(idx)
        item = self.model.item(src.row(), COL_TYPE)
        return item.data(Qt.UserRole) if item else None

    def new_doc(self):
        if not self.reg.types():
            QMessageBox.information(self, "Нет видов", "Добавьте вид документа в настройках.")
            return
        if DocDialog(self.reg, type_id=self.current_type(), parent=self).exec():
            self.refresh()

    def new_doc_based_on(self):
        doc_id = self.selected_id()
        if not doc_id:
            QMessageBox.information(self, "Создать на основе", "Выберите в таблице документ-образец.")
            return
        if DocDialog(self.reg, base_id=doc_id, parent=self).exec():
            self.refresh()

    def open_doc(self, index=None):
        doc_id = self.selected_id()
        if not doc_id:
            return
        if index is not None and hasattr(index, "column"):
            col = self.proxy.mapToSource(index).column()
            role = {COL_SOURCE: ROLE_SOURCE, COL_SIGNED: ROLE_SIGNED}.get(col)
            if role:
                d = self.reg.document(doc_id)
                f = d.file_of(role) if d else None
                if f:
                    open_path(self.reg.abs_path(f))
                    return
        DocDialog(self.reg, doc_id=doc_id, parent=self).exec()
        self.refresh()

    def delete_doc(self):
        doc_id = self.selected_id()
        if not doc_id:
            return
        d = self.reg.document(doc_id)
        if d is None or d.in_trash:
            self.refresh()
            return
        text = f"Перенести в корзину документ «{d.label}»?"
        cancels = self.reg.cancels_of(doc_id)
        if cancels:
            text += (f"\n\nОн отменяет другие документы ({len(cancels)}). Пока он в корзине, "
                     "они снова считаются действующими.")
        text += "\n\nДокумент можно восстановить из корзины вместе с файлами и историей."
        if QMessageBox.question(self, "Удаление документа", text) != QMessageBox.Yes:
            return
        self.reg.trash_document(doc_id)
        self.refresh()

    def open_trash(self):
        dlg = TrashDialog(self.reg, self)
        dlg.exec()
        if dlg.changed:
            self.refresh()

    def check_files(self):
        dlg = FilesCheckDialog(self.reg, self)
        dlg.exec()
        self._show_files_warning(dlg.result_check)
        if dlg.changed:
            self.refresh()

    def _show_files_warning(self, chk):
        n = len(chk.missing) if chk else 0
        self.files_warn.setText(f"Не найдено файлов: {n} (Сервис → Проверить файлы)  ")
        self.files_warn.setVisible(n > 0)

    def _row_menu(self, pos):
        doc_id = self.selected_id()
        if not doc_id:
            return
        d = self.reg.document(doc_id)
        if d is None:
            return
        menu = QMenu(self)
        menu.addAction("Открыть карточку", self.open_doc)
        menu.addAction("Создать на основе…", self.new_doc_based_on)
        for role, title in ((ROLE_SOURCE, "Открыть исходник (Word)"), (ROLE_SIGNED, "Открыть подписанный (PDF)")):
            f = d.file_of(role)
            a = menu.addAction(title, lambda f=f: open_path(self.reg.abs_path(f)))
            a.setEnabled(bool(f))
        menu.addAction("Открыть папку документа", lambda: open_path(self.reg.doc_folder(doc_id)))
        menu.addSeparator()
        menu.addAction("Удалить в корзину…", self.delete_doc)
        menu.exec(self.view.viewport().mapToGlobal(pos))

    def settings(self):
        SettingsDialog(self.reg, self).exec()
        self.rebuild_tabs()

    def remind(self, force=False):
        if not force and self.reg.setting("remind", "1") != "1":
            return
        exp, recent = reminders(self.reg.documents())
        if not exp and not recent:
            if force:
                QMessageBox.information(self, "Сроки документов",
                                        "Нет документов, которые скоро истекают или недавно истекли.")
            return
        lines = []
        if exp:
            lines.append(f"<b>Истекают в ближайшие {self.reg.warn_days} дн.:</b>")
            lines += [f"• {html.escape(d.label)} — до {d.end_date:%d.%m.%Y} (осталось {d.days_left} дн.)"
                      for d in exp]
        if recent:
            lines.append("<br><b>Истекли за последние 30 дней:</b>")
            lines += [f"• {html.escape(d.label)} — истёк {d.end_date:%d.%m.%Y}" for d in recent]
        QMessageBox.information(self, "Сроки документов", "<br>".join(lines))

    def startup(self):
        """Действия после открытия окна: архив, очистка корзины, проверка файлов, напоминание."""
        if archive.backup_due(self.reg):
            try:
                path = archive.run_backup(self.reg)
                self.statusBar().showMessage(f"Создана резервная копия: {path}", 15000)
            except Exception as e:
                QMessageBox.warning(self, "Резервная копия",
                                    f"Не удалось создать автоматическую резервную копию:\n{e}\n\n"
                                    "Проверьте папку резервных копий в настройках.")
        try:
            if self.reg.purge_expired_trash():
                self.refresh()
            self._show_files_warning(self.reg.check_files())
        except Exception as e:      # обслуживание не должно мешать работе
            self.statusBar().showMessage(f"Обслуживание при запуске не выполнено: {e}", 15000)
        self.remind()

    # ---------- отчёт ----------
    def shown_documents(self):
        """Документы в том порядке, в каком они сейчас показаны в таблице."""
        by_id = {d.id: d for d in self.reg.documents()}
        out = []
        for r in range(self.proxy.rowCount()):
            src = self.proxy.mapToSource(self.proxy.index(r, COL_TYPE))
            d = by_id.get(self.model.item(src.row(), COL_TYPE).data(Qt.UserRole))
            if d:
                out.append(d)
        return out

    def shown_scope(self):
        """Описание отбора в таблице словами: вид, поиск, статус."""
        it = self.nav.currentItem()
        parts = [it.data(Qt.UserRole + 1) if it and it.data(Qt.UserRole) else "все виды"]
        if self.search.text().strip():
            parts.append(f"поиск «{self.search.text().strip()}»")
        if self.status_cb.currentData():
            parts.append(f"статус «{self.status_cb.currentText()}»")
        if self.filter_bar.is_active():
            parts.append(self.filter_bar.describe())
        return ", ".join(parts)

    def _toggle_filter(self, on):
        """Показать панель отбора; при скрытии отбор сбрасывается, чтобы не действовал незаметно."""
        self.filter_bar.setVisible(on)
        if not on and self.filter_bar.is_active():
            self.filter_bar.reset()

    def export_report(self):
        shown = self.shown_documents()
        dlg = ReportDialog(len(self.reg.documents()), len(shown), self.shown_scope(),
                           self.reg.setting("report_open", "1") == "1", self)
        if not dlg.exec():
            return
        self.reg.set_setting("report_open", "1" if dlg.open_after.isChecked() else "0")
        folder = self.reg.setting("report_dir") or ""
        path, _ = QFileDialog.getSaveFileName(
            self, "Отчёт в Excel", os.path.join(folder, report.default_name()), "Книга Excel (*.xlsx)")
        if not path:
            return
        if not path.lower().endswith(".xlsx"):
            path += ".xlsx"
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            if dlg.only_shown:
                n = report.build_report(self.reg, path, shown, scope=self.shown_scope())
            else:
                n = report.build_report(self.reg, path)
        except report.ReportError as e:
            QMessageBox.warning(self, "Отчёт в Excel", str(e))
            return
        finally:
            QApplication.restoreOverrideCursor()
        self.reg.set_setting("report_dir", os.path.dirname(path))
        if dlg.open_after.isChecked():
            open_path(path)
        else:
            self.statusBar().showMessage(f"Отчёт сохранён ({n} док.): {path}", 15000)

    # ---------- загрузка из Excel ----------
    def load_excel(self):
        from .import_dialog import ImportDialog
        folder = self.reg.setting("import_dir") or ""
        path, _ = QFileDialog.getOpenFileName(
            self, "Загрузить документы из Excel", folder,
            "Таблицы (*.xlsx *.xlsm *.csv);;Книга Excel (*.xlsx *.xlsm);;CSV (*.csv);;Все файлы (*.*)")
        if not path:
            return
        self.reg.set_setting("import_dir", os.path.dirname(path))
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            dlg = ImportDialog(self.reg, path, self.current_type(), self)
        except importer.ImportFileError as e:
            QMessageBox.warning(self, "Загрузка из Excel", str(e))
            return
        finally:
            QApplication.restoreOverrideCursor()
        if not dlg.exec():
            return
        self.rebuild_tabs()
        QMessageBox.information(
            self, "Загрузка из Excel",
            f"Загружено документов: {len(dlg.imported)}.\n\n"
            f"Состояние до загрузки сохранено в:\n{dlg.safety}")

    def save_import_template(self):
        folder = self.reg.setting("import_dir") or ""
        path, _ = QFileDialog.getSaveFileName(self, "Шаблон для загрузки",
                                              os.path.join(folder, "Шаблон загрузки документов.xlsx"),
                                              "Книга Excel (*.xlsx)")
        if not path:
            return
        if not path.lower().endswith(".xlsx"):
            path += ".xlsx"
        try:
            importer.write_template(self.reg, path)
        except importer.ImportFileError as e:
            QMessageBox.warning(self, "Шаблон", str(e))
            return
        open_path(path)

    # ---------- архивы ----------
    def export_archive(self):
        default = archive.archive_name()
        path, _ = QFileDialog.getSaveFileName(self, "Экспорт базы в архив", default,
                                              "Архив реестра (*.zip)")
        if not path:
            return
        if not path.lower().endswith(".zip"):
            path += ".zip"
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            m = archive.export_archive(self.reg, path)
        except Exception as e:
            QMessageBox.critical(self, "Архив", f"Не удалось создать архив:\n{e}")
            return
        finally:
            QApplication.restoreOverrideCursor()
        QMessageBox.information(
            self, "Архив создан",
            f"Архив сохранён:\n{path}\n\nДокументов: {m['documents']}, файлов: {m['files']}.\n\n"
            "Чтобы перенести реестр на другой компьютер, скопируйте этот файл\n"
            "и нажмите там кнопку «Импорт базы…».")

    def import_archive(self):
        path, _ = QFileDialog.getOpenFileName(self, "Импорт базы из архива", archive.backup_dir(self.reg),
                                              "Архив реестра (*.zip)")
        if not path:
            return
        try:
            m = archive.read_manifest(path)
        except archive.ArchiveError as e:
            QMessageBox.critical(self, "Архив", str(e))
            return
        created = m.get("created_at", "неизвестно")
        docs = m.get("documents", "?")
        files = m.get("files", "?")
        current = len(self.reg.documents())
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("Импорт базы")
        box.setText("Текущие данные будут заменены содержимым архива.")
        box.setInformativeText(
            f"Архив от {created}: документов {docs}, файлов {files}.\n"
            f"Сейчас в реестре документов: {current}.\n\n"
            "Перед заменой текущее состояние будет автоматически сохранено\n"
            "в папку резервных копий (файл before_import_…zip).")
        b_ok = box.addButton("Заменить данные", QMessageBox.DestructiveRole)
        box.addButton("Отмена", QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is not b_ok:
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            m, safety = archive.import_archive(self.reg, path)
        except Exception as e:
            QMessageBox.critical(self, "Архив", f"Восстановление не выполнено, данные не изменены:\n{e}")
            return
        finally:
            QApplication.restoreOverrideCursor()
            self.rebuild_tabs()
        QMessageBox.information(
            self, "Готово",
            f"База загружена из архива.\nДокументов: {len(self.reg.documents())}.\n\n"
            f"Прежнее состояние сохранено в:\n{safety}")

    def open_backup_dir(self):
        open_path(archive.backup_dir(self.reg))

    def show_data_location(self):
        QMessageBox.information(
            self, "Где хранятся данные",
            f"Папка данных:\n{self.reg.data_dir}\n\n"
            "• registry.db — база реестра\n"
            "• files — прикреплённые файлы (по папке на документ)\n"
            "• backup — резервные копии\n"
            "• lost_files — файлы, убранные при проверке файлов\n\n"
            f"Папка резервных копий (архивы):\n{archive.backup_dir(self.reg)}")

    def about(self):
        QMessageBox.about(
            self, "О программе",
            f"<b>{APP_NAME}</b><br>Версия {__version__}<br><br>"
            "Учёт документов со сроком действия: статусы, файлы Word и PDF,<br>"
            "защита от изменений, история, резервные копии.")
