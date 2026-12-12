"""Панель дополнительного отбора: период по дате и ответственный."""
from PySide6.QtCore import QDate, Signal
from PySide6.QtWidgets import QCheckBox, QComboBox, QHBoxLayout, QLabel, QPushButton, QWidget

from ..formats import fmt_date
from ..storage import DATE_FIELDS
from .common import make_date_edit

ANY_RESPONSIBLE = "— любой —"


class FilterBar(QWidget):
    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 4)
        h.addWidget(QLabel("Отбор по дате:"))
        self.field_cb = QComboBox()
        for key, title in DATE_FIELDS.items():
            self.field_cb.addItem(title, key)
        h.addWidget(self.field_cb)
        self.from_chk = QCheckBox("с")
        self.from_de = make_date_edit()
        self.to_chk = QCheckBox("по")
        self.to_de = make_date_edit()
        today = QDate.currentDate()
        self.from_de.setDate(QDate(today.year(), 1, 1))
        self.to_de.setDate(QDate(today.year(), 12, 31))
        for w in (self.from_chk, self.from_de, self.to_chk, self.to_de):
            h.addWidget(w)
        h.addSpacing(16)
        h.addWidget(QLabel("Ответственный:"))
        self.resp_cb = QComboBox()
        self.resp_cb.setEditable(True)
        self.resp_cb.setMinimumWidth(180)
        self.resp_cb.addItem(ANY_RESPONSIBLE)
        h.addWidget(self.resp_cb)
        self.b_reset = QPushButton("Сбросить отбор")
        self.b_reset.clicked.connect(self.reset)
        h.addWidget(self.b_reset)
        h.addStretch()

        self.field_cb.currentIndexChanged.connect(self._emit)
        for chk in (self.from_chk, self.to_chk):
            chk.toggled.connect(self._emit)
        for de in (self.from_de, self.to_de):
            de.dateChanged.connect(self._emit)
        self.resp_cb.currentTextChanged.connect(self._emit)
        self._sync_enabled()

    def _sync_enabled(self):
        self.from_de.setEnabled(self.from_chk.isChecked())
        self.to_de.setEnabled(self.to_chk.isChecked())

    def _emit(self, *_):
        self._sync_enabled()
        self.changed.emit()

    def set_responsibles(self, names):
        """Обновляет список ответственных, не сбрасывая введённое значение."""
        cur = self.resp_cb.currentText()
        self.resp_cb.blockSignals(True)
        self.resp_cb.clear()
        self.resp_cb.addItem(ANY_RESPONSIBLE)
        self.resp_cb.addItems(names)
        self.resp_cb.setEditText(cur)
        self.resp_cb.blockSignals(False)

    def responsible(self):
        text = self.resp_cb.currentText().strip()
        return "" if text == ANY_RESPONSIBLE else text

    def criteria(self):
        """Аргументы для storage.filter_documents."""
        return {
            "date_field": self.field_cb.currentData(),
            "date_from": self.from_de.date().toPython() if self.from_chk.isChecked() else None,
            "date_to": self.to_de.date().toPython() if self.to_chk.isChecked() else None,
            "responsible": self.responsible() or None,
        }

    def is_active(self):
        c = self.criteria()
        return bool(c["date_from"] or c["date_to"] or c["responsible"])

    def describe(self):
        """Отбор словами для строки состояния и отчёта."""
        c = self.criteria()
        parts = []
        if c["date_from"] or c["date_to"]:
            p = self.field_cb.currentText().lower()
            if c["date_from"]:
                p += f" с {fmt_date(c['date_from'])}"
            if c["date_to"]:
                p += f" по {fmt_date(c['date_to'])}"
            parts.append(p)
        if c["responsible"]:
            parts.append(f"ответственный «{c['responsible']}»")
        return ", ".join(parts)

    def reset(self):
        for w in (self.from_chk, self.to_chk, self.resp_cb):
            w.blockSignals(True)
        self.from_chk.setChecked(False)
        self.to_chk.setChecked(False)
        self.resp_cb.setEditText(ANY_RESPONSIBLE)
        for w in (self.from_chk, self.to_chk, self.resp_cb):
            w.blockSignals(False)
        self._emit()
