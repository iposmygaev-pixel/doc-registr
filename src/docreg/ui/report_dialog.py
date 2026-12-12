"""Окно «Отчёт в Excel»: какие документы включить в отчёт."""
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QGroupBox, QLabel, QRadioButton, QVBoxLayout,
)


class ReportDialog(QDialog):
    def __init__(self, n_all, n_shown, shown_scope, open_after=True, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Отчёт в Excel")
        lay = QVBoxLayout(self)

        box = QGroupBox("Какие документы включить")
        v = QVBoxLayout(box)
        self.rb_all = QRadioButton(f"Все документы реестра ({n_all})")
        self.rb_shown = QRadioButton(f"Только показанные в таблице ({n_shown}): {shown_scope}")
        v.addWidget(self.rb_all)
        v.addWidget(self.rb_shown)
        filtered = n_shown != n_all
        self.rb_shown.setChecked(filtered)
        self.rb_all.setChecked(not filtered)
        self.rb_shown.setEnabled(filtered)
        lay.addWidget(box)

        info = QLabel(
            "В файле будут листы:\n"
            "• «Реестр» — документы со всеми реквизитами и своими полями (с фильтрами по столбцам);\n"
            "• «Сводка» — число документов по видам и статусам;\n"
            "• «Сроки» — истекающие и истёкшие за последние 30 дней.\n"
            "Документы из корзины в отчёт не входят.")
        lay.addWidget(info)
        self.open_after = QCheckBox("Открыть файл после сохранения")
        self.open_after.setChecked(open_after)
        lay.addWidget(self.open_after)

        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("Сохранить…")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    @property
    def only_shown(self):
        return self.rb_shown.isChecked()
