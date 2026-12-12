"""Карточка документа: реквизиты, файлы, история, блокировка."""
import html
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
from ..storage import (
    LINK_EXTEND, LINK_KINDS, ROLE_ATTACH, ROLE_SIGNED, ROLE_SOURCE, Doc, RegistryError, extension_text,
    custom_text, field_options, link_state,
)
from .common import PDF_FILTER, STATUS_COLORS, WORD_EXTS, WORD_FILTER, iso, make_date_edit, open_path, qdate


class DocDialog(QDialog):
    def __init__(self, reg, doc_id=None, type_id=None, parent=None, base_id=None):
        """doc_id — открыть документ; иначе новый документ вида type_id.
        base_id — новый документ «на основе» другого: копируются вид, срок, содержание,
        ответственный и свои поля (номер, даты, файлы, отмена и связи — нет)."""
        super().__init__(parent)
        self.reg = reg
        self.doc = reg.document(doc_id) if doc_id else None
        self.base = reg.document(base_id) if base_id and not self.doc else None
        self.pending_add = []      # [(role, path)] — для нового документа и до сохранения
        self.pending_remove = []   # [file_id]
        self._auto_number = None   # номер, подставленный по шаблону (пока его не меняли вручную)
        if self.doc:
            title = self.doc.label
        elif self.base:
            title = f"Новый документ на основе: {self.base.label}"
        else:
            title = "Новый документ"
        self.setWindowTitle(title)
        self.setAcceptDrops(True)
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
        self._build_links()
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
        if not self.doc:
            self._apply_auto_number()

    # ---------- вкладка «Документ» ----------
    def _build_main(self, type_id):
        w = QWidget()
        form = QFormLayout(w)
        d = self.doc
        b = self.base                     # «создать на основе»: реквизиты для нового документа

        self.type_cb = QComboBox()
        for t in self.reg.types():
            self.type_cb.addItem(t["name"], t["id"])
        sel = d.type_id if d else (b.type_id if b else type_id)
        if sel:
            self.type_cb.setCurrentIndex(max(0, self.type_cb.findData(sel)))
        self.type_cb.currentIndexChanged.connect(self._rebuild_custom)
        form.addRow("Вид документа:", self.type_cb)

        row = QHBoxLayout()
        self.number = QLineEdit(d.number if d else "")
        self.b_next_number = QPushButton("Номер по шаблону")
        self.b_next_number.setToolTip("Подставить следующий номер по шаблону вида документа")
        self.b_next_number.clicked.connect(lambda: self._apply_auto_number(force=True))
        row.addWidget(self.number, 1)
        row.addWidget(self.b_next_number)
        form.addRow("Номер:", row)
        self.number_hint = QLabel()
        self.number_hint.setStyleSheet("color: gray;")
        self.number_hint.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        form.addRow("", self.number_hint)
        self.b_next_number.setVisible(False)
        self.number_hint.setVisible(False)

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
        src = d or b
        self.term.setValue(src.term_days if src and src.term_days else 30)
        self.permanent.setChecked(bool(src and not src.term_days))
        row.addWidget(self.term)
        row.addWidget(self.permanent)
        row.addStretch()
        form.addRow("Срок действия:", row)

        self.calc_label = QLabel()
        self.calc_label.setTextFormat(Qt.RichText)
        self.calc_label.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        form.addRow("", self.calc_label)

        self.subject = QPlainTextEdit(src.subject if src else "")
        self.subject.setFixedHeight(64)
        form.addRow("Краткое содержание:", self.subject)

        self.responsible = QLineEdit(src.responsible if src else "")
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
        if not d:
            self.type_cb.currentIndexChanged.connect(lambda: self._apply_auto_number())
            self.sign_date.dateChanged.connect(lambda: self._apply_auto_number())
            self.signed.toggled.connect(lambda: self._apply_auto_number())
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
            src = self.doc or getattr(self, "base", None)
            val = old.get(f["id"], src.custom.get(f["id"]) if src else None)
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
            elif kind == "list":
                wdg = QComboBox()
                wdg.addItem("", "")
                for opt in field_options(f):
                    wdg.addItem(opt, opt)
                if val and wdg.findData(val) < 0:
                    # значение, которого нет среди вариантов (вариант убрали или тип поля поменяли)
                    wdg.addItem(f"{val} (нет в списке)", val)
                wdg.setCurrentIndex(max(0, wdg.findData(val or "")))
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
        if w.kind == "list":
            return w.currentData() or ""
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

    def _number_date(self):
        return iso(self.sign_date.date()) if self.signed.isChecked() else None

    def _apply_auto_number(self, force=False):
        """Подставляет следующий номер по шаблону вида, если номер пуст или ещё не меняли вручную."""
        tid = self.type_cb.currentData()
        pattern = self.reg.type_pattern(tid) if tid else ""
        nxt = self.reg.next_number(tid, self._number_date()) if pattern else None
        self.b_next_number.setVisible(bool(pattern) and not self.doc)
        cur = self.number.text().strip()
        if nxt and (force or not cur or cur == self._auto_number):
            self.number.setText(nxt)
            self._auto_number = nxt
        elif not nxt and cur and cur == self._auto_number:
            self.number.clear()            # у нового вида нет шаблона: подставленный номер убираем
            self._auto_number = None
        if pattern and not self.doc:
            self.number_hint.setText(f"по шаблону {pattern}; номер можно изменить")
        self.number_hint.setVisible(bool(pattern) and not self.doc)

    def _recalc(self):
        self.sign_date.setEnabled(self.signed.isChecked() and self._editable())
        self.term.setEnabled(not self.permanent.isChecked() and self._editable())
        self.cancel_date.setEnabled(self.has_cancel_date.isChecked() and self._editable())
        tmp = Doc({**self._values(), "id": 0, "locked": 0, "created_at": "", "updated_at": ""})
        tmp.links_in = self.doc.links_in if self.doc else []
        if self.doc and tmp.cancelled_by == self.doc.cancelled_by:
            # в списке можно выбрать только документы не из корзины; в корзине может быть лишь прежний
            tmp.cancel_ref_active = self.doc.cancel_ref_active
        self.reg.compute(tmp)
        bg, fg = STATUS_COLORS.get(tmp.status, ("#fff", "#000"))
        txt = f'<span style="background:{bg};color:{fg};font-weight:bold">&nbsp;{tmp.status}&nbsp;</span>'
        if tmp.end_date:
            txt += f"&nbsp;&nbsp; действует до {tmp.end_date:%d.%m.%Y} включительно"
            if tmp.status != st.STATUS_CANCELLED:
                left = tmp.days_left
                txt += f" (осталось {left} дн.)" if left >= 0 else f" (просрочен на {-left} дн.)"
        if tmp.extended_by:
            txt += (f"<br>продлён {extension_text(tmp.extended_by)} документом "
                    f"{html.escape(tmp.extended_by['label'])}")
            if tmp.base_end_date:
                txt += f" (по сроку — до {tmp.base_end_date:%d.%m.%Y})"
        self.calc_label.setText(txt)

    # ---------- вкладка «Файлы» ----------
    def _build_files(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        self.slot_widgets = {}
        self.role_boxes = {}
        for role, title, flt in ((ROLE_SOURCE, "Исходник (Word)", WORD_FILTER),
                                 (ROLE_SIGNED, "Подписанный документ (PDF)", PDF_FILTER)):
            box = QGroupBox(title)
            box.setToolTip("Файл можно перетащить сюда мышью")
            self.role_boxes[role] = box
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
        box.setToolTip("Файлы можно перетащить сюда мышью")
        self.att_box = box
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

        # прежние версии исходника и PDF (сохраняются при замене файла)
        self.versions_box = QGroupBox("Прежние версии исходника и PDF")
        v = QVBoxLayout(self.versions_box)
        self.versions_list = QListWidget()
        self.versions_list.itemDoubleClicked.connect(lambda it: self._open_version())
        self.versions_list.currentItemChanged.connect(lambda *_: self._apply_lock())
        v.addWidget(self.versions_list)
        h = QHBoxLayout()
        self.b_ver_open = QPushButton("Открыть")
        self.b_ver_current = QPushButton("Сделать текущей…")
        self.b_ver_del = QPushButton("Удалить версию…")
        self.b_ver_open.clicked.connect(self._open_version)
        self.b_ver_current.clicked.connect(self._make_version_current)
        self.b_ver_del.clicked.connect(self._delete_version)
        for b in (self.b_ver_open, self.b_ver_current, self.b_ver_del):
            h.addWidget(b)
        h.addStretch()
        v.addLayout(h)
        lay.addWidget(self.versions_box)
        hint = QLabel("Файлы можно перетащить в карточку мышью из Проводника или Finder.")
        hint.setStyleSheet("color: gray;")
        lay.addWidget(hint)
        self.tabs.addTab(w, "Файлы")
        self._refresh_files()

    def _current_files(self):
        """Файлы с учётом несохранённых изменений: [(key, role, name)]."""
        out = []
        if self.doc:
            for f in self.doc.current_files:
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
        n_shown = self.att_list.count() + sum(1 for r in self.slot_widgets if any(f[1] == r for f in files))
        self.tabs.setTabText(1, f"Файлы ({n_shown})")

        self.versions_list.clear()
        titles = {ROLE_SOURCE: "Исходник", ROLE_SIGNED: "PDF"}
        for f in (self.doc.versions() if self.doc else []):
            it = QListWidgetItem(f"{titles.get(f['role'], f['role'])}: {f['orig_name']} — заменён "
                                 f"{fmt_timestamp(f['replaced_at'])}, {f['replaced_by'] or '?'}")
            it.setData(Qt.UserRole, f["id"])
            self.versions_list.addItem(it)
        self.versions_box.setVisible(self.versions_list.count() > 0)
        self.versions_box.setTitle(f"Прежние версии исходника и PDF ({self.versions_list.count()})")
        self._apply_lock()

    def _pick(self, role, flt):
        path, _ = QFileDialog.getOpenFileName(self, "Выберите файл", "", flt)
        if path:
            self._set_role_file(role, path)
            self._refresh_files()

    def _set_role_file(self, role, path):
        # ранее выбранный, но не сохранённый файл этой роли заменяется;
        # сохранённый станет прежней версией при сохранении карточки
        for key, r, _ in self._current_files():
            if r == role and key[0] == "new":
                self._drop(key)
        self.pending_add = [p for p in self.pending_add if p[0]]
        self.pending_add.append((role, path))

    # ---------- перетаскивание файлов ----------
    @staticmethod
    def _dropped_paths(mime):
        if not mime.hasUrls():
            return []
        return [u.toLocalFile() for u in mime.urls() if u.isLocalFile() and os.path.isfile(u.toLocalFile())]

    def _drop_target(self, pos):
        """Куда бросили файлы: ROLE_SOURCE / ROLE_SIGNED / ROLE_ATTACH или None (сам решит по типу)."""
        w = self.childAt(pos)
        while w is not None and w is not self:
            for role, box in self.role_boxes.items():
                if w is box:
                    return role
            if w is self.att_box:
                return ROLE_ATTACH
            w = w.parentWidget()
        return None

    def dragEnterEvent(self, event):
        if self._editable() and self._dropped_paths(event.mimeData()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        self.dragEnterEvent(event)

    def dropEvent(self, event):
        paths = self._dropped_paths(event.mimeData())
        if not paths or not self._editable():
            event.ignore()
            return
        self.add_dropped_files(paths, self._drop_target(event.position().toPoint()))
        event.acceptProposedAction()

    def add_dropped_files(self, paths, target=None):
        """Добавляет брошенные в карточку файлы (до сохранения карточки).

        target задан: на поле исходника или PDF — первый файл туда, остальные в приложения;
        на приложения — все туда. Не задан: Word-файл становится исходником, PDF — подписанным,
        если такого файла ещё нет; остальное — приложения.
        """
        if not paths:
            return
        current = {r for _, r, _ in self._current_files()}
        rest = list(paths)
        if target in (ROLE_SOURCE, ROLE_SIGNED):
            self._set_role_file(target, rest.pop(0))
        elif target is None:
            for role, exts in ((ROLE_SOURCE, WORD_EXTS), (ROLE_SIGNED, (".pdf",))):
                hit = [p for p in rest if os.path.splitext(p)[1].lower() in exts]
                if role not in current and len(hit) >= 1:
                    self._set_role_file(role, hit[0])
                    rest.remove(hit[0])
        for p in rest:
            self.pending_add.append((ROLE_ATTACH, p))
        self.tabs.setCurrentIndex(1)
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

    def _selected_version(self):
        it = self.versions_list.currentItem()
        if not it or not self.doc:
            return None
        return next((f for f in self.doc.files if f["id"] == it.data(Qt.UserRole)), None)

    def _open_version(self):
        f = self._selected_version()
        if f:
            open_path(self.reg.abs_path(f))

    def _reload_doc(self):
        """Перечитать документ после действия, сохранённого сразу (версии файлов)."""
        self.doc = self.reg.document(self.doc.id)
        ids = {f["id"] for f in self.doc.files}
        self.pending_remove = [x for x in self.pending_remove if x in ids]
        self._refresh_files()

    def _make_version_current(self):
        f = self._selected_version()
        if not f:
            return
        if QMessageBox.question(
                self, "Прежняя версия",
                f"Сделать «{f['orig_name']}» текущим файлом? Нынешний файл станет прежней версией.\n"
                "Изменение сохраняется сразу.") != QMessageBox.Yes:
            return
        try:
            self.reg.make_current(f["id"])
        except RegistryError as e:
            QMessageBox.warning(self, "Прежняя версия", str(e))
        self._reload_doc()

    def _delete_version(self):
        f = self._selected_version()
        if not f:
            return
        if QMessageBox.question(
                self, "Удалить версию",
                f"Удалить прежнюю версию «{f['orig_name']}» насовсем? Это нельзя отменить.\n"
                "Изменение сохраняется сразу.") != QMessageBox.Yes:
            return
        self.reg.remove_file(f["id"])
        self._reload_doc()

    # ---------- вкладка «Связи» ----------
    def _build_links(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        box = QGroupBox("Этот документ продлевает или изменяет")
        v = QVBoxLayout(box)
        self.links = self.reg.links_of(self.doc.id) if self.doc else []
        self._links_initial = [dict(x) for x in self.links]
        self.links_table = QTableWidget(0, 3)
        self.links_table.setHorizontalHeaderLabels(["Связь", "Документ", "Новый срок"])
        self.links_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.links_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.links_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.links_table.verticalHeader().hide()
        self.links_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.links_table.doubleClicked.connect(lambda *_: self._edit_link())
        self.links_table.itemSelectionChanged.connect(self._apply_lock)
        v.addWidget(self.links_table)
        h = QHBoxLayout()
        self.b_link_add = QPushButton("Добавить…")
        self.b_link_edit = QPushButton("Изменить…")
        self.b_link_del = QPushButton("Удалить")
        self.b_link_add.clicked.connect(self._add_link)
        self.b_link_edit.clicked.connect(self._edit_link)
        self.b_link_del.clicked.connect(self._del_link)
        for b in (self.b_link_add, self.b_link_edit, self.b_link_del):
            h.addWidget(b)
        h.addStretch()
        v.addLayout(h)
        v.addWidget(QLabel("Например, приказ о продлении срока действия другого приказа. "
                           "Изменения сохраняются кнопкой «Сохранить»."))
        lay.addWidget(box)

        self.incoming_box = QGroupBox("Этот документ продлён или изменён")
        iv = QVBoxLayout(self.incoming_box)
        self.incoming_label = QLabel()
        self.incoming_label.setWordWrap(True)
        self.incoming_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        iv.addWidget(self.incoming_label)
        lay.addWidget(self.incoming_box)
        lay.addStretch()
        self.links_tab = w
        self.tabs.addTab(w, "Связи")
        self._refresh_links()

    def _target_label(self, tid):
        d = self.reg.document(tid)
        if d is None:
            return f"документ #{tid}"
        return d.label + (" (в корзине)" if d.in_trash else "")

    def _refresh_links(self):
        self.links_table.setRowCount(len(self.links))
        for i, x in enumerate(self.links):
            term = extension_text(x) if x["kind"] == LINK_EXTEND else ""
            for j, val in enumerate((LINK_KINDS[x["kind"]], self._target_label(x["target_id"]), term)):
                self.links_table.setItem(i, j, QTableWidgetItem(val))
        self.links_table.resizeColumnToContents(0)
        lines = []
        for x in (self.doc.links_in if self.doc else []):
            if x["kind"] == LINK_EXTEND:
                state = link_state(x)
                line = f"Продлён {extension_text(x)} документом {x['label']}"
                if state:
                    line += f" — не действует: {state}"
                elif self.doc.extended_by and self.doc.extended_by["doc_id"] != x["doc_id"]:
                    line += " — заменено более поздним продлением"
            else:
                line = f"Изменён документом {x['label']}" + (" (в корзине)" if x["trashed"] else "")
            lines.append(line)
        self.incoming_label.setText("\n".join(lines))
        self.incoming_box.setVisible(bool(lines))
        self.tabs.setTabText(self.tabs.indexOf(self.links_tab),
                             f"Связи ({len(self.links) + len(lines)})" if self.links or lines else "Связи")
        self._apply_lock()

    def _add_link(self):
        from .link_dialog import LinkDialog
        dlg = LinkDialog(self.reg, self.doc.id if self.doc else None, parent=self)
        if dlg.exec():
            new = dlg.link()
            self.links = [x for x in self.links
                          if (x["target_id"], x["kind"]) != (new["target_id"], new["kind"])] + [new]
            self._refresh_links()

    def _edit_link(self):
        r = self.links_table.currentRow()
        if r < 0 or not self._editable():
            return
        from .link_dialog import LinkDialog
        dlg = LinkDialog(self.reg, self.doc.id if self.doc else None, self.links[r], parent=self)
        if dlg.exec():
            self.links[r] = dlg.link()
            self._refresh_links()

    def _del_link(self):
        r = self.links_table.currentRow()
        if r >= 0:
            del self.links[r]
            self._refresh_links()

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
        self.b_next_number.setEnabled(ed)
        for wdg in (self.type_cb, self.number, self.signed, self.permanent, self.subject,
                    self.responsible, self.note, self.cancel_cb, self.cancel_other,
                    self.has_cancel_date, self.b_att_add, self.b_att_del):
            wdg.setEnabled(ed)
        for wdg in self.custom_widgets.values():
            wdg.setEnabled(ed)
        has_link = self.links_table.currentRow() >= 0
        self.b_link_add.setEnabled(ed)
        self.b_link_edit.setEnabled(ed and has_link)
        self.b_link_del.setEnabled(ed and has_link)
        has_ver = self.versions_list.currentItem() is not None
        self.b_ver_open.setEnabled(has_ver)
        self.b_ver_current.setEnabled(ed and has_ver and bool(self.doc))
        self.b_ver_del.setEnabled(ed and has_ver and bool(self.doc))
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
            first = f"{self.type_cb.currentText()} № {vals['number']}"
            if self.base:
                first += f" (на основе {self.base.label})"
            return "; ".join([first] + self._describe_links())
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
        fields = {f["id"]: f for f in self.reg.fields(all_types=True)}

        def show_custom(fid, v):
            f = fields.get(fid)
            return custom_text(f["kind"] if f else "text", v) or "—"

        # поля, которых у нового вида нет, при сохранении очищаются
        dropped = {fid: "" for fid, f in fields.items()
                   if f["type_id"] is not None and f["type_id"] != vals["type_id"]}
        for fid, v in {**dropped, **custom}.items():
            old = self.doc.custom.get(fid) or ""
            if old != (v or ""):
                name = fields[fid]["name"] if fid in fields else f"поле #{fid}"
                parts.append(f"{name}: {show_custom(fid, old)} → {show_custom(fid, v)}")
        parts += self._describe_links()
        return "; ".join(parts)

    def _describe_links(self):
        def text(x):
            s = f"{LINK_KINDS[x['kind']].lower()} {self._target_label(x['target_id'])}"
            return s + (f" {extension_text(x)}" if x["kind"] == LINK_EXTEND else "")

        def key(x):
            return (x["target_id"], x["kind"], x.get("new_end"), bool(x.get("permanent")))

        old = {key(x): x for x in self._links_initial}
        new = {key(x): x for x in self.links}
        out = [f"Связь добавлена: {text(x)}" for k, x in new.items() if k not in old]
        out += [f"Связь удалена: {text(x)}" for k, x in old.items() if k not in new]
        return out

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
            doc_id = self.reg.save_document(self.doc.id if self.doc else None, vals, custom, changes,
                                            links=self.links)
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
