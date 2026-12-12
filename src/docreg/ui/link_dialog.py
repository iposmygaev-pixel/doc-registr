"""Окно связи: этот документ продлевает срок другого или вносит в него изменения."""
from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QCompleter, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel,
    QMessageBox, QWidget,
)

from ..storage import LINK_EXTEND, LINK_KINDS
from .common import iso, make_date_edit, qdate


class LinkDialog(QDialog):
    def __init__(self, reg, doc_id=None, link=None, parent=None):
        """doc_id — документ, в карточке которого задаётся связь (его нет в списке);
        link — изменяемая связь {target_id, kind, new_end, permanent} или None."""
        super().__init__(parent)
        self.setWindowTitle("Связь с документом")
        self.resize(560, 0)
        f = QFormLayout(self)

        self.kind_cb = QComboBox()
        for k, title in LINK_KINDS.items():
            self.kind_cb.addItem(title, k)
        f.addRow("Этот документ:", self.kind_cb)

        self.doc_cb = QComboBox()
        self.doc_cb.setEditable(True)
        self.doc_cb.setInsertPolicy(QComboBox.NoInsert)
        for d in sorted(reg.documents(), key=lambda x: x.label.casefold()):
            if d.id != doc_id:
                self.doc_cb.addItem(d.label, d.id)
        comp = self.doc_cb.completer()
        comp.setFilterMode(Qt.MatchContains)
        comp.setCompletionMode(QCompleter.PopupCompletion)
        comp.setCaseSensitivity(Qt.CaseInsensitive)
        f.addRow("Документ:", self.doc_cb)

        self.end_row = QWidget()
        h = QHBoxLayout(self.end_row)
        h.setContentsMargins(0, 0, 0, 0)
        self.new_end = make_date_edit()
        self.permanent = QCheckBox("бессрочно")
        h.addWidget(self.new_end)
        h.addWidget(self.permanent)
        h.addStretch()
        self.end_label = QLabel("Новая дата окончания:")
        f.addRow(self.end_label, self.end_row)
        self.hint = QLabel()
        self.hint.setWordWrap(True)
        f.addRow(self.hint)

        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self._accept)
        bb.rejected.connect(self.reject)
        f.addRow(bb)

        if link:
            self.kind_cb.setCurrentIndex(max(0, self.kind_cb.findData(link["kind"])))
            i = self.doc_cb.findData(link["target_id"])
            if i < 0:            # связанный документ в корзине — оставить его в списке
                self.doc_cb.addItem(f"документ #{link['target_id']} (в корзине)", link["target_id"])
                i = self.doc_cb.count() - 1
            self.doc_cb.setCurrentIndex(i)
            self.permanent.setChecked(bool(link.get("permanent")))
            if link.get("new_end"):
                self.new_end.setDate(qdate(link["new_end"]))
        else:
            self.doc_cb.setCurrentIndex(-1)
            today = QDate.currentDate()
            self.new_end.setDate(QDate(today.year(), 12, 31))
        self.kind_cb.currentIndexChanged.connect(self._sync)
        self.permanent.toggled.connect(self._sync)
        self._sync()

    def _sync(self):
        extend = self.kind_cb.currentData() == LINK_EXTEND
        self.end_label.setVisible(extend)
        self.end_row.setVisible(extend)
        self.new_end.setEnabled(not self.permanent.isChecked())
        self.hint.setText(
            "Продление действует с даты подписания этого документа: с неё у продлеваемого документа "
            "меняются дата окончания и статус." if extend else
            "Связь показывается в карточках обоих документов и в таблице, на статус не влияет.")

    def _selected_id(self):
        i = self.doc_cb.currentIndex()
        if i < 0 or self.doc_cb.currentText() != self.doc_cb.itemText(i):
            i = self.doc_cb.findText(self.doc_cb.currentText())
        return self.doc_cb.itemData(i) if i >= 0 else None

    def _accept(self):
        if self._selected_id() is None:
            QMessageBox.warning(self, "Связь", "Выберите документ из списка.")
            return
        self.accept()

    def link(self):
        extend = self.kind_cb.currentData() == LINK_EXTEND
        return {
            "kind": self.kind_cb.currentData(),
            "target_id": self._selected_id(),
            "new_end": iso(self.new_end.date()) if extend and not self.permanent.isChecked() else None,
            "permanent": extend and self.permanent.isChecked(),
        }
