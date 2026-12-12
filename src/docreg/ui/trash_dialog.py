"""Окно «Корзина»: восстановление и окончательное удаление документов, журнал удалений."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QHBoxLayout, QHeaderView, QLabel, QMessageBox, QPushButton,
    QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from ..formats import fmt_date, fmt_timestamp
from ..storage import RegistryError


def _table(headers):
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.verticalHeader().hide()
    t.setWordWrap(False)
    return t


class TrashDialog(QDialog):
    COLS = ["Документ", "Краткое содержание", "Удалён в корзину", "Кто удалил", "Удалится навсегда"]

    def __init__(self, reg, parent=None):
        super().__init__(parent)
        self.reg = reg
        self.changed = False           # главному окну нужно обновить таблицу
        self.setWindowTitle("Корзина")
        self.resize(900, 480)
        lay = QVBoxLayout(self)
        self.tabs = QTabWidget()
        lay.addWidget(self.tabs)

        # --- документы в корзине
        w = QWidget()
        v = QVBoxLayout(w)
        self.info = QLabel()
        self.info.setWordWrap(True)
        v.addWidget(self.info)
        self.table = _table(self.COLS)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.doubleClicked.connect(self.open_doc)
        self.table.itemSelectionChanged.connect(self._update_buttons)
        v.addWidget(self.table)
        h = QHBoxLayout()
        self.b_open = QPushButton("Открыть")
        self.b_restore = QPushButton("Восстановить")
        self.b_purge = QPushButton("Удалить навсегда…")
        self.b_empty = QPushButton("Очистить корзину…")
        self.b_open.clicked.connect(self.open_doc)
        self.b_restore.clicked.connect(self.restore)
        self.b_purge.clicked.connect(self.purge)
        self.b_empty.clicked.connect(self.empty)
        for b in (self.b_open, self.b_restore, self.b_purge):
            h.addWidget(b)
        h.addStretch()
        h.addWidget(self.b_empty)
        v.addLayout(h)
        self.tabs.addTab(w, "Документы в корзине")

        # --- журнал окончательных удалений
        self.log_table = _table(["Когда", "Кто", "Документ", "Подробности"])
        self.log_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self.tabs.addTab(self.log_table, "Журнал удалений")

        bottom = QHBoxLayout()
        bottom.addStretch()
        b_close = QPushButton("Закрыть")
        b_close.clicked.connect(self.accept)
        bottom.addWidget(b_close)
        lay.addLayout(bottom)
        self.refresh()

    # ---------- данные ----------
    def refresh(self):
        docs = self.reg.trash()
        days = self.reg.trash_days
        auto = (f"Документы удаляются навсегда автоматически через {days} дн. после переноса в корзину."
                if days else "Автоматическое удаление из корзины выключено (Сервис → Настройки).")
        self.info.setText(f"В корзине документов: {len(docs)}. {auto} "
                          "Восстановленный документ возвращается в реестр вместе с файлами и историей.")
        self.table.setRowCount(len(docs))
        for i, d in enumerate(docs):
            expires = self.reg.trash_expires(d)
            vals = (d.label, d.subject.replace("\n", " "), fmt_timestamp(d.deleted_at),
                    d.deleted_by or "", fmt_date(expires) if expires else "не удаляется")
            for j, v in enumerate(vals):
                it = QTableWidgetItem(v)
                it.setData(Qt.UserRole, d.id)
                self.table.setItem(i, j, it)
        self.table.resizeColumnsToContents()
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)

        rows = self.reg.deletion_log()
        self.log_table.setRowCount(len(rows))
        for i, r in enumerate(rows):
            for j, v in enumerate((fmt_timestamp(r["ts"]), r["user"], r["doc_label"], r["details"])):
                self.log_table.setItem(i, j, QTableWidgetItem(v or ""))
        self.log_table.resizeColumnsToContents()
        self.log_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self.tabs.setTabText(0, f"Документы в корзине ({len(docs)})")
        self._update_buttons()

    def selected_ids(self):
        rows = sorted({i.row() for i in self.table.selectedIndexes()})
        return [self.table.item(r, 0).data(Qt.UserRole) for r in rows]

    def _update_buttons(self):
        n = len(self.selected_ids())
        self.b_open.setEnabled(n == 1)
        self.b_restore.setEnabled(n > 0)
        self.b_purge.setEnabled(n > 0)
        self.b_empty.setEnabled(self.table.rowCount() > 0)

    # ---------- действия ----------
    def open_doc(self, *_):
        ids = self.selected_ids()
        if len(ids) == 1:
            from .doc_dialog import DocDialog
            DocDialog(self.reg, doc_id=ids[0], parent=self).exec()

    def restore(self):
        ids = self.selected_ids()
        if not ids:
            return
        dups = []
        for doc_id in ids:
            try:
                self.reg.restore_document(doc_id)
            except RegistryError:
                continue
            d = self.reg.document(doc_id)
            other = self.reg.find_number(d.type_id, d.number, exclude_id=doc_id)
            if other:
                dups.append(f"{d.label} — такой номер уже есть: {other.label}")
        self.changed = True
        self.refresh()
        if dups:
            QMessageBox.information(self, "Восстановление",
                                    "Документы восстановлены, но номера совпадают:\n" + "\n".join(dups))

    def purge(self):
        ids = self.selected_ids()
        if not ids:
            return
        if QMessageBox.question(
                self, "Удалить навсегда",
                f"Удалить навсегда выбранные документы ({len(ids)}) вместе с файлами и историей?\n"
                "Это нельзя отменить. В журнале удалений останется только запись о том, что документ был."
        ) != QMessageBox.Yes:
            return
        for doc_id in ids:
            self.reg.purge_document(doc_id)
        self.changed = True
        self.refresh()

    def empty(self):
        n = self.reg.trash_count()
        if not n:
            return
        if QMessageBox.question(
                self, "Очистить корзину",
                f"Удалить навсегда все документы из корзины ({n}) вместе с файлами и историей?\n"
                "Это нельзя отменить.") != QMessageBox.Yes:
            return
        self.reg.empty_trash()
        self.changed = True
        self.refresh()
