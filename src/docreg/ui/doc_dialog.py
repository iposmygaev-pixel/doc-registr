"""Карточка документа: реквизиты, файлы, история, блокировка."""
import os
import sqlite3

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QCompleter, QDialog, QDoubleSpinBox, QFileDialog,
    QFormLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton, QSizePolicy, QSpinBox,
    QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from .. import status as st
from ..formats import fmt_date, fmt_timestamp, format_number, parse_number
from ..storage import ROLE_ATTACH, ROLE_SIGNED, ROLE_SOURCE, Doc, RegistryError
from .common import PDF_FILTER, STATUS_COLORS, WORD_FILTER, iso, make_date_edit, open_path, qdate


class DocDialog(QDialog):
    def __init__(self, reg, doc_id=None, type_id=None, parent=None):
        super().__init__(parent)
        self.reg = reg
        self.doc = reg.document(doc_id) if doc_id else None
        self.pending_add = []      # [(role, path)] — для нового документа и до сохранения
        self.pending_remove = []   # [file_id]
        self.setWindowTitle(self.doc.label if self.doc else "Новый документ")
        self.resize(760, 680)
        self.custom_widgets = {}
        self._custom_initial = {}  # {field_id: (значение в базе, значение виджета при открытии)}

        lay = QVBoxLayout(self)
        self.lock_banner = QLabel(
            "Документ защищён от изменений (только просмотр). "
            "Чтобы изменить его, отметьте внизу «Разрешить изменение».")
        self.lock_banner.setWordWrap(True)
        self.lock_banner.setStyleSheet(
            "QLabel { background: #fff4d6; color: #5c4400; border: 1px solid #e6c766; padding: 6px; }")
        lay.addWidget(self.lock_banner)
        self.tabs = QTabWidget()
        lay.addWidget(self.tabs)
        self._build_main(type_id)
        self._build_files()
        self._build_history()

        bottom = QHBoxLayout()
        self.unlock = QCheckBox("Разрешить изменение")
        self.unlock.toggled.connect(self._apply_lock)
        bottom.addWidget(self.unlock)
        bottom.addStretch()
        self.btn_save = QPushButton("Сохранить")
        self.btn_save.setDefault(True)
        self.btn_save.clicked.connect(self.save)
        btn_close = QPushButton("Закрыть")
        btn_close.clicked.connect(self.reject)
        bottom.addWidget(self.btn_save)
        bottom.addWidget(btn_close)
        lay.addLayout(bottom)

        self.in_trash = bool(self.doc and self.doc.in_trash)
        self.locked = bool(self.doc and (self.doc.locked or self.in_trash))
        self.unlock.setVisible(self.locked and not self.in_trash)
        if self.in_trash:
            self.lock_banner.setText("Документ в корзине (только просмотр). Чтобы изменить его, "
                                     "восстановите документ: «Документ → Корзина», кнопка «Восстановить».")
        self._apply_lock()
        self._recalc()

    # ---------- вкладка «Документ» ----------
    def _build_main(self, type_id):
        w = QWidget()
        form = QFormLayout(w)
        d = self.doc

        self.type_cb = QComboBox()
        for t in self.reg.types():
            self.type_cb.addItem(t["name"], t["id"])
        sel = d.type_id if d else type_id
        if sel:
            self.type_cb.setCurrentIndex(max(0, self.type_cb.findData(sel)))
        self.type_cb.currentIndexChanged.connect(self._rebuild_custom)
        form.addRow("Вид документа:", self.type_cb)

        self.number = QLineEdit(d.number if d else "")
        form.addRow("Номер:", self.number)

        row = QHBoxLayout()
        self.signed = QCheckBox("Подписан")
        self.sign_date = make_date_edit()
        self.signed.setChecked(bool(d and d.sign_date) or not d)
        if d and d.sign_date:
            self.sign_date.setDate(qdate(d.sign_date))
        row.addWidget(self.signed)
        row.addWidget(self.sign_date)
        row.addStretch()
        form.addRow("Дата подписания:", row)

        row = QHBoxLayout()
        self.permanent = QCheckBox("Бессрочный")
        self.term = QSpinBox()
        self.term.setRange(1, 36500)
        self.term.setSuffix(" кал. дн.")
        self.term.setValue(d.term_days if d and d.term_days else 30)
        self.permanent.setChecked(bool(d and not d.term_days))
        row.addWidget(self.term)
        row.addWidget(self.permanent)
        row.addStretch()
        form.addRow("Срок действия:", row)

        self.calc_label = QLabel()
        self.calc_label.setTextFormat(Qt.RichText)
        self.calc_label.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        form.addRow("", self.calc_label)

        self.subject = QPlainTextEdit(d.subject if d else "")
        self.subject.setFixedHeight(64)
        form.addRow("Краткое содержание:", self.subject)

        self.responsible = QLineEdit(d.responsible if d else "")
        completer = QCompleter(self.reg.responsibles(), self.responsible)
        completer.setCaseSensitivity(Qt.CaseInsensitive)
        self.responsible.setCompleter(completer)
        form.addRow("Ответственный:", self.responsible)

        self.note = QPlainTextEdit(d.note if d else "")
        self.note.setFixedHeight(48)
        form.addRow("Примечание:", self.note)

        # отмена
        box = QGroupBox("Отмена документа")
        bf = QFormLayout(box)
        self.cancel_cb = QComboBox()
        self.cancel_cb.addItem("— не отменён —", None)
        for x in sorted(self.reg.documents(), key=lambda x: x.label):
            if not d or x.id != d.id:
                self.cancel_cb.addItem(x.label, x.id)
        if d and d.cancelled_by:
            if self.cancel_cb.findData(d.cancelled_by) < 0:
                # отменяющий документ в корзине: ссылка сохраняется, пока её не сменят
                self.cancel_cb.addItem(d.cancelled_by_label or f"документ #{d.cancelled_by}", d.cancelled_by)
            self.cancel_cb.setCurrentIndex(self.cancel_cb.findData(d.cancelled_by))
        self.cancel_cb.currentIndexChanged.connect(self._cancel_doc_changed)
        bf.addRow("Отменён документом из реестра:", self.cancel_cb)
        self.cancel_other = QLineEdit(d.cancel_other if d else "")
        self.cancel_other.setPlaceholderText("если отменяющего документа нет в реестре")
        bf.addRow("или другим документом:", self.cancel_other)
        row = QHBoxLayout()
        self.has_cancel_date = QCheckBox("указать")
        self.cancel_date = make_date_edit()
        self.has_cancel_date.setChecked(bool(d and d.cancel_date))
        if d and d.cancel_date:
            self.cancel_date.setDate(qdate(d.cancel_date))
        row.addWidget(self.has_cancel_date)
        row.addWidget(self.cancel_date)
        row.addStretch()
        bf.addRow("Дата отмены:", row)
        if d:
            cancels = self.reg.cancels_of(d.id)
            if cancels:
                bf.addRow("Этот документ отменяет:", QLabel("\n".join(x.label for x in cancels)))
        form.addRow(box)

        self.custom_box = QGroupBox("Дополнительные поля")
        self.custom_form = QFormLayout(self.custom_box)
        form.addRow(self.custom_box)
        self._rebuild_custom()

        for sig in (self.signed.toggled, self.permanent.toggled, self.has_cancel_date.toggled):
            sig.connect(self._recalc)
        self.sign_date.dateChanged.connect(self._recalc)
        self.term.valueChanged.connect(self._recalc)
        self.cancel_other.textChanged.connect(self._recalc)
        self.cancel_date.dateChanged.connect(self._recalc)
        self.tabs.addTab(w, "Документ")

    def _rebuild_custom(self):
        old = self._custom_values()
        while self.custom_form.rowCount():
            self.custom_form.removeRow(0)
        self.custom_widgets = {}
        self._custom_initial = {}
        fields = self.reg.fields(self.type_cb.currentData())
        for f in fields:
            val = old.get(f["id"], self.doc.custom.get(f["id"]) if self.doc else None)
            kind = f["kind"]
            if kind == "number":
                wdg = QDoubleSpinBox()
                wdg.setRange(-1e12, 1e12)
                wdg.setDecimals(2)
                wdg.setSpecialValueText(" ")    # минимум диапазона = «пусто»
                num = parse_number(val)
                wdg.setValue(num if num is not None else wdg.minimum())
            elif kind == "date":
                wdg = QWidget()
                h = QHBoxLayout(wdg)
                h.setContentsMargins(0, 0, 0, 0)
                chk = QCheckBox("указать")
                de = make_date_edit()
                chk.setChecked(bool(val))
                if val:
                    de.setDate(qdate(val))
                h.addWidget(chk)
                h.addWidget(de)
                h.addStretch()
                wdg.chk, wdg.de = chk, de
            elif kind == "check":
                wdg = QCheckBox()
                wdg.setChecked(val in ("1", "True", True))
            else:
                wdg = QLineEdit(val or "")
            wdg.kind = kind
            self.custom_widgets[f["id"]] = wdg
            self._custom_initial[f["id"]] = (val, self._custom_value(f["id"]))
            self.custom_form.addRow(f["name"] + ":", wdg)
        self.custom_box.setVisible(bool(fields))
        if hasattr(self, "unlock"):
            self._apply_lock()

    def _custom_values(self):
        """Значения своих полей для сохранения.

        Если виджет не трогали, остаётся значение из базы. Так не теряются значения,
        которые виджет не может показать (например, текст в поле, ставшем числовым).
        """
        out = {}
        for fid in self.custom_widgets:
            cur = self._custom_value(fid)
            stored, initial = self._custom_initial.get(fid, (None, None))
            out[fid] = stored if cur == initial and stored not in (None, "") else cur
        return out

    def _custom_value(self, fid):
        w = self.custom_widgets[fid]
        if w.kind == "number":
            return "" if w.value() == w.minimum() else format_number(w.value(), w.decimals())
        if w.kind == "date":
            return iso(w.de.date()) if w.chk.isChecked() else ""
        if w.kind == "check":
            return "1" if w.isChecked() else ""
        return w.text().strip()

    def _cancel_doc_changed(self):
        cid = self.cancel_cb.currentData()
        if cid:
            other = self.reg.document(cid)
            if other and other.sign_date and not self.has_cancel_date.isChecked():
                self.has_cancel_date.setChecked(True)
                self.cancel_date.setDate(qdate(other.sign_date))
        self._recalc()

    def _values(self):
        return {
            "type_id": self.type_cb.currentData(),
            "number": self.number.text().strip(),
            "sign_date": iso(self.sign_date.date()) if self.signed.isChecked() else None,
            "term_days": None if self.permanent.isChecked() else self.term.value(),
            "subject": self.subject.toPlainText().strip(),
            "responsible": self.responsible.text().strip(),
            "note": self.note.toPlainText().strip(),
            "cancelled_by": self.cancel_cb.currentData(),
            "cancel_other": self.cancel_other.text().strip(),
            "cancel_date": iso(self.cancel_date.date()) if self.has_cancel_date.isChecked() else None,
        }

    def _recalc(self):
        self.sign_date.setEnabled(self.signed.isChecked() and self._editable())
        self.term.setEnabled(not self.permanent.isChecked() and self._editable())
        self.cancel_date.setEnabled(self.has_cancel_date.isChecked() and self._editable())
        tmp = Doc({**self._values(), "id": 0, "locked": 0, "created_at": "", "updated_at": ""})
        self.reg.compute(tmp)
        bg, fg = STATUS_COLORS.get(tmp.status, ("#fff", "#000"))
        txt = f'<span style="background:{bg};color:{fg};font-weight:bold">&nbsp;{tmp.status}&nbsp;</span>'
        if tmp.end_date:
            txt += f"&nbsp;&nbsp; действует до {tmp.end_date:%d.%m.%Y} включительно"
            if tmp.status != st.STATUS_CANCELLED:
                left = tmp.days_left
                txt += f" (осталось {left} дн.)" if left >= 0 else f" (просрочен на {-left} дн.)"
        self.calc_label.setText(txt)

    # ---------- вкладка «Файлы» ----------
    def _build_files(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        self.slot_widgets = {}
        for role, title, flt in ((ROLE_SOURCE, "Исходник (Word)", WORD_FILTER),
                                 (ROLE_SIGNED, "Подписанный документ (PDF)", PDF_FILTER)):
            box = QGroupBox(title)
            h = QHBoxLayout(box)
            lbl = QLabel()
            lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
            b_add = QPushButton("Выбрать файл…")
            b_open = QPushButton("Открыть")
            b_del = QPushButton("Удалить")
            b_add.clicked.connect(lambda _=False, r=role, f=flt: self._pick(r, f))
            b_open.clicked.connect(lambda _=False, r=role: self._open_role(r))
            b_del.clicked.connect(lambda _=False, r=role: self._remove_role(r))
            h.addWidget(lbl, 1)
            for b in (b_add, b_open, b_del):
                h.addWidget(b)
            self.slot_widgets[role] = (lbl, b_add, b_open, b_del)
            lay.addWidget(box)

        box = QGroupBox("Приложения и прочие файлы")
        v = QVBoxLayout(box)
        self.att_list = QListWidget()
        self.att_list.itemDoubleClicked.connect(lambda it: self._open_item(it.data(Qt.UserRole)))
        v.addWidget(self.att_list)
        h = QHBoxLayout()
        self.b_att_add = QPushButton("Добавить файлы…")
        self.b_att_open = QPushButton("Открыть")
        self.b_att_del = QPushButton("Удалить")
        self.b_att_add.clicked.connect(self._add_attachments)
        self.b_att_open.clicked.connect(lambda: self.att_list.currentItem() and
                                        self._open_item(self.att_list.currentItem().data(Qt.UserRole)))
        self.b_att_del.clicked.connect(self._remove_attachment)
        for b in (self.b_att_add, self.b_att_open, self.b_att_del):
            h.addWidget(b)
        h.addStretch()
        if self.doc:
            b_folder = QPushButton("Открыть папку документа")
            b_folder.clicked.connect(lambda: open_path(self.reg.doc_folder(self.doc.id)))
            h.addWidget(b_folder)
        v.addLayout(h)
        lay.addWidget(box)
        self.tabs.addTab(w, "Файлы")
        self._refresh_files()

    def _current_files(self):
        """Файлы с учётом несохранённых изменений: [(key, role, name)]."""
        out = []
        if self.doc:
            for f in self.doc.files:
                if f["id"] not in self.pending_remove:
                    out.append((("db", f["id"]), f["role"], f["orig_name"]))
        for i, (role, path) in enumerate(self.pending_add):
            out.append((("new", i), role, os.path.basename(path) + "  (не сохранён)"))
        return out

    def _refresh_files(self):
        files = self._current_files()
        for role, (lbl, _, b_open, b_del) in self.slot_widgets.items():
            cur = [f for f in files if f[1] == role]
            lbl.setText(cur[-1][2] if cur else "файл не прикреплён")
            lbl.setProperty("key", cur[-1][0] if cur else None)
        self.att_list.clear()
        for key, role, name in files:
            if role == ROLE_ATTACH:
                it = QListWidgetItem(name)
                it.setData(Qt.UserRole, key)
                self.att_list.addItem(it)
        self.tabs.setTabText(1, f"Файлы ({len(files)})")
        self._apply_lock()

    def _pick(self, role, flt):
        path, _ = QFileDialog.getOpenFileName(self, "Выберите файл", "", flt)
        if not path:
            return
        # старый файл этой роли заменяется
        for key, r, _ in self._current_files():
            if r == role:
                self._drop(key)
        self.pending_add = [p for p in self.pending_add if p[0]]
        self.pending_add.append((role, path))
        self._refresh_files()

    def _add_attachments(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Выберите файлы", "", "Все файлы (*.*)")
        for p in paths:
            self.pending_add.append((ROLE_ATTACH, p))
        self._refresh_files()

    def _drop(self, key):
        kind, x = key
        if kind == "db":
            self.pending_remove.append(x)
        else:
            self.pending_add[x] = (None, self.pending_add[x][1])

    def _remove_role(self, role):
        key = self.slot_widgets[role][0].property("key")
        if key:
            self._drop(tuple(key))
            self.pending_add = [p for p in self.pending_add if p[0]]
            self._refresh_files()

    def _remove_attachment(self):
        it = self.att_list.currentItem()
        if it:
            self._drop(tuple(it.data(Qt.UserRole)))
            self.pending_add = [p for p in self.pending_add if p[0]]
            self._refresh_files()

    def _open_item(self, key):
        kind, x = tuple(key)
        if kind == "db":
            f = next(f for f in self.doc.files if f["id"] == x)
            open_path(self.reg.abs_path(f))
        else:
            open_path(self.pending_add[x][1])

    def _open_role(self, role):
        key = self.slot_widgets[role][0].property("key")
        if key:
            self._open_item(key)

    # ---------- вкладка «История» ----------
    def _build_history(self):
        t = QTableWidget(0, 4)
        t.setHorizontalHeaderLabels(["Когда", "Кто", "Действие", "Подробности"])
        t.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        t.setEditTriggers(QAbstractItemView.NoEditTriggers)
        t.verticalHeader().hide()
        t.setWordWrap(True)
        if self.doc:
            rows = self.reg.history(self.doc.id)
            t.setRowCount(len(rows))
            for i, r in enumerate(rows):
                ts = fmt_timestamp(r["ts"])
                for j, v in enumerate((ts, r["user"], r["action"], r["details"])):
                    t.setItem(i, j, QTableWidgetItem(v or ""))
            t.resizeColumnsToContents()
            t.resizeRowsToContents()
            t.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self.tabs.addTab(t, "История")

    # ---------- блокировка и сохранение ----------
    def _editable(self):
        if getattr(self, "in_trash", False):
            return False
        return not getattr(self, "locked", False) or self.unlock.isChecked()

    def _apply_lock(self):
        if not hasattr(self, "btn_save"):
            return
        ed = self._editable()
        for wdg in (self.type_cb, self.number, self.signed, self.permanent, self.subject,
                    self.responsible, self.note, self.cancel_cb, self.cancel_other,
                    self.has_cancel_date, self.b_att_add, self.b_att_del):
            wdg.setEnabled(ed)
        for wdg in self.custom_widgets.values():
            wdg.setEnabled(ed)
        for lbl, b_add, b_open, b_del in self.slot_widgets.values():
            b_add.setEnabled(ed)
            b_del.setEnabled(ed and lbl.property("key") is not None)
            b_open.setEnabled(lbl.property("key") is not None)
        self.btn_save.setEnabled(ed)
        self.lock_banner.setVisible(bool(self.locked) and not ed)
        if self.in_trash:
            self.setWindowTitle(self.doc.label + "  — в корзине")
        elif self.locked:
            self.setWindowTitle(self.doc.label + ("  — редактирование" if ed else "  — только просмотр"))
        self._recalc_enabled_only()

    def _recalc_enabled_only(self):
        if hasattr(self, "calc_label"):
            ed = self._editable()
            self.sign_date.setEnabled(self.signed.isChecked() and ed)
            self.term.setEnabled(not self.permanent.isChecked() and ed)
            self.cancel_date.setEnabled(self.has_cancel_date.isChecked() and ed)

    def _describe_changes(self, vals, custom):
        if not self.doc:
            return f"{self.type_cb.currentText()} № {vals['number']}"
        names = {"type_id": "Вид", "number": "Номер", "sign_date": "Дата подписания",
                 "term_days": "Срок", "subject": "Содержание", "responsible": "Ответственный",
                 "note": "Примечание", "cancelled_by": "Отменён документом",
                 "cancel_other": "Отменён (вне реестра)", "cancel_date": "Дата отмены"}

        def show(k, v):
            if v in (None, ""):
                return "—"
            if k in ("sign_date", "cancel_date"):
                return fmt_date(v)
            if k == "type_id":
                return next((t["name"] for t in self.reg.types() if t["id"] == v), str(v))
            if k == "cancelled_by":
                o = self.reg.document(v)
                return o.label if o else f"документ #{v}"
            return str(v)

        parts = []
        for k, label in names.items():
            old = getattr(self.doc, k)
            if (old or None) != (vals[k] or None):
                parts.append(f"{label}: {show(k, old)} → {show(k, vals[k])}")
        fnames = {f["id"]: f["name"] for f in self.reg.fields(all_types=True)}
        for fid, v in custom.items():
            old = self.doc.custom.get(fid) or ""
            if old != (v or ""):
                parts.append(f"{fnames.get(fid, fid)}: {old or '—'} → {v or '—'}")
        return "; ".join(parts)

    def save(self):
        vals = self._values()
        if not vals["number"]:
            QMessageBox.warning(self, "Номер", "Укажите номер документа.")
            self.tabs.setCurrentIndex(0)
            self.number.setFocus()
            return
        dup = self.reg.find_number(vals["type_id"], vals["number"],
                                   exclude_id=self.doc.id if self.doc else None)
        if dup and QMessageBox.question(
                self, "Повтор номера",
                f"Уже есть: {dup.label}.\nВсё равно сохранить?") != QMessageBox.Yes:
            return
        custom = self._custom_values()
        changes = self._describe_changes(vals, custom)
        try:
            doc_id = self.reg.save_document(self.doc.id if self.doc else None, vals, custom, changes)
        except RegistryError as e:
            QMessageBox.warning(self, "Сохранение", str(e))
            return
        except sqlite3.Error as e:
            QMessageBox.critical(self, "Сохранение", f"Не удалось записать документ в базу:\n{e}")
            return
        errors = []
        for fid in self.pending_remove:
            try:
                self.reg.remove_file(fid)
            except (OSError, sqlite3.Error) as e:
                errors.append(f"удаление файла: {e}")
        for role, path in self.pending_add:
            if role:
                try:
                    self.reg.attach(doc_id, role, path)
                except (OSError, RegistryError, sqlite3.Error) as e:
                    errors.append(f"{path}: {e}")
        if errors:
            QMessageBox.warning(self, "Файлы", "Документ сохранён, но с файлами возникли ошибки:\n"
                                + "\n".join(errors))
        self.accept()
