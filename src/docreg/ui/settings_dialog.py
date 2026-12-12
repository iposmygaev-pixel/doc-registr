"""Окно настроек: срок предупреждения, виды документов, свои поля."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QFileDialog, QFormLayout, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMessageBox, QPushButton, QSpinBox, QTableWidget,
    QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from .. import archive
from ..storage import FIELD_KINDS, RegistryError
from .common import open_path


class SettingsDialog(QDialog):
    def __init__(self, reg, parent=None):
        super().__init__(parent)
        self.reg = reg
        self.setWindowTitle("Настройки")
        self.resize(620, 460)
        lay = QVBoxLayout(self)
        tabs = QTabWidget()
        lay.addWidget(tabs)

        # общие
        w = QWidget()
        f = QFormLayout(w)
        self.warn = QSpinBox()
        self.warn.setRange(0, 365)
        self.warn.setSuffix(" кал. дн.")
        self.warn.setValue(reg.warn_days)
        f.addRow("Статус «Истекает» за:", self.warn)
        self.remind = QCheckBox("Показывать при запуске список истекающих документов")
        self.remind.setChecked(reg.setting("remind", "1") == "1")
        f.addRow(self.remind)
        self.trash_days = QSpinBox()
        self.trash_days.setRange(0, 3650)
        self.trash_days.setSuffix(" дн.")
        self.trash_days.setSpecialValueText("не удалять автоматически")
        self.trash_days.setValue(reg.trash_days)
        self.trash_days.setToolTip("Через сколько дней документ из корзины удаляется навсегда")
        f.addRow("Хранить документы в корзине:", self.trash_days)
        h = QHBoxLayout()
        path = QLineEdit(reg.data_dir)
        path.setReadOnly(True)
        b = QPushButton("Открыть")
        b.clicked.connect(lambda: open_path(reg.data_dir))
        h.addWidget(path)
        h.addWidget(b)
        f.addRow("Папка с данными:", h)
        tabs.addTab(w, "Общие")

        # типы
        w = QWidget()
        h = QHBoxLayout(w)
        self.types_list = QListWidget()
        h.addWidget(self.types_list)
        v = QVBoxLayout()
        for text, fn in (("Добавить", self.add_type), ("Переименовать", self.rename_type),
                         ("Удалить", self.del_type), ("Выше", lambda: self.move_type(-1)),
                         ("Ниже", lambda: self.move_type(1))):
            b = QPushButton(text)
            b.clicked.connect(fn)
            v.addWidget(b)
        v.addStretch()
        h.addLayout(v)
        tabs.addTab(w, "Виды документов")

        # поля
        w = QWidget()
        h = QHBoxLayout(w)
        self.fields_tbl = QTableWidget(0, 3)
        self.fields_tbl.setHorizontalHeaderLabels(["Поле", "Тип значения", "Для вида документов"])
        self.fields_tbl.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.fields_tbl.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.fields_tbl.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.fields_tbl.verticalHeader().hide()
        self.fields_tbl.doubleClicked.connect(self.edit_field)
        h.addWidget(self.fields_tbl)
        v = QVBoxLayout()
        for text, fn in (("Добавить", self.add_field), ("Изменить", self.edit_field),
                         ("Удалить", self.del_field), ("Выше", lambda: self.move_field(-1)),
                         ("Ниже", lambda: self.move_field(1))):
            b = QPushButton(text)
            b.clicked.connect(fn)
            v.addWidget(b)
        v.addStretch()
        h.addLayout(v)
        tabs.addTab(w, "Свои поля")

        # резервные копии
        w = QWidget()
        f = QFormLayout(w)
        h = QHBoxLayout()
        self.bk_dir = QLineEdit(reg.setting("backup_dir") or "")
        self.bk_dir.setPlaceholderText(f"по умолчанию: {reg.backup_dir}")
        b_pick = QPushButton("Выбрать…")
        b_pick.clicked.connect(self._pick_backup_dir)
        b_def = QPushButton("По умолчанию")
        b_def.clicked.connect(lambda: self.bk_dir.setText(""))
        h.addWidget(self.bk_dir)
        h.addWidget(b_pick)
        h.addWidget(b_def)
        f.addRow("Папка для архивов:", h)
        self.bk_every = QSpinBox()
        self.bk_every.setRange(0, 365)
        self.bk_every.setSuffix(" дн.")
        self.bk_every.setSpecialValueText("выключено")
        self.bk_every.setValue(archive.every_days(reg))
        f.addRow("Создавать архив каждые:", self.bk_every)
        self.bk_keep = QSpinBox()
        self.bk_keep.setRange(1, 999)
        self.bk_keep.setValue(archive.keep_count(reg))
        f.addRow("Хранить последних архивов:", self.bk_keep)
        last = archive.last_backup(reg)
        self.bk_last = QLabel(last.strftime("%d.%m.%Y %H:%M") if last else "ещё не создавалась")
        f.addRow("Последняя резервная копия:", self.bk_last)
        h = QHBoxLayout()
        b_now = QPushButton("Создать архив сейчас")
        b_now.clicked.connect(self._backup_now)
        b_open = QPushButton("Открыть папку архивов")
        b_open.clicked.connect(lambda: open_path(archive.backup_dir(self.reg)))
        h.addWidget(b_now)
        h.addWidget(b_open)
        h.addStretch()
        f.addRow(h)
        info = QLabel(
            "Архив — один zip-файл с базой и всеми прикреплёнными файлами.\n"
            "Архив создаётся автоматически при запуске программы, если с прошлого прошло\n"
            "указанное число дней. Лучше выбрать папку на другом диске, флешке или в облачной папке.\n\n"
            "Перенос на другой компьютер: кнопка «Экспорт базы…», затем на новом компьютере\n"
            "кнопка «Импорт базы…» (они справа на панели и в меню «Файл»).")
        info.setWordWrap(True)
        f.addRow(info)
        tabs.addTab(w, "Резервные копии")

        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept_settings)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.refresh()

    def refresh(self):
        self.types_list.clear()
        for t in self.reg.types():
            it = QListWidgetItem(f"{t['name']}   ({self.reg.type_doc_count(t['id'])} док.)")
            it.setData(Qt.UserRole, t["id"])
            it.setData(Qt.UserRole + 1, t["name"])
            self.types_list.addItem(it)
        tnames = {t["id"]: t["name"] for t in self.reg.types()}
        fields = self.reg.fields(all_types=True)
        self.fields_tbl.setRowCount(len(fields))
        for i, fl in enumerate(fields):
            vals = (fl["name"], FIELD_KINDS.get(fl["kind"], fl["kind"]),
                    tnames.get(fl["type_id"], "все виды") if fl["type_id"] else "все виды")
            for j, v in enumerate(vals):
                it = QTableWidgetItem(v)
                it.setData(Qt.UserRole, fl["id"])
                self.fields_tbl.setItem(i, j, it)

    def _sel_type(self):
        it = self.types_list.currentItem()
        return (it.data(Qt.UserRole), it.data(Qt.UserRole + 1)) if it else (None, None)

    def add_type(self):
        name, ok = QInputDialog.getText(self, "Новый вид документа", "Название:")
        if ok and name.strip():
            try:
                self.reg.add_type(name)
            except RegistryError as e:
                QMessageBox.warning(self, "Вид документа", str(e))
            self.refresh()

    def rename_type(self):
        tid, old = self._sel_type()
        if tid:
            name, ok = QInputDialog.getText(self, "Переименовать", "Название:", text=old)
            if ok and name.strip():
                try:
                    self.reg.rename_type(tid, name)
                except RegistryError as e:
                    QMessageBox.warning(self, "Вид документа", str(e))
                self.refresh()

    def del_type(self):
        tid, name = self._sel_type()
        if not tid:
            return
        n = self.reg.type_doc_count(tid)
        if n:
            QMessageBox.information(self, "Удаление", f"В виде «{name}» есть документы ({n}). "
                                    "Сначала перенесите или удалите их.")
            return
        if QMessageBox.question(self, "Удаление", f"Удалить вид «{name}»?") == QMessageBox.Yes:
            try:
                self.reg.delete_type(tid)
            except RegistryError as e:
                QMessageBox.warning(self, "Удаление", str(e))
            self.refresh()

    def move_type(self, step):
        row = self.types_list.currentRow()
        ids = [self.types_list.item(i).data(Qt.UserRole) for i in range(self.types_list.count())]
        if 0 <= row < len(ids) and 0 <= row + step < len(ids):
            ids[row], ids[row + step] = ids[row + step], ids[row]
            self.reg.reorder("doc_types", ids)
            self.refresh()
            self.types_list.setCurrentRow(row + step)

    def _field_dialog(self, fl=None):
        dlg = QDialog(self)
        dlg.setWindowTitle("Поле")
        f = QFormLayout(dlg)
        name = QLineEdit(fl["name"] if fl else "")
        kind = QComboBox()
        for k, v in FIELD_KINDS.items():
            kind.addItem(v, k)
        if fl:
            kind.setCurrentIndex(max(0, kind.findData(fl["kind"])))
        tcb = QComboBox()
        tcb.addItem("все виды", None)
        for t in self.reg.types():
            tcb.addItem(t["name"], t["id"])
        if fl and fl["type_id"]:
            tcb.setCurrentIndex(max(0, tcb.findData(fl["type_id"])))
        f.addRow("Название:", name)
        f.addRow("Тип значения:", kind)
        f.addRow("Для вида документов:", tcb)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        f.addRow(bb)
        if dlg.exec() == QDialog.Accepted and name.text().strip():
            try:
                self.reg.save_field(fl["id"] if fl else None, name.text(),
                                    kind.currentData(), tcb.currentData())
            except RegistryError as e:
                QMessageBox.warning(self, "Поле", str(e))
            self.refresh()

    def _sel_field(self):
        r = self.fields_tbl.currentRow()
        if r < 0:
            return None
        fid = self.fields_tbl.item(r, 0).data(Qt.UserRole)
        return next((f for f in self.reg.fields(all_types=True) if f["id"] == fid), None)

    def add_field(self):
        self._field_dialog()

    def edit_field(self):
        fl = self._sel_field()
        if fl:
            self._field_dialog(fl)

    def del_field(self):
        fl = self._sel_field()
        if fl and QMessageBox.question(
                self, "Удаление поля",
                f"Удалить поле «{fl['name']}»? Значения этого поля во всех документах будут удалены."
        ) == QMessageBox.Yes:
            self.reg.delete_field(fl["id"])
            self.refresh()

    def move_field(self, step):
        r = self.fields_tbl.currentRow()
        ids = [self.fields_tbl.item(i, 0).data(Qt.UserRole) for i in range(self.fields_tbl.rowCount())]
        if 0 <= r < len(ids) and 0 <= r + step < len(ids):
            ids[r], ids[r + step] = ids[r + step], ids[r]
            self.reg.reorder("fields", ids)
            self.refresh()
            self.fields_tbl.selectRow(r + step)

    def _pick_backup_dir(self):
        d = QFileDialog.getExistingDirectory(self, "Папка для архивов",
                                             self.bk_dir.text() or self.reg.backup_dir)
        if d:
            self.bk_dir.setText(d)

    def _save_backup_settings(self):
        self.reg.set_setting("backup_dir", self.bk_dir.text().strip())
        self.reg.set_setting("backup_every_days", self.bk_every.value())
        self.reg.set_setting("backup_keep", self.bk_keep.value())

    def _backup_now(self):
        self._save_backup_settings()
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            path = archive.run_backup(self.reg)
        except Exception as e:
            QMessageBox.critical(self, "Резервная копия", f"Не удалось создать архив:\n{e}")
            return
        finally:
            QApplication.restoreOverrideCursor()
        self.bk_last.setText(archive.last_backup(self.reg).strftime("%d.%m.%Y %H:%M"))
        QMessageBox.information(self, "Резервная копия", f"Архив создан:\n{path}")

    def accept_settings(self):
        self.reg.set_setting("warn_days", self.warn.value())
        self.reg.set_setting("remind", "1" if self.remind.isChecked() else "0")
        self.reg.set_setting("trash_days", self.trash_days.value())
        self._save_backup_settings()
        self.accept()
