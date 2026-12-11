"""Главное окно: список видов документов слева, таблица справа, поиск, напоминание."""
import json

from PySide6.QtCore import QSortFilterProxyModel, Qt, QTimer
from PySide6.QtGui import QAction, QBrush, QColor, QKeySequence, QStandardItemModel
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QComboBox, QFileDialog, QInputDialog, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMainWindow, QMenu, QMessageBox, QSizePolicy, QSplitter,
    QTableView, QToolBar, QVBoxLayout, QWidget,
)

from .. import APP_NAME, __version__
from .. import archive
from .. import status as st
from ..storage import ROLE_ATTACH, ROLE_SIGNED, ROLE_SOURCE, fmt_date
from .common import STATUS_COLORS, SortItem, open_path
from .doc_dialog import DocDialog
from .settings_dialog import SettingsDialog


class MainWindow(QMainWindow):
    BASE_COLS = ["Вид", "Номер", "Статус", "Дата подписания", "Срок, дн.", "Действует до",
                 "Осталось дн.", "Краткое содержание", "Ответственный", "Исходник", "PDF",
                 "Приложений", "Отменён документом"]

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
        self.status_cb.addItem("Действующие (все)", "__valid__")
        for s in st.ALL_STATUSES:
            self.status_cb.addItem(s, s)
        self.status_cb.currentIndexChanged.connect(self.refresh)
        tb.addWidget(self.status_cb)
        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        tb.addWidget(spacer)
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
        hh.setSortIndicator(3, Qt.DescendingOrder)
        hh.setContextMenuPolicy(Qt.CustomContextMenu)
        hh.customContextMenuRequested.connect(self._header_menu)
        hh.sectionResized.connect(lambda *_: self._save_widths_later())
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
        self.act_delete = self._action("Удалить", self.delete_doc, None,
                                       "Удалить выбранный документ вместе с файлами")
        self.act_export = self._action("Экспорт базы…", self.export_archive, "Ctrl+E",
                                       "Сохранить всю базу с файлами в один zip-архив "
                                       "(резервная копия или перенос на другой компьютер)")
        self.act_import = self._action("Импорт базы…", self.import_archive, "Ctrl+I",
                                       "Загрузить базу из zip-архива (текущие данные будут заменены)")

        mb = self.menuBar()
        m = mb.addMenu("Файл")
        m.addAction(self.act_export)
        m.addAction(self.act_import)
        m.addAction(self._action("Открыть папку резервных копий", self.open_backup_dir))
        m.addSeparator()
        m.addAction(self._action("Выход", self.close, "Ctrl+Q"))

        m = mb.addMenu("Документ")
        for a in (self.act_new, self.act_open, self.act_delete):
            m.addAction(a)
        m.addSeparator()
        m.addAction(self._action("Найти…", lambda: self.search.setFocus(), "Ctrl+F"))

        m = mb.addMenu("Сервис")
        m.addAction(self._action("Настройки…", self.settings, None,
                                 "Срок предупреждения, виды документов, свои поля, резервные копии"))
        m.addAction(self._action("Показать истекающие документы", lambda: self.remind(force=True)))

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
    def refresh(self):
        self._loading = True
        tid = self.current_type()
        all_docs = self.reg.documents()
        fields = self.reg.fields(all_types=True) if tid is None else self.reg.fields(tid)
        cols = self.BASE_COLS + [f["name"] for f in fields] + ["Примечание"]
        docs = [d for d in all_docs if tid is None or d.type_id == tid]
        q = self.search.text().strip().lower()
        if q:
            docs = [d for d in docs if q in " ".join(
                [d.number, d.subject, d.responsible, d.note, d.type_name, d.cancelled_by_label]
                + [str(x) for x in d.custom.values()]).lower()]
        status_filter = self.status_cb.currentData()
        if status_filter == "__valid__":
            docs = [d for d in docs if d.status in st.VALID_STATUSES]
        elif status_filter:
            docs = [d for d in docs if d.status == status_filter]

        sort_col = self.view.horizontalHeader().sortIndicatorSection()
        sort_ord = self.view.horizontalHeader().sortIndicatorOrder()
        self.model.clear()
        self.model.setHorizontalHeaderLabels(cols)
        for d in docs:
            src, sig = d.file_of(ROLE_SOURCE), d.file_of(ROLE_SIGNED)
            n_att = sum(1 for f in d.files if f["role"] == ROLE_ATTACH)
            row = [
                SortItem(d.type_name),
                SortItem(d.number, d.number.zfill(20)),
                SortItem(d.status, st.ALL_STATUSES.index(d.status)),
                SortItem(fmt_date(d.sign_date), d.sign_date or ""),
                SortItem(str(d.term_days) if d.term_days else "бессрочно", d.term_days or 10 ** 9),
                SortItem(fmt_date(d.end_date), d.end_date.isoformat() if d.end_date else "9999"),
                SortItem("" if d.days_left is None or d.status == st.STATUS_CANCELLED else str(d.days_left),
                         d.days_left if d.days_left is not None else 10 ** 9),
                SortItem(d.subject.replace("\n", " ")),
                SortItem(d.responsible),
                SortItem("есть" if src else "—", 1 if src else 0),
                SortItem("есть" if sig else "—", 1 if sig else 0),
                SortItem(str(n_att) if n_att else "", n_att),
                SortItem(d.cancelled_by_label),
            ]
            for f in fields:
                val = d.custom.get(f["id"], "") or ""
                if f["kind"] == "date":
                    row.append(SortItem(fmt_date(val), val))
                elif f["kind"] == "check":
                    row.append(SortItem("да" if val else "", 1 if val else 0))
                elif f["kind"] == "number":
                    try:
                        row.append(SortItem(val, float(val)))
                    except ValueError:
                        row.append(SortItem(val, -1e18))
                else:
                    row.append(SortItem(val))
            row.append(SortItem(d.note.replace("\n", " ")))
            row[0].setData(d.id, Qt.UserRole)
            if src:
                row[9].setToolTip(src["orig_name"] + "\nДвойной щелчок — открыть")
            if sig:
                row[10].setToolTip(sig["orig_name"] + "\nДвойной щелчок — открыть")
            if d.subject:
                row[7].setToolTip(d.subject)
            bg, fg = STATUS_COLORS[d.status]
            row[2].setBackground(QBrush(QColor(bg)))
            row[2].setForeground(QBrush(QColor(fg)))
            f = row[2].font()
            f.setBold(True)
            row[2].setFont(f)
            if d.days_left is not None and d.days_left < 0 and d.status != st.STATUS_CANCELLED:
                row[6].setForeground(QBrush(QColor("#b42318")))
            if d.status == st.STATUS_CANCELLED:
                for i, it in enumerate(row):
                    if i != 2:
                        it.setForeground(QBrush(QColor("#8a8a8a")))
            for i in (1, 3, 4, 5, 6, 9, 10, 11):
                row[i].setTextAlignment(Qt.AlignCenter)
            self.model.appendRow(row)

        self.view.setColumnHidden(0, tid is not None)
        self._restore_columns(cols)
        if sort_col >= 0:
            self.view.sortByColumn(sort_col, sort_ord)
        else:
            self.view.sortByColumn(3, Qt.DescendingOrder)
        self._update_status(all_docs)
        self._update_nav_counts(all_docs)
        self._loading = False

    def _update_status(self, all_docs):
        tid = self.current_type()
        scope = [d for d in all_docs if tid is None or d.type_id == tid]
        cnt = {s: sum(1 for d in scope if d.status == s) for s in st.ALL_STATUSES}
        parts = [f"{s}: {cnt[s]}" for s in st.ALL_STATUSES if cnt[s]]
        shown = self.proxy.rowCount()
        self.statusBar().showMessage(f"Показано {shown} из {len(scope)}   |   " + "   ".join(parts))

    def _restore_columns(self, cols):
        try:
            saved = json.loads(self.reg.setting(self._tab_key(), "{}"))
        except ValueError:
            saved = {}
        hidden, widths = saved.get("hidden", []), saved.get("widths", {})
        defaults = {"Вид": 140, "Номер": 90, "Статус": 105, "Дата подписания": 110, "Срок, дн.": 75,
                    "Действует до": 100, "Осталось дн.": 90, "Краткое содержание": 300,
                    "Ответственный": 140, "Исходник": 75, "PDF": 60, "Приложений": 85,
                    "Отменён документом": 200, "Примечание": 220}
        for i, name in enumerate(cols):
            if i == 0 and self.current_type() is not None:
                continue
            self.view.setColumnHidden(i, name in hidden)
            self.view.setColumnWidth(i, int(widths.get(name, defaults.get(name, 130))))

    def _save_widths_later(self):
        if not self._loading:
            self._width_timer.start()

    def _save_widths(self):
        cols = [self.model.headerData(i, Qt.Horizontal) for i in range(self.model.columnCount())]
        try:
            saved = json.loads(self.reg.setting(self._tab_key(), "{}"))
        except ValueError:
            saved = {}
        saved["widths"] = {c: self.view.columnWidth(i) for i, c in enumerate(cols)
                           if not self.view.isColumnHidden(i)} | {
            k: v for k, v in saved.get("widths", {}).items() if k in saved.get("hidden", [])}
        self.reg.set_setting(self._tab_key(), json.dumps(saved, ensure_ascii=False))

    def _header_menu(self, pos):
        menu = QMenu(self)
        try:
            saved = json.loads(self.reg.setting(self._tab_key(), "{}"))
        except ValueError:
            saved = {}
        hidden = set(saved.get("hidden", []))
        menu.addSection("Показывать столбцы")
        for i in range(self.model.columnCount()):
            name = self.model.headerData(i, Qt.Horizontal)
            if i == 0 and self.current_type() is not None:
                continue
            a = menu.addAction(name)
            a.setCheckable(True)
            a.setChecked(name not in hidden)
            a.toggled.connect(lambda on, n=name: self._toggle_col(n, on))
        menu.addSeparator()
        menu.addAction("Добавить своё поле…", self.settings)
        menu.exec(self.view.horizontalHeader().mapToGlobal(pos))

    def _toggle_col(self, name, on):
        try:
            saved = json.loads(self.reg.setting(self._tab_key(), "{}"))
        except ValueError:
            saved = {}
        hidden = set(saved.get("hidden", []))
        hidden.discard(name) if on else hidden.add(name)
        saved["hidden"] = sorted(hidden)
        self.reg.set_setting(self._tab_key(), json.dumps(saved, ensure_ascii=False))
        self.refresh()

    # ---------- действия ----------
    def selected_id(self):
        idx = self.view.currentIndex()
        if not idx.isValid():
            return None
        src = self.proxy.mapToSource(idx)
        return self.model.item(src.row(), 0).data(Qt.UserRole)

    def new_doc(self):
        if not self.reg.types():
            QMessageBox.information(self, "Нет видов", "Добавьте вид документа в настройках.")
            return
        if DocDialog(self.reg, type_id=self.current_type(), parent=self).exec():
            self.refresh()

    def open_doc(self, index=None):
        doc_id = self.selected_id()
        if not doc_id:
            return
        if index is not None and hasattr(index, "column"):
            col = self.proxy.mapToSource(index).column()
            role = {9: ROLE_SOURCE, 10: ROLE_SIGNED}.get(col)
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
        text, ok = QInputDialog.getText(
            self, "Удаление документа",
            f"Будет удалён документ «{d.label}» и все его файлы ({len(d.files)}).\n"
            f"Это нельзя отменить. Для подтверждения введите номер документа:")
        if ok:
            if text.strip() == d.number:
                self.reg.delete_document(doc_id)
                self.refresh()
            else:
                QMessageBox.information(self, "Удаление", "Номер не совпал — документ не удалён.")

    def _row_menu(self, pos):
        doc_id = self.selected_id()
        if not doc_id:
            return
        d = self.reg.document(doc_id)
        menu = QMenu(self)
        menu.addAction("Открыть карточку", self.open_doc)
        for role, title in ((ROLE_SOURCE, "Открыть исходник (Word)"), (ROLE_SIGNED, "Открыть подписанный (PDF)")):
            f = d.file_of(role)
            a = menu.addAction(title, lambda f=f: open_path(self.reg.abs_path(f)))
            a.setEnabled(bool(f))
        menu.addAction("Открыть папку документа", lambda: open_path(self.reg.doc_folder(doc_id)))
        menu.addSeparator()
        menu.addAction("Удалить…", self.delete_doc)
        menu.exec(self.view.viewport().mapToGlobal(pos))

    def settings(self):
        SettingsDialog(self.reg, self).exec()
        self.rebuild_tabs()

    def remind(self, force=False):
        if not force and self.reg.setting("remind", "1") != "1":
            return
        docs = self.reg.documents()
        exp = sorted((d for d in docs if d.status == st.STATUS_EXPIRING), key=lambda d: d.days_left)
        recent = [d for d in docs if d.status == st.STATUS_EXPIRED and d.days_left >= -30]
        if not exp and not recent:
            if force:
                QMessageBox.information(self, "Сроки документов",
                                        "Нет документов, которые скоро истекают или недавно истекли.")
            return
        lines = []
        if exp:
            lines.append(f"<b>Истекают в ближайшие {self.reg.warn_days} дн.:</b>")
            lines += [f"• {d.label} — до {d.end_date:%d.%m.%Y} (осталось {d.days_left} дн.)" for d in exp]
        if recent:
            lines.append("<br><b>Истекли за последние 30 дней:</b>")
            lines += [f"• {d.label} — истёк {d.end_date:%d.%m.%Y}" for d in recent]
        QMessageBox.information(self, "Сроки документов", "<br>".join(lines))

    def startup(self):
        """Действия после открытия окна: автоматический архив и напоминание."""
        if archive.backup_due(self.reg):
            try:
                path = archive.run_backup(self.reg)
                self.statusBar().showMessage(f"Создана резервная копия: {path}", 15000)
            except Exception as e:
                QMessageBox.warning(self, "Резервная копия",
                                    f"Не удалось создать автоматическую резервную копию:\n{e}\n\n"
                                    "Проверьте папку резервных копий в настройках.")
        self.remind()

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
            QApplication.restoreOverrideCursor()
            QMessageBox.critical(self, "Архив", f"Не удалось создать архив:\n{e}")
            return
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
            QApplication.restoreOverrideCursor()
            QMessageBox.critical(self, "Архив", f"Восстановление не выполнено, данные не изменены:\n{e}")
            return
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
            "• backup — резервные копии\n\n"
            f"Папка резервных копий (архивы):\n{archive.backup_dir(self.reg)}")

    def about(self):
        QMessageBox.about(
            self, "О программе",
            f"<b>{APP_NAME}</b><br>Версия {__version__}<br><br>"
            "Учёт документов со сроком действия: статусы, файлы Word и PDF,<br>"
            "защита от изменений, история, резервные копии.")
