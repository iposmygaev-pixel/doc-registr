"""Главное окно: вкладки по видам документов, таблица, поиск, напоминание."""
import json

from PySide6.QtCore import QSortFilterProxyModel, Qt, QTimer
from PySide6.QtGui import QAction, QBrush, QColor, QStandardItemModel
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QInputDialog, QLineEdit, QMainWindow, QMenu, QMessageBox,
    QTabBar, QTableView, QToolBar, QVBoxLayout, QWidget,
)

from .. import APP_NAME, __version__
from .. import status as st
from ..storage import ROLE_ATTACH, ROLE_SIGNED, ROLE_SOURCE, fmt_date
from .common import STATUS_COLORS, SortItem, open_path
from .doc_dialog import DocDialog
from .settings_dialog import SettingsDialog


class MainWindow(QMainWindow):
    BASE_COLS = ["Вид", "Номер", "Статус", "Дата подписания", "Срок, дн.", "Действует до",
                 "Осталось дн.", "Краткое содержание", "Ответственный", "Word", "PDF",
                 "Прил.", "Отменён документом"]

    def __init__(self, reg):
        super().__init__()
        self.reg = reg
        self.setWindowTitle(f"{APP_NAME} {__version__}")
        self.resize(1280, 720)

        tb = QToolBar()
        tb.setMovable(False)
        tb.setToolButtonStyle(Qt.ToolButtonTextOnly)
        self.addToolBar(tb)
        for text, fn in (("➕ Новый документ", self.new_doc), ("Открыть", self.open_doc),
                         ("Удалить", self.delete_doc)):
            a = QAction(text, self)
            a.triggered.connect(fn)
            tb.addAction(a)
        tb.addSeparator()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Поиск: номер, содержание, ответственный…")
        self.search.setClearButtonEnabled(True)
        self.search.setMaximumWidth(320)
        self.search.textChanged.connect(self.refresh)
        tb.addWidget(self.search)
        self.status_cb = QComboBox()
        self.status_cb.addItem("Все статусы", None)
        for s in st.ALL_STATUSES:
            self.status_cb.addItem(s, s)
        self.status_cb.addItem("Действующие (все)", "__valid__")
        self.status_cb.currentIndexChanged.connect(self.refresh)
        tb.addWidget(self.status_cb)
        tb.addSeparator()
        a = QAction("⚙ Настройки", self)
        a.triggered.connect(self.settings)
        tb.addAction(a)

        central = QWidget()
        v = QVBoxLayout(central)
        v.setContentsMargins(6, 4, 6, 4)
        self.tabbar = QTabBar()
        self.tabbar.setExpanding(False)
        self.tabbar.currentChanged.connect(self._tab_changed)
        v.addWidget(self.tabbar)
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
        self.setCentralWidget(central)
        self._width_timer = QTimer(self, singleShot=True, interval=600, timeout=self._save_widths)
        self._loading = False
        self.rebuild_tabs()

    # ---------- вкладки ----------
    def rebuild_tabs(self):
        cur = self.tabbar.tabData(self.tabbar.currentIndex()) if self.tabbar.count() else None
        self.tabbar.blockSignals(True)
        while self.tabbar.count():
            self.tabbar.removeTab(0)
        self.tabbar.addTab("Все")
        self.tabbar.setTabData(0, None)
        for t in self.reg.types():
            i = self.tabbar.addTab(t["name"])
            self.tabbar.setTabData(i, t["id"])
        idx = next((i for i in range(self.tabbar.count()) if self.tabbar.tabData(i) == cur), 0)
        self.tabbar.setCurrentIndex(idx)
        self.tabbar.blockSignals(False)
        self.refresh()

    def _tab_changed(self, _):
        self.refresh()

    def current_type(self):
        return self.tabbar.tabData(self.tabbar.currentIndex())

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
                SortItem("📄" if src else "", 1 if src else 0),
                SortItem("📕" if sig else "", 1 if sig else 0),
                SortItem(str(n_att) if n_att else "", n_att),
                SortItem(d.cancelled_by_label),
            ]
            for f in fields:
                val = d.custom.get(f["id"], "") or ""
                if f["kind"] == "date":
                    row.append(SortItem(fmt_date(val), val))
                elif f["kind"] == "check":
                    row.append(SortItem("✓" if val else "", 1 if val else 0))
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
                    "Ответственный": 140, "Word": 50, "PDF": 50, "Прил.": 50,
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

    def remind(self):
        if self.reg.setting("remind", "1") != "1":
            return
        docs = self.reg.documents()
        exp = sorted((d for d in docs if d.status == st.STATUS_EXPIRING), key=lambda d: d.days_left)
        recent = [d for d in docs if d.status == st.STATUS_EXPIRED and d.days_left >= -30]
        if not exp and not recent:
            return
        lines = []
        if exp:
            lines.append(f"<b>Истекают в ближайшие {self.reg.warn_days} дн.:</b>")
            lines += [f"• {d.label} — до {d.end_date:%d.%m.%Y} (осталось {d.days_left} дн.)" for d in exp]
        if recent:
            lines.append("<br><b>Истекли за последние 30 дней:</b>")
            lines += [f"• {d.label} — истёк {d.end_date:%d.%m.%Y}" for d in recent]
        QMessageBox.information(self, "Сроки документов", "<br>".join(lines))
