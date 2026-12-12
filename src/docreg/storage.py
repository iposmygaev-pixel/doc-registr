"""Хранилище реестра: база SQLite и папка с файлами рядом с программой. Не зависит от Qt."""
import datetime as dt
import getpass
import os
import shutil
import sqlite3
import sys

from . import status as st
from .formats import fmt_date, parse_date, to_posix

__all__ = [
    "ROLE_SOURCE", "ROLE_SIGNED", "ROLE_ATTACH", "FIELD_KINDS", "DEFAULT_TYPES",
    "Doc", "Registry", "RegistryError", "filter_documents", "reminders",
    "parse_date", "fmt_date", "app_dir", "current_user",
]

ROLE_SOURCE = "source"
ROLE_SIGNED = "signed"
ROLE_ATTACH = "attachment"
ROLES = (ROLE_SOURCE, ROLE_SIGNED, ROLE_ATTACH)

FIELD_KINDS = {"text": "Текст", "number": "Число", "date": "Дата", "check": "Да/Нет"}

DEFAULT_TYPES = ["Служебная записка", "Приказ", "Распоряжение", "Письмо", "Протокол"]

# Фильтр «все действующие» для filter_documents
FILTER_VALID = "__valid__"

DAILY_BACKUPS_KEEP = 15
MAX_TERM_DAYS = 36500

# Версия схемы базы (PRAGMA user_version). Повышается вместе с новой миграцией в _migrate().
SCHEMA_VERSION = 1


class RegistryError(ValueError):
    """Недопустимые данные. Текст сообщения можно показывать пользователю."""


def app_dir():
    """Папка программы: рядом с .exe, а при запуске из исходников — корень проекта."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    here = os.path.abspath(__file__)          # <корень>/src/docreg/storage.py
    return os.path.dirname(os.path.dirname(os.path.dirname(here)))


def current_user():
    try:
        return getpass.getuser()
    except Exception:
        return "?"


def doc_label(type_name, number, sign_date):
    s = f"{type_name} № {number}"
    if sign_date:
        s += f" от {fmt_date(sign_date)}"
    return s


SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS doc_types (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, sort INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS fields (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'text',
    type_id INTEGER REFERENCES doc_types(id), sort INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY,
    type_id INTEGER NOT NULL REFERENCES doc_types(id),
    number TEXT NOT NULL DEFAULT '',
    sign_date TEXT, term_days INTEGER,
    subject TEXT DEFAULT '', responsible TEXT DEFAULT '', note TEXT DEFAULT '',
    cancelled_by INTEGER REFERENCES documents(id),
    cancel_other TEXT DEFAULT '', cancel_date TEXT,
    locked INTEGER DEFAULT 0, created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS custom_values (
    doc_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    field_id INTEGER NOT NULL REFERENCES fields(id) ON DELETE CASCADE,
    value TEXT, PRIMARY KEY (doc_id, field_id));
CREATE TABLE IF NOT EXISTS files (
    id INTEGER PRIMARY KEY,
    doc_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    role TEXT NOT NULL, orig_name TEXT NOT NULL, stored_path TEXT NOT NULL,
    added_at TEXT, added_by TEXT);
CREATE TABLE IF NOT EXISTS history (
    id INTEGER PRIMARY KEY,
    doc_id INTEGER REFERENCES documents(id) ON DELETE CASCADE,
    ts TEXT, user TEXT, action TEXT, details TEXT);
"""

TEXT_COLS = ("number", "subject", "responsible", "note", "cancel_other")


class Doc:
    """Строка документа + вычисляемые поля."""

    def __init__(self, row):
        self.__dict__.update(dict(row))
        for c in TEXT_COLS:                 # NULL в текстовых столбцах читается как ""
            if getattr(self, c, None) is None:
                setattr(self, c, "")
        self.custom = {}
        self.files = []
        self.type_name = ""
        self.status = ""
        self.end_date = None
        self.days_left = None
        self.cancelled_by_label = ""

    @property
    def label(self):
        return doc_label(self.type_name, self.number, self.sign_date)

    @property
    def is_cancelled_mark(self):
        """Указан отменяющий документ (из реестра или вне его)."""
        return bool(self.cancelled_by or self.cancel_other.strip())

    def file_of(self, role):
        """Последний прикреплённый файл указанной роли."""
        found = None
        for f in self.files:
            if f["role"] == role:
                found = f
        return found

    def search_text(self):
        parts = [self.number, self.subject, self.responsible, self.note, self.type_name,
                 self.cancelled_by_label] + [str(v) for v in self.custom.values()]
        return " ".join(p for p in parts if p).casefold()


# ---------------------------------------------------------------- выборки без базы
def filter_documents(docs, type_id=None, query="", status=None):
    """Фильтр списка: вид документа, строка поиска, статус (или FILTER_VALID)."""
    out = [d for d in docs if type_id is None or d.type_id == type_id]
    words = (query or "").casefold().split()
    if words:
        out = [d for d in out if all(w in d.search_text() for w in words)]
    if status == FILTER_VALID:
        out = [d for d in out if d.status in st.VALID_STATUSES]
    elif status:
        out = [d for d in out if d.status == status]
    return out


def reminders(docs, recent_days=30):
    """(истекающие, истёкшие за последние recent_days дней), каждые по возрастанию срока."""
    expiring = sorted((d for d in docs if d.status == st.STATUS_EXPIRING),
                      key=lambda d: d.days_left)
    recent = sorted((d for d in docs if d.status == st.STATUS_EXPIRED
                     and d.days_left is not None and d.days_left >= -recent_days),
                    key=lambda d: d.days_left, reverse=True)
    return expiring, recent


class Registry:
    DOC_COLS = ["type_id", "number", "sign_date", "term_days", "subject", "responsible",
                "note", "cancelled_by", "cancel_other", "cancel_date"]

    def __init__(self, data_dir=None):
        self.data_dir = data_dir or os.environ.get("DOCREG_DATA") or os.path.join(app_dir(), "data")
        self.files_dir = os.path.join(self.data_dir, "files")
        os.makedirs(self.files_dir, exist_ok=True)
        self.db_path = os.path.join(self.data_dir, "registry.db")
        self.con = None
        self._backup()
        self._open()

    def _open(self):
        """Открывает базу: создаёт недостающие таблицы и выполняет миграции."""
        self.con = sqlite3.connect(self.db_path)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA foreign_keys = ON")
        self.con.executescript(SCHEMA)
        with self.con:
            if not self.con.execute("SELECT 1 FROM doc_types").fetchone():
                for i, n in enumerate(DEFAULT_TYPES):
                    self.con.execute("INSERT INTO doc_types(name, sort) VALUES (?,?)", (n, i))
            self._migrate()

    def _migrate(self):
        version = self.con.execute("PRAGMA user_version").fetchone()[0]
        if version < 1:
            # Пути файлов, записанные на Windows, содержали «\» и не открывались на Mac
            self.con.execute("UPDATE files SET stored_path = REPLACE(stored_path, '\\', '/')")
        if version < SCHEMA_VERSION:
            self.con.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def close(self):
        if self.con is not None:
            self.con.close()
            self.con = None

    @property
    def backup_dir(self):
        """Папка для ежедневных копий базы и архивов по умолчанию."""
        return os.path.join(self.data_dir, "backup")

    # ---------- служебное ----------
    def _backup(self):
        """Копия базы раз в день, хранятся последние DAILY_BACKUPS_KEEP."""
        if not os.path.exists(self.db_path):
            return
        bdir = self.backup_dir
        try:
            os.makedirs(bdir, exist_ok=True)
            target = os.path.join(bdir, f"registry_{dt.date.today():%Y%m%d}.db")
            if not os.path.exists(target):
                shutil.copy2(self.db_path, target)
            olds = sorted(f for f in os.listdir(bdir)
                          if f.startswith("registry_") and f.endswith(".db"))
        except OSError:
            return
        for f in olds[:-DAILY_BACKUPS_KEEP]:
            try:
                os.remove(os.path.join(bdir, f))
            except OSError:
                pass

    @staticmethod
    def now():
        return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def setting(self, key, default=None):
        r = self.con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return r["value"] if r else default

    def set_setting(self, key, value):
        with self.con:
            self.con.execute("INSERT OR REPLACE INTO settings(key, value) VALUES (?,?)",
                             (key, str(value)))

    def delete_setting(self, key):
        with self.con:
            self.con.execute("DELETE FROM settings WHERE key=?", (key,))

    @property
    def warn_days(self):
        try:
            return max(0, int(self.setting("warn_days", 14)))
        except (TypeError, ValueError):
            return 14

    # ---------- виды документов ----------
    def types(self):
        return self.con.execute("SELECT * FROM doc_types ORDER BY sort, id").fetchall()

    def _check_type_name(self, name, exclude_id=None):
        name = (name or "").strip()
        if not name:
            raise RegistryError("Укажите название вида документа.")
        for t in self.types():
            if t["id"] != exclude_id and t["name"].casefold() == name.casefold():
                raise RegistryError(f"Вид «{t['name']}» уже есть.")
        return name

    def add_type(self, name):
        name = self._check_type_name(name)
        with self.con:
            mx = self.con.execute("SELECT COALESCE(MAX(sort),0)+1 FROM doc_types").fetchone()[0]
            return self.con.execute("INSERT INTO doc_types(name, sort) VALUES (?,?)",
                                    (name, mx)).lastrowid

    def rename_type(self, tid, name):
        name = self._check_type_name(name, exclude_id=tid)
        with self.con:
            self.con.execute("UPDATE doc_types SET name=? WHERE id=?", (name, tid))

    def type_doc_count(self, tid):
        return self.con.execute("SELECT COUNT(*) FROM documents WHERE type_id=?", (tid,)).fetchone()[0]

    def delete_type(self, tid):
        n = self.type_doc_count(tid)
        if n:
            raise RegistryError(f"В этом виде есть документы ({n}). Сначала перенесите или удалите их.")
        with self.con:
            self.con.execute("DELETE FROM fields WHERE type_id=?", (tid,))
            self.con.execute("DELETE FROM doc_types WHERE id=?", (tid,))

    def reorder(self, table, ids):
        if table not in ("doc_types", "fields"):
            raise ValueError(f"Нельзя упорядочить таблицу {table}")
        with self.con:
            for i, x in enumerate(ids):
                self.con.execute(f"UPDATE {table} SET sort=? WHERE id=?", (i, x))

    # ---------- свои поля ----------
    def fields(self, type_id=None, all_types=False):
        """Поля для вида: общие + этого вида. all_types=True — все поля."""
        if all_types:
            return self.con.execute("SELECT * FROM fields ORDER BY sort, id").fetchall()
        return self.con.execute(
            "SELECT * FROM fields WHERE type_id IS NULL OR type_id=? ORDER BY sort, id",
            (type_id,)).fetchall()

    def save_field(self, fid, name, kind, type_id):
        name = (name or "").strip()
        if not name:
            raise RegistryError("Укажите название поля.")
        if kind not in FIELD_KINDS:
            raise RegistryError(f"Неизвестный тип значения: {kind}")
        if type_id is not None and not self.con.execute(
                "SELECT 1 FROM doc_types WHERE id=?", (type_id,)).fetchone():
            raise RegistryError("Такого вида документов нет.")
        with self.con:
            if fid:
                self.con.execute("UPDATE fields SET name=?, kind=?, type_id=? WHERE id=?",
                                 (name, kind, type_id, fid))
                return fid
            mx = self.con.execute("SELECT COALESCE(MAX(sort),0)+1 FROM fields").fetchone()[0]
            return self.con.execute("INSERT INTO fields(name, kind, type_id, sort) VALUES (?,?,?,?)",
                                    (name, kind, type_id, mx)).lastrowid

    def delete_field(self, fid):
        with self.con:
            self.con.execute("DELETE FROM fields WHERE id=?", (fid,))

    # ---------- документы: чтение ----------
    def compute(self, d, today=None, warn_days=None):
        """Заполняет у документа status, end_date и days_left."""
        d.status, d.end_date, d.days_left = st.compute_status(
            sign_date=parse_date(d.sign_date),
            term_days=d.term_days,
            cancelled=d.is_cancelled_mark,
            cancel_date=parse_date(d.cancel_date),
            warn_days=self.warn_days if warn_days is None else warn_days,
            today=today,
        )

    def _load(self, where="", params=(), today=None):
        rows = self.con.execute(
            "SELECT d.*, COALESCE(t.name, '?') AS type_name_ FROM documents d "
            f"LEFT JOIN doc_types t ON t.id = d.type_id {where} ORDER BY d.id", params).fetchall()
        docs = []
        for r in rows:
            row = dict(r)
            type_name = row.pop("type_name_")
            d = Doc(row)
            d.type_name = type_name
            docs.append(d)
        if not docs:
            return docs
        by_id = {d.id: d for d in docs}
        if where:
            marks = ",".join("?" * len(by_id))
            cv_sql = f"SELECT * FROM custom_values WHERE doc_id IN ({marks})"
            f_sql = f"SELECT * FROM files WHERE doc_id IN ({marks}) ORDER BY id"
            ids = list(by_id)
        else:
            cv_sql, f_sql, ids = "SELECT * FROM custom_values", "SELECT * FROM files ORDER BY id", []
        for r in self.con.execute(cv_sql, ids):
            if r["doc_id"] in by_id:
                by_id[r["doc_id"]].custom[r["field_id"]] = r["value"]
        for r in self.con.execute(f_sql, ids):
            if r["doc_id"] in by_id:
                by_id[r["doc_id"]].files.append(dict(r))

        labels = {d.id: d.label for d in docs}
        missing = {d.cancelled_by for d in docs if d.cancelled_by and d.cancelled_by not in labels}
        for cid in missing:
            r = self.con.execute(
                "SELECT d.number, d.sign_date, COALESCE(t.name, '?') AS tn FROM documents d "
                "LEFT JOIN doc_types t ON t.id = d.type_id WHERE d.id=?", (cid,)).fetchone()
            if r:
                labels[cid] = doc_label(r["tn"], r["number"] or "", r["sign_date"])

        warn = self.warn_days
        for d in docs:
            self.compute(d, today=today, warn_days=warn)
            if d.cancelled_by and d.cancelled_by in labels:
                d.cancelled_by_label = labels[d.cancelled_by]
            elif d.cancel_other:
                d.cancelled_by_label = d.cancel_other
        return docs

    def documents(self, today=None):
        return self._load(today=today)

    def document(self, doc_id, today=None):
        docs = self._load("WHERE d.id=?", (doc_id,), today=today)
        return docs[0] if docs else None

    def cancels_of(self, doc_id):
        """Документы, которые отменены документом doc_id."""
        return self._load("WHERE d.cancelled_by=?", (doc_id,))

    def find_number(self, type_id, number, exclude_id=None):
        """Документ этого вида с таким же номером (без учёта регистра) или None."""
        key = (number or "").strip().casefold()
        if not key:
            return None
        for r in self.con.execute("SELECT id, number FROM documents WHERE type_id=?", (type_id,)):
            if r["id"] != exclude_id and (r["number"] or "").strip().casefold() == key:
                return self.document(r["id"])
        return None

    def responsibles(self):
        rows = self.con.execute(
            "SELECT DISTINCT responsible FROM documents WHERE COALESCE(responsible, '') <> ''")
        return sorted({r[0].strip() for r in rows if r[0].strip()}, key=str.casefold)

    def history(self, doc_id):
        return self.con.execute("SELECT * FROM history WHERE doc_id=? ORDER BY id DESC",
                                (doc_id,)).fetchall()

    def log(self, doc_id, action, details=""):
        """Запись в историю. Сохраняется вместе с текущей транзакцией."""
        self.con.execute("INSERT INTO history(doc_id, ts, user, action, details) VALUES (?,?,?,?,?)",
                         (doc_id, self.now(), current_user(), action, details))

    # ---------- документы: запись ----------
    def _normalize(self, doc_id, values):
        """Проверяет и приводит значения документа к виду для записи в базу."""
        missing = [c for c in self.DOC_COLS if c not in values]
        if missing:
            raise RegistryError(f"Не заданы поля документа: {', '.join(missing)}")
        v = {c: values[c] for c in self.DOC_COLS}
        for c in TEXT_COLS:
            v[c] = ("" if v[c] is None else str(v[c])).strip()
        if not v["number"]:
            raise RegistryError("Укажите номер документа.")
        if not self.con.execute("SELECT 1 FROM doc_types WHERE id=?", (v["type_id"],)).fetchone():
            raise RegistryError("Выберите вид документа.")
        for c, title in (("sign_date", "подписания"), ("cancel_date", "отмены")):
            if v[c] in (None, ""):
                v[c] = None
            else:
                d = parse_date(v[c])
                if d is None:
                    raise RegistryError(f"Неверная дата {title}: {v[c]}")
                v[c] = d.isoformat()
        if v["term_days"] in (None, ""):
            v["term_days"] = None
        else:
            try:
                term = int(v["term_days"])
            except (TypeError, ValueError):
                raise RegistryError(f"Срок действия должен быть числом дней: {v['term_days']}") from None
            if not 1 <= term <= MAX_TERM_DAYS:
                raise RegistryError(f"Срок действия должен быть от 1 до {MAX_TERM_DAYS} дней.")
            v["term_days"] = term
        v["cancelled_by"] = v["cancelled_by"] or None
        if v["cancelled_by"] is not None:
            self._check_cancel_link(doc_id, v["cancelled_by"])
        return v

    def _check_cancel_link(self, doc_id, cancelled_by):
        if doc_id and cancelled_by == doc_id:
            raise RegistryError("Документ не может отменять сам себя.")
        if not self.con.execute("SELECT 1 FROM documents WHERE id=?", (cancelled_by,)).fetchone():
            raise RegistryError("Отменяющий документ не найден в реестре.")
        if not doc_id:
            return
        # Цепочка «кем отменён» от отменяющего документа не должна вернуться к этому
        seen, cur = set(), cancelled_by
        while cur and cur not in seen:
            if cur == doc_id:
                raise RegistryError("Документы не могут отменять друг друга по кругу.")
            seen.add(cur)
            r = self.con.execute("SELECT cancelled_by FROM documents WHERE id=?", (cur,)).fetchone()
            cur = r["cancelled_by"] if r else None

    def save_document(self, doc_id, values, custom, changes_text=""):
        """values: dict по DOC_COLS; custom: {field_id: value}. Возвращает id.

        После сохранения документ защищается от изменений (locked=1).
        Всё записывается одной транзакцией: при ошибке база не меняется.
        """
        v = self._normalize(doc_id, values)
        cols = self.DOC_COLS
        now = self.now()
        with self.con:
            if doc_id:
                cur = self.con.execute(
                    f"UPDATE documents SET {', '.join(c + '=?' for c in cols)}, locked=1, updated_at=? "
                    "WHERE id=?", [v[c] for c in cols] + [now, doc_id])
                if cur.rowcount == 0:
                    raise RegistryError("Документ не найден: возможно, он уже удалён.")
                self.log(doc_id, "Изменён", changes_text)
            else:
                cur = self.con.execute(
                    f"INSERT INTO documents({', '.join(cols)}, locked, created_at, updated_at) "
                    f"VALUES ({', '.join('?' * len(cols))}, 1, ?, ?)",
                    [v[c] for c in cols] + [now, now])
                doc_id = cur.lastrowid
                self.log(doc_id, "Создан", changes_text)
            for fid, val in (custom or {}).items():
                if val is None or str(val).strip() == "":
                    self.con.execute("DELETE FROM custom_values WHERE doc_id=? AND field_id=?",
                                     (doc_id, fid))
                else:
                    self.con.execute(
                        "INSERT OR REPLACE INTO custom_values(doc_id, field_id, value) VALUES (?,?,?)",
                        (doc_id, fid, str(val).strip()))
        return doc_id

    def delete_document(self, doc_id):
        with self.con:
            self.con.execute("UPDATE documents SET cancelled_by=NULL WHERE cancelled_by=?", (doc_id,))
            self.con.execute("DELETE FROM documents WHERE id=?", (doc_id,))
        shutil.rmtree(os.path.join(self.files_dir, str(int(doc_id))), ignore_errors=True)

    # ---------- файлы ----------
    def doc_folder(self, doc_id):
        p = os.path.join(self.files_dir, str(int(doc_id)))
        os.makedirs(p, exist_ok=True)
        return p

    def abs_path(self, f):
        """Полный путь к прикреплённому файлу (пути в базе — относительно папки данных)."""
        stored = f["stored_path"] if not isinstance(f, str) else f
        parts = [p for p in to_posix(stored).split("/") if p]
        return os.path.normpath(os.path.join(self.data_dir, *parts))

    def _inside_files(self, path):
        root = os.path.normcase(os.path.abspath(self.files_dir))
        p = os.path.normcase(os.path.abspath(path))
        return p.startswith(root + os.sep)

    def attach(self, doc_id, role, src):
        """Копирует файл в папку документа и регистрирует его. Возвращает id файла."""
        if role not in ROLES:
            raise RegistryError(f"Неизвестная роль файла: {role}")
        if not os.path.isfile(src):
            raise FileNotFoundError(f"Файл не найден: {src}")
        if not self.con.execute("SELECT 1 FROM documents WHERE id=?", (doc_id,)).fetchone():
            raise RegistryError("Документ не найден.")
        folder = self.doc_folder(doc_id)
        name = os.path.basename(src)
        base, ext = os.path.splitext(name)
        prefix = {ROLE_SOURCE: "исходник_", ROLE_SIGNED: "подписан_"}.get(role, "")
        target = os.path.join(folder, prefix + name)
        i = 2
        while os.path.exists(target):
            target = os.path.join(folder, f"{prefix}{base} ({i}){ext}")
            i += 1
        shutil.copy2(src, target)
        rel = to_posix(os.path.relpath(target, self.data_dir))
        what = {ROLE_SOURCE: "исходник", ROLE_SIGNED: "подписанный PDF"}.get(role, "приложение")
        try:
            with self.con:
                fid = self.con.execute(
                    "INSERT INTO files(doc_id, role, orig_name, stored_path, added_at, added_by) "
                    "VALUES (?,?,?,?,?,?)", (doc_id, role, name, rel, self.now(), current_user())).lastrowid
                self.log(doc_id, "Файл добавлен", f"{what}: {name}")
        except Exception:
            try:
                os.remove(target)
            except OSError:
                pass
            raise
        return fid

    def remove_file(self, file_id):
        r = self.con.execute("SELECT * FROM files WHERE id=?", (file_id,)).fetchone()
        if not r:
            return
        with self.con:
            self.con.execute("DELETE FROM files WHERE id=?", (file_id,))
            self.log(r["doc_id"], "Файл удалён", r["orig_name"])
        path = self.abs_path(r)
        if self._inside_files(path):        # путь из чужой базы не должен указывать за пределы files/
            try:
                os.remove(path)
            except OSError:
                pass
