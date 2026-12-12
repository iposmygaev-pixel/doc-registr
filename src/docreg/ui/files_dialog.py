"""Окно «Проверка файлов»: отсутствующие файлы и лишние файлы в папке данных."""
import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QDialog, QGroupBox, QHBoxLayout, QHeaderView, QLabel,
    QMessageBox, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from ..storage import ROLE_SIGNED, ROLE_SOURCE
from .common import open_path

ROLE_TITLES = {ROLE_SOURCE: "исходник", ROLE_SIGNED: "подписанный PDF"}


def _table(headers):
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.setSelectionMode(QAbstractItemView.ExtendedSelection)
    t.verticalHeader().hide()
    t.setWordWrap(False)
    t.horizontalHeader().setSectionResizeMode(len(headers) - 1, QHeaderView.Stretch)
    return t


class FilesCheckDialog(QDialog):
    def __init__(self, reg, parent=None):
        super().__init__(parent)
        self.reg = reg
        self.changed = False
        self.result_check = None
        self.setWindowTitle("Проверка файлов")
        self.resize(900, 560)
        lay = QVBoxLayout(self)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        lay.addWidget(self.summary)

        box = QGroupBox()
        self.missing_box = box
        v = QVBoxLayout(box)
        v.addWidget(QLabel("Файл записан в карточке документа, но его нет в папке данных. "
                           "Прикрепите файл заново в карточке или уберите запись."))
        self.missing = _table(["Документ", "Файл", "Где должен быть"])
        self.missing.doubleClicked.connect(self.open_doc)
        v.addWidget(self.missing)
        h = QHBoxLayout()
        b_doc = QPushButton("Открыть карточку")
        b_doc.clicked.connect(self.open_doc)
        b_forget = QPushButton("Убрать выбранные записи…")
        b_forget.clicked.connect(self.forget_missing)
        h.addWidget(b_doc)
        h.addWidget(b_forget)
        h.addStretch()
        v.addLayout(h)
        lay.addWidget(box)

        box = QGroupBox()
        self.orphans_box = box
        v = QVBoxLayout(box)
        v.addWidget(QLabel("Файлы лежат в папке данных, но не относятся ни к одному документу "
                           "(например, скопированы туда вручную)."))
        self.orphans = _table(["Файл", "Папка"])
        self.orphans.doubleClicked.connect(self.open_orphan_folder)
        v.addWidget(self.orphans)
        h = QHBoxLayout()
        b_folder = QPushButton("Открыть папку")
        b_folder.clicked.connect(self.open_orphan_folder)
        b_move = QPushButton("Перенести в «lost_files»…")
        b_move.setToolTip("Файлы переносятся в отдельную папку внутри папки данных, ничего не удаляется")
        b_move.clicked.connect(self.move_orphans)
        h.addWidget(b_folder)
        h.addWidget(b_move)
        h.addStretch()
        v.addLayout(h)
        lay.addWidget(box)

        bottom = QHBoxLayout()
        b_again = QPushButton("Проверить снова")
        b_again.clicked.connect(self.refresh)
        bottom.addWidget(b_again)
        bottom.addStretch()
        b_close = QPushButton("Закрыть")
        b_close.clicked.connect(self.accept)
        bottom.addWidget(b_close)
        lay.addLayout(bottom)
        self.refresh()

    def refresh(self):
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            chk = self.reg.check_files()
        finally:
            QApplication.restoreOverrideCursor()
        self.result_check = chk
        if chk.ok:
            self.summary.setText("Все файлы на месте: каждому прикреплённому файлу соответствует файл "
                                 "в папке данных, лишних файлов нет.")
        else:
            self.summary.setText(f"Нет на диске: {len(chk.missing)}.   Лишних файлов: {len(chk.orphans)}.")

        self.missing_box.setTitle(f"Нет на диске ({len(chk.missing)})")
        self.missing.setRowCount(len(chk.missing))
        for i, m in enumerate(chk.missing):
            doc = m["doc_label"] + ("  (в корзине)" if m["in_trash"] else "")
            name = m["orig_name"]
            if m["role"] in ROLE_TITLES:
                name += f"  ({ROLE_TITLES[m['role']]})"
            for j, v in enumerate((doc, name, m["path"])):
                it = QTableWidgetItem(v)
                it.setData(Qt.UserRole, i)
                self.missing.setItem(i, j, it)
        self.missing.resizeColumnsToContents()
        self.missing.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.missing_box.setVisible(bool(chk.missing))

        self.orphans_box.setTitle(f"Лишние файлы ({len(chk.orphans)})")
        self.orphans.setRowCount(len(chk.orphans))
        for i, p in enumerate(chk.orphans):
            rel = os.path.relpath(os.path.dirname(p), self.reg.data_dir)
            for j, v in enumerate((os.path.basename(p), rel)):
                it = QTableWidgetItem(v)
                it.setData(Qt.UserRole, i)
                it.setToolTip(p)
                self.orphans.setItem(i, j, it)
        self.orphans.resizeColumnsToContents()
        self.orphans.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.orphans_box.setVisible(bool(chk.orphans))

    @staticmethod
    def _selected(table):
        return sorted({i.row() for i in table.selectedIndexes()})

    def open_doc(self, *_):
        rows = self._selected(self.missing)
        if rows:
            from .doc_dialog import DocDialog
            doc_id = self.result_check.missing[rows[0]]["doc_id"]
            DocDialog(self.reg, doc_id=doc_id, parent=self).exec()
            self.changed = True
            self.refresh()

    def forget_missing(self):
        rows = self._selected(self.missing)
        if not rows:
            QMessageBox.information(self, "Проверка файлов", "Выберите строки в списке «Нет на диске».")
            return
        if QMessageBox.question(
                self, "Убрать записи",
                f"Убрать из карточек записи об отсутствующих файлах ({len(rows)})?\n"
                "В истории документов останется отметка об этом.") != QMessageBox.Yes:
            return
        for r in rows:
            self.reg.forget_missing_file(self.result_check.missing[r]["file_id"])
        self.changed = True
        self.refresh()

    def open_orphan_folder(self, *_):
        rows = self._selected(self.orphans)
        if rows:
            open_path(os.path.dirname(self.result_check.orphans[rows[0]]))

    def move_orphans(self):
        rows = self._selected(self.orphans) or list(range(len(self.result_check.orphans)))
        if not rows:
            return
        if QMessageBox.question(
                self, "Перенести лишние файлы",
                f"Перенести файлы ({len(rows)}) в папку «{self.reg.lost_files_dir}»?\n"
                "Файлы не удаляются, их можно посмотреть и при необходимости прикрепить к документу."
        ) != QMessageBox.Yes:
            return
        target, moved = self.reg.move_orphans([self.result_check.orphans[r] for r in rows])
        self.refresh()
        if target:
            QMessageBox.information(self, "Лишние файлы", f"Перенесено файлов: {moved}\nв папку:\n{target}")
