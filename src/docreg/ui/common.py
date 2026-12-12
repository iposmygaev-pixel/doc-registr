"""Общие элементы интерфейса: цвета статусов, работа с датами и файлами."""
import os

from PySide6.QtCore import QDate, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QStandardItem
from PySide6.QtWidgets import QAbstractItemView, QDateEdit, QHeaderView, QMessageBox, QTableWidget

from .. import status as st
from ..formats import parse_date

STATUS_COLORS = {
    st.STATUS_ACTIVE: ("#dff3e4", "#1e6b34"),
    st.STATUS_EXPIRING: ("#ffe9cc", "#8a4b00"),
    st.STATUS_EXPIRED: ("#fbdada", "#9b1c1c"),
    st.STATUS_PERMANENT: ("#dbe8fb", "#1d4c8f"),
    st.STATUS_CANCELLED: ("#e6e6e6", "#555555"),
    st.STATUS_DRAFT: ("#f3f0d6", "#6b5d00"),
}
WORD_EXTS = (".doc", ".docx", ".rtf", ".odt")
WORD_FILTER = "Документы Word (*.doc *.docx *.rtf *.odt);;Все файлы (*.*)"
PDF_FILTER = "PDF (*.pdf);;Все файлы (*.*)"
DATE_FMT = "dd.MM.yyyy"


def open_path(path):
    if os.path.exists(path):
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))
    else:
        QMessageBox.warning(None, "Файл не найден", f"Файл отсутствует:\n{path}")


def qdate(s):
    d = parse_date(s)
    return QDate(d.year, d.month, d.day) if d else QDate.currentDate()


def iso(qd):
    return qd.toString("yyyy-MM-dd")


def make_date_edit():
    w = QDateEdit()
    w.setCalendarPopup(True)
    w.setDisplayFormat(DATE_FMT)
    w.setDate(QDate.currentDate())
    return w


def make_table(headers, stretch_col, multi_select=False):
    """Таблица только для чтения: выделение строками, столбец stretch_col занимает остаток ширины."""
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    if multi_select:
        t.setSelectionMode(QAbstractItemView.ExtendedSelection)
    t.verticalHeader().hide()
    t.setWordWrap(False)
    t.horizontalHeader().setSectionResizeMode(stretch_col, QHeaderView.Stretch)
    return t


class SortItem(QStandardItem):
    """Ячейка, сортируемая по скрытому ключу (даты, числа)."""

    def __init__(self, text, key=None):
        super().__init__(text)
        self.setData(key if key is not None else text, Qt.UserRole + 1)
        self.setEditable(False)


