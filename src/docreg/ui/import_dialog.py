"""Окно загрузки документов из Excel или CSV: выбор листа, сопоставление столбцов, проверка."""
import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QFormLayout, QGroupBox, QHBoxLayout,
    QHeaderView, QLabel, QMessageBox, QPlainTextEdit, QPushButton, QSpinBox, QTableWidget,
    QTableWidgetItem, QVBoxLayout,
)

from .. import archive
from .. import importer as im
from ..storage import FIELD_KINDS, RegistryError

NO_DEFAULT = None
PREVIEW_ROWS = 3


class ImportDialog(QDialog):
    def __init__(self, reg, path, default_type_id=None, parent=None):
        """path — уже выбранный файл; при ошибке чтения бросает im.ImportFileError."""
        super().__init__(parent)
        self.reg = reg
        self.path = path
        self.table = im.read_table(path)
        if not any(self.table.sheets.values()):
            raise im.ImportFileError("В файле нет данных.")
        self.fields = reg.fields(all_types=True)
        self.plan = im.Plan()
        self.imported = []
        self.safety = None
        self.setWindowTitle("Загрузка документов из Excel")
        self.resize(900, 680)
        v = QVBoxLayout(self)

        top = QFormLayout()
        top.addRow("Файл:", QLabel(os.path.basename(path)))
        self.sheet_cb = QComboBox()
        for name, rows in self.table.sheets.items():
            self.sheet_cb.addItem(f"{name} (строк: {len(rows)})" if rows else f"{name} (пустой)", name)
        first = next(i for i, rows in enumerate(self.table.sheets.values()) if rows)
        self.sheet_cb.setCurrentIndex(first)
        top.addRow("Лист:", self.sheet_cb)
        self.header_sb = QSpinBox()
        self.header_sb.setMinimum(1)
        self.header_sb.setToolTip("Номер строки, в которой записаны названия столбцов")
        top.addRow("Строка заголовков:", self.header_sb)
        v.addLayout(top)

        box = QGroupBox("Столбцы файла и поля реестра")
        bv = QVBoxLayout(box)
        bv.addWidget(QLabel("Программа сама сопоставила столбцы по названиям. Проверьте и при необходимости "
                            "выберите поле; столбцы с «не загружать» пропускаются."))
        self.map_table = QTableWidget(0, 3)
        self.map_table.setHorizontalHeaderLabels(["Столбец в файле", "Пример значений", "Поле реестра"])
        self.map_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.map_table.setSelectionMode(QAbstractItemView.NoSelection)
        self.map_table.verticalHeader().hide()
        hh = self.map_table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.Stretch)
        hh.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        bv.addWidget(self.map_table)
        v.addWidget(box, 3)

        opts = QFormLayout()
        self.type_cb = QComboBox()
        self.type_cb.addItem("— не задан —", NO_DEFAULT)
        for t in reg.types():
            self.type_cb.addItem(t["name"], t["id"])
        if default_type_id:
            self.type_cb.setCurrentIndex(max(0, self.type_cb.findData(default_type_id)))
        self.type_cb.setToolTip("Для строк, где вид не указан, или если в файле нет столбца с видом")
        opts.addRow("Вид по умолчанию:", self.type_cb)
        self.create_types = QCheckBox("Создавать виды документов, которых ещё нет в реестре")
        self.create_types.setChecked(True)
        opts.addRow(self.create_types)
        self.skip_dups = QCheckBox("Пропускать документы, номер которых уже есть в реестре")
        self.skip_dups.setChecked(True)
        opts.addRow(self.skip_dups)
        v.addLayout(opts)

        self.summary = QLabel()
        self.summary.setWordWrap(True)
        v.addWidget(self.summary)
        self.problems = QPlainTextEdit()
        self.problems.setReadOnly(True)
        v.addWidget(self.problems, 2)

        h = QHBoxLayout()
        h.addWidget(QLabel("Перед загрузкой текущая база сохраняется в папку резервных копий."))
        h.addStretch()
        self.btn_load = QPushButton("Загрузить")
        self.btn_load.setDefault(True)
        self.btn_load.clicked.connect(self.load)
        b_cancel = QPushButton("Отмена")
        b_cancel.clicked.connect(self.reject)
        h.addWidget(self.btn_load)
        h.addWidget(b_cancel)
        v.addLayout(h)

        self.sheet_cb.currentIndexChanged.connect(self._sheet_changed)
        self.header_sb.valueChanged.connect(self._header_changed)
        for w in (self.type_cb,):
            w.currentIndexChanged.connect(self.check)
        for w in (self.create_types, self.skip_dups):
            w.toggled.connect(self.check)
        self._sheet_changed()

    # ---------- лист и заголовки ----------
    @property
    def rows(self):
        return self.table.sheets[self.sheet_cb.currentData()]

    def _sheet_changed(self):
        rows = self.rows
        self.header_sb.blockSignals(True)
        self.header_sb.setMaximum(max(1, len(rows)))
        self.header_sb.setValue(im.find_header_row(rows, self.fields) + 1)
        self.header_sb.blockSignals(False)
        self._header_changed()

    def _header_changed(self):
        rows, hr = self.rows, self.header_sb.value() - 1
        headers = rows[hr] if hr < len(rows) else []
        mapping = im.guess_mapping(headers, self.fields)
        self.map_table.setRowCount(len(headers))
        self.combos = []
        for i, head in enumerate(headers):
            title = im.to_text(head) or "(без названия)"
            self.map_table.setItem(i, 0, QTableWidgetItem(f"{im.column_letter(i)}: {title}"))
            samples = [im.to_text(r[i]) for r in rows[hr + 1:] if i < len(r) and im.to_text(r[i])][:PREVIEW_ROWS]
            self.map_table.setItem(i, 1, QTableWidgetItem("; ".join(samples)))
            cb = QComboBox()
            cb.addItem("не загружать", im.SKIP)
            for key, name in im.TARGETS.items():
                cb.addItem(name, key)
            for f in self.fields:
                cb.addItem(f"{f['name']} (своё поле: {FIELD_KINDS.get(f['kind'], f['kind']).lower()})",
                           f"{im.CUSTOM_PREFIX}{f['id']}")
            cb.setCurrentIndex(max(0, cb.findData(mapping[i])))
            cb.currentIndexChanged.connect(lambda _=0, c=cb: self._mapping_changed(c))
            self.map_table.setCellWidget(i, 2, cb)
            self.combos.append(cb)
        self.check()

    def _mapping_changed(self, changed):
        """Одно поле реестра — один столбец: у другого столбца с тем же полем выбор снимается."""
        key = changed.currentData()
        if key:
            for cb in self.combos:
                if cb is not changed and cb.currentData() == key:
                    cb.blockSignals(True)
                    cb.setCurrentIndex(0)
                    cb.blockSignals(False)
        self.check()

    def mapping(self):
        return [cb.currentData() for cb in self.combos]

    def set_mapping(self, column, key):
        cb = self.combos[column]
        cb.setCurrentIndex(cb.findData(key))

    # ---------- проверка и загрузка ----------
    def check(self):
        self.plan = im.prepare(
            self.reg, self.rows, self.header_sb.value() - 1, self.mapping(),
            default_type_id=self.type_cb.currentData(), create_types=self.create_types.isChecked(),
            skip_duplicates=self.skip_dups.isChecked())
        n = len(self.plan.items)
        parts = [f"Будет загружено документов: <b>{n}</b>."]
        if self.plan.skipped:
            parts.append(f"Пропущено строк: <b>{self.plan.skipped}</b>.")
        if self.plan.warnings:
            parts.append(f"Замечаний: {len(self.plan.warnings)}.")
        if self.plan.new_types:
            parts.append("Будут созданы виды: " + ", ".join(f"«{t}»" for t in self.plan.new_types) + ".")
        self.summary.setText(" ".join(parts))
        self.problems.setPlainText("\n".join(str(p) for p in self.plan.problems)
                                   or "Замечаний нет.")
        self.btn_load.setEnabled(n > 0)

    def load(self):
        self.check()
        if not self.plan.items:
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            self.safety = archive.save_safety_copy(self.reg, archive.EXCEL_SAFETY_PREFIX)
            self.imported = self.reg.import_documents(self.plan.items, os.path.basename(self.path))
        except (RegistryError, archive.ArchiveError, OSError) as e:
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, "Загрузка", f"Документы не загружены, реестр не изменён:\n{e}")
            return
        QApplication.restoreOverrideCursor()
        self.accept()
