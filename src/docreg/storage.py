"""Хранилище реестра: база SQLite и папка с файлами рядом с программой."""
import datetime as dt
import getpass
import os
import shutil
import sqlite3
import sys

from .status import compute_status

ROLE_SOURCE = "source"
ROLE_SIGNED = "signed"
ROLE_ATTACH = "attachment"

FIELD_KINDS = {"text": "Текст", "number": "Число", "date": "Дата", "check": "Да/Нет"}

DEFAULT_TYPES = ["Служебная записка", "Приказ", "Распоряжение", "Письмо", "Протокол"]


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


def parse_date(s):
    if not s:
        return None
    try:
        return dt.date.fromisoformat(s)
    except ValueError:
        return None


def fmt_date(s):
    d = parse_date(s) if isinstance(s, str) else s
    return d.strftime("%d.%m.%Y") if d else ""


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


class Doc:
    """Строка документа + вычисляемые поля."""

    def __init__(self, row):
        self.__dict__.update(dict(row))
        self.custom = {}
        self.files = []
        self.type_name = ""
        self.status = ""
        self.end_date = None
        self.days_left = None
        self.cancelled_by_label = ""

    @property
    def label(self):
        s = f"{self.type_name} № {self.number}"
        if self.sign_date:
            s += f" от {fmt_date(self.sign_date)}"
        return s

    def file_of(self, role):
        for f in self.files:
            if f["role"] == role:
                return f
        return None


class Registry:
    def __init__(self, data_dir=None):
        self.data_dir = data_dir or os.environ.get("DOCREG_DATA") or os.path.join(app_dir(), "data")
        self.files_dir = os.path.join(self.data_dir, "files")
        os.makedirs(self.files_dir, exist_ok=True)
        self.db_path = os.path.join(self.data_dir, "registry.db")
        self._backup()
        self._open()

    def _open(self):
        """Открывает базу (создаёт таблицы, если их нет)."""
        self.con = sqlite3.connect(self.db_path)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA foreign_keys = ON")
        self.con.executescript(SCHEMA)
        if not self.con.execute("SELECT 1 FROM doc_types").fetchone():
            for i, n in enumerate(DEFAULT_TYPES):
                self.con.execute("INSERT INTO doc_types(name, sort) VALUES (?,?)", (n, i))
        self.con.commit()

    def close(self):
        self.con.close()

    @property
    def backup_dir(self):
        """Папка для ежедневных копий базы и архивов по умолчанию."""
        return os.path.join(self.data_dir, "backup")

    # ---------- служебное ----------
    def _backup(self):
        """Копия базы раз в день, хранятся последние 15."""
        if not os.path.exists(self.db_path):
            return
        bdir = self.backup_dir
        os.makedirs(bdir, exist_ok=True)
        target = os.path.join(bdir, f"registry_{dt.date.today():%Y%m%d}.db")
        if not os.path.exists(target):
            try:
                shutil.copy2(self.db_path, target)
            except OSError:
                pass
        olds = sorted(f for f in os.listdir(bdir) if f.startswith("registry_"))
        for f in olds[:-15]:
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
        self.con.execute("INSERT OR REPLACE INTO settings(key, value) VALUES (?,?)", (key, str(value)))
        self.con.commit()

    @property
    def warn_days(self):
        try:
            return int(self.setting("warn_days", 14))
        except ValueError:
            return 14

    # ---------- типы ----------
    def types(self):
        return self.con.execute("SELECT * FROM doc_types ORDER BY sort, id").fetchall()

    def add_type(self, name):
        mx = self.con.execute("SELECT COALESCE(MAX(sort),0)+1 FROM doc_types").fetchone()[0]
        self.con.execute("INSERT INTO doc_types(name, sort) VALUES (?,?)", (name, mx))
        self.con.commit()

    def rename_type(self, tid, name):
        self.con.execute("UPDATE doc_types SET name=? WHERE id=?", (name, tid))
        self.con.commit()

    def type_doc_count(self, tid):
        return self.con.execute("SELECT COUNT(*) FROM documents WHERE type_id=?", (tid,)).fetchone()[0]

    def delete_type(self, tid):
        self.con.execute("DELETE FROM fields WHERE type_id=?", (tid,))
        self.con.execute("DELETE FROM doc_types WHERE id=?", (tid,))
        self.con.commit()

    def reorder(self, table, ids):
        for i, x in enumerate(ids):
            self.con.execute(f"UPDATE {table} SET sort=? WHERE id=?", (i, x))
        self.con.commit()

    # ---------- поля ----------
    def fields(self, type_id=None, all_types=False):
        """Поля для типа: общие + этого типа. all_types=True — все поля."""
        if all_types:
            return self.con.execute("SELECT * FROM fields ORDER BY sort, id").fetchall()
        return self.con.execute(
            "SELECT * FROM fields WHERE type_id IS NULL OR type_id=? ORDER BY sort, id",
            (type_id,)).fetchall()

    def save_field(self, fid, name, kind, type_id):
        if fid:
            self.con.execute("UPDATE fields SET name=?, kind=?, type_id=? WHERE id=?",
                             (name, kind, type_id, fid))
        else:
            mx = self.con.execute("SELECT COALESCE(MAX(sort),0)+1 FROM fields").fetchone()[0]
            self.con.execute("INSERT INTO fields(name, kind, type_id, sort) VALUES (?,?,?,?)",
                             (name, kind, type_id, mx))
        self.con.commit()

    def delete_field(self, fid):
        self.con.execute("DELETE FROM fields WHERE id=?", (fid,))
        self.con.commit()

    # ---------- документы ----------
    def compute(self, d, today=None):
        """Заполняет у документа status, end_date и days_left."""
        d.status, d.end_date, d.days_left = compute_status(
            sign_date=parse_date(d.sign_date),
            term_days=d.term_days,
            cancelled=bool(d.cancelled_by or (d.cancel_other or "").strip()),
            cancel_date=parse_date(d.cancel_date),
            warn_days=self.warn_days,
            today=today,
        )

    def documents(self):
        types = {t["id"]: t["name"] for t in self.types()}
        docs = [Doc(r) for r in self.con.execute("SELECT * FROM documents ORDER BY id")]
        by_id = {d.id: d for d in docs}
        for d in docs:
            d.type_name = types.get(d.type_id, "?")
        for r in self.con.execute("SELECT * FROM custom_values"):
            if r["doc_id"] in by_id:
                by_id[r["doc_id"]].custom[r["field_id"]] = r["value"]
        for r in self.con.execute("SELECT * FROM files ORDER BY id"):
            if r["doc_id"] in by_id:
                by_id[r["doc_id"]].files.append(dict(r))
        for d in docs:
            self.compute(d)
            if d.cancelled_by and d.cancelled_by in by_id:
                d.cancelled_by_label = by_id[d.cancelled_by].label
            elif d.cancel_other:
                d.cancelled_by_label = d.cancel_other
        return docs

    def document(self, doc_id):
        for d in self.documents():
            if d.id == doc_id:
                return d
        return None

    def cancels_of(self, doc_id):
        return [d for d in self.documents() if d.cancelled_by == doc_id]

    def log(self, doc_id, action, details=""):
        self.con.execute("INSERT INTO history(doc_id, ts, user, action, details) VALUES (?,?,?,?,?)",
                         (doc_id, self.now(), current_user(), action, details))

    def history(self, doc_id):
        return self.con.execute("SELECT * FROM history WHERE doc_id=? ORDER BY id DESC",
                                (doc_id,)).fetchall()

    DOC_COLS = ["type_id", "number", "sign_date", "term_days", "subject", "responsible",
                "note", "cancelled_by", "cancel_other", "cancel_date"]

    def save_document(self, doc_id, values, custom, changes_text=""):
        """values: dict по DOC_COLS; custom: {field_id: value}. Возвращает id."""
        now = self.now()
        cols = self.DOC_COLS
        if doc_id:
            self.con.execute(
                f"UPDATE documents SET {', '.join(c + '=?' for c in cols)}, locked=1, updated_at=? WHERE id=?",
                [values[c] for c in cols] + [now, doc_id])
            self.log(doc_id, "Изменён", changes_text)
        else:
            cur = self.con.execute(
                f"INSERT INTO documents({', '.join(cols)}, locked, created_at, updated_at) "
                f"VALUES ({', '.join('?' * len(cols))}, 1, ?, ?)",
                [values[c] for c in cols] + [now, now])
            doc_id = cur.lastrowid
            self.log(doc_id, "Создан", changes_text)
        for fid, val in custom.items():
            if val in (None, ""):
                self.con.execute("DELETE FROM custom_values WHERE doc_id=? AND field_id=?", (doc_id, fid))
            else:
                self.con.execute("INSERT OR REPLACE INTO custom_values(doc_id, field_id, value) VALUES (?,?,?)",
                                 (doc_id, fid, str(val)))
        self.con.commit()
        return doc_id

    def delete_document(self, doc_id):
        self.con.execute("UPDATE documents SET cancelled_by=NULL WHERE cancelled_by=?", (doc_id,))
        self.con.execute("DELETE FROM documents WHERE id=?", (doc_id,))
        self.con.commit()
        shutil.rmtree(os.path.join(self.files_dir, str(doc_id)), ignore_errors=True)

    # ---------- файлы ----------
    def doc_folder(self, doc_id):
        p = os.path.join(self.files_dir, str(doc_id))
        os.makedirs(p, exist_ok=True)
        return p

    def abs_path(self, f):
        return os.path.join(self.data_dir, f["stored_path"])

    def attach(self, doc_id, role, src):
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
        rel = os.path.relpath(target, self.data_dir)
        self.con.execute(
            "INSERT INTO files(doc_id, role, orig_name, stored_path, added_at, added_by) VALUES (?,?,?,?,?,?)",
            (doc_id, role, name, rel, self.now(), current_user()))
        what = {ROLE_SOURCE: "исходник", ROLE_SIGNED: "подписанный PDF"}.get(role, "приложение")
        self.log(doc_id, "Файл добавлен", f"{what}: {name}")
        self.con.commit()

    def remove_file(self, file_id):
        r = self.con.execute("SELECT * FROM files WHERE id=?", (file_id,)).fetchone()
        if not r:
            return
        try:
            os.remove(self.abs_path(r))
        except OSError:
            pass
        self.con.execute("DELETE FROM files WHERE id=?", (file_id,))
        self.log(r["doc_id"], "Файл удалён", r["orig_name"])
        self.con.commit()
