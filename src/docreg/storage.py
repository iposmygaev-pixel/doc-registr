"""Хранилище реестра: база SQLite и папка с файлами рядом с программой. Не зависит от Qt."""
import datetime as dt
import getpass
import os
import shutil
import sqlite3
import sys
import unicodedata
from dataclasses import dataclass, field

from . import numbering
from . import status as st
from .formats import fmt_date, fmt_timestamp, parse_date, to_posix

__all__ = [
    "ROLE_SOURCE", "ROLE_SIGNED", "ROLE_ATTACH", "FIELD_KINDS", "DEFAULT_TYPES",
    "Doc", "Registry", "RegistryError", "FileCheck", "filter_documents", "reminders",
    "LINK_EXTEND", "LINK_AMEND", "LINK_KINDS", "DATE_FIELDS", "effective_extension",
    "extension_text", "link_state", "links_summary", "field_options",
    "parse_date", "fmt_date", "app_dir", "current_user",
]

ROLE_SOURCE = "source"
ROLE_SIGNED = "signed"
ROLE_ATTACH = "attachment"
ROLES = (ROLE_SOURCE, ROLE_SIGNED, ROLE_ATTACH)

FIELD_KINDS = {"text": "Текст", "number": "Число", "date": "Дата", "check": "Да/Нет", "list": "Список"}

DEFAULT_TYPES = ["Служебная записка", "Приказ", "Распоряжение", "Письмо", "Протокол"]

# Фильтр «все действующие» для filter_documents
FILTER_VALID = "__valid__"

# Даты, по которым можно отбирать документы (filter_documents, date_field)
DATE_FIELDS = {"sign_date": "Дата подписания", "end_date": "Действует до", "cancel_date": "Дата отмены"}

# Связи между документами: документ doc_id … документ target_id
LINK_EXTEND = "extend"
LINK_AMEND = "amend"
LINK_KINDS = {LINK_EXTEND: "Продлевает срок", LINK_AMEND: "Вносит изменения"}

DAILY_BACKUPS_KEEP = 15
MAX_TERM_DAYS = 36500
DEFAULT_TRASH_DAYS = 30          # через сколько дней документ удаляется из корзины навсегда

# Папка внутри data/ для файлов, которые не относятся ни к одному документу
LOST_FILES_DIR = "lost_files"

# Служебные файлы, которые создают Windows, macOS и Word; при проверке файлов не учитываются
IGNORED_FILES = ("thumbs.db", "desktop.ini")
IGNORED_PREFIXES = (".", "~$")

# Версия схемы базы (PRAGMA user_version). Повышается вместе с новой миграцией в _migrate().
SCHEMA_VERSION = 4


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
    id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, sort INTEGER DEFAULT 0,
    num_pattern TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS fields (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'text',
    type_id INTEGER REFERENCES doc_types(id), sort INTEGER DEFAULT 0, options TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY,
    type_id INTEGER NOT NULL REFERENCES doc_types(id),
    number TEXT NOT NULL DEFAULT '',
    sign_date TEXT, term_days INTEGER,
    subject TEXT DEFAULT '', responsible TEXT DEFAULT '', note TEXT DEFAULT '',
    cancelled_by INTEGER REFERENCES documents(id),
    cancel_other TEXT DEFAULT '', cancel_date TEXT,
    locked INTEGER DEFAULT 0, created_at TEXT, updated_at TEXT,
    deleted_at TEXT, deleted_by TEXT);
CREATE TABLE IF NOT EXISTS custom_values (
    doc_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    field_id INTEGER NOT NULL REFERENCES fields(id) ON DELETE CASCADE,
    value TEXT, PRIMARY KEY (doc_id, field_id));
CREATE TABLE IF NOT EXISTS files (
    id INTEGER PRIMARY KEY,
    doc_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    role TEXT NOT NULL, orig_name TEXT NOT NULL, stored_path TEXT NOT NULL,
    added_at TEXT, added_by TEXT, replaced_at TEXT, replaced_by TEXT);
CREATE TABLE IF NOT EXISTS history (
    id INTEGER PRIMARY KEY,
    doc_id INTEGER REFERENCES documents(id) ON DELETE CASCADE,
    ts TEXT, user TEXT, action TEXT, details TEXT);
CREATE TABLE IF NOT EXISTS deletion_log (
    id INTEGER PRIMARY KEY, ts TEXT, user TEXT, doc_label TEXT, details TEXT);
CREATE TABLE IF NOT EXISTS doc_links (
    doc_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    target_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    kind TEXT NOT NULL, new_end TEXT, permanent INTEGER DEFAULT 0,
    PRIMARY KEY (doc_id, target_id, kind));
"""

TEXT_COLS = ("number", "subject", "responsible", "note", "cancel_other")


class Doc:
    """Строка документа + вычисляемые поля."""

    def __init__(self, row):
        self.__dict__.update(dict(row))
        for c in TEXT_COLS:                 # NULL в текстовых столбцах читается как ""
            if getattr(self, c, None) is None:
                setattr(self, c, "")
        self.__dict__.setdefault("deleted_at", None)
        self.__dict__.setdefault("deleted_by", None)
        self.custom = {}
        self.files = []
        self.type_name = ""
        self.status = ""
        self.end_date = None
        self.days_left = None
        self.cancelled_by_label = ""
        self.cancel_ref_active = True   # отменяющий документ из реестра не в корзине
        self.links_out = []             # связи, заданные в этом документе (он продлевает/изменяет)
        self.links_in = []              # связи других документов с этим
        self.extended_by = None         # действующее продление (элемент links_in) или None
        self.base_end_date = None       # дата окончания по сроку, без продления

    @property
    def label(self):
        return doc_label(self.type_name, self.number, self.sign_date)

    @property
    def in_trash(self):
        return bool(self.deleted_at)

    @property
    def is_cancelled_mark(self):
        """Указан отменяющий документ: из реестра (и он не в корзине) или вне реестра."""
        return bool((self.cancelled_by and self.cancel_ref_active) or self.cancel_other.strip())

    @property
    def current_files(self):
        """Файлы без прежних версий."""
        return [f for f in self.files if not f.get("replaced_at")]

    def versions(self, role=None):
        """Прежние версии файлов (заменённые), сначала новые."""
        out = [f for f in self.files if f.get("replaced_at") and (role is None or f["role"] == role)]
        return sorted(out, key=lambda f: (f["replaced_at"], f["id"]), reverse=True)

    def file_of(self, role):
        """Текущий файл указанной роли (последний прикреплённый)."""
        found = None
        for f in self.current_files:
            if f["role"] == role:
                found = f
        return found

    @property
    def amended_by(self):
        """Документы (не из корзины), которые вносят изменения в этот."""
        return [x for x in self.links_in if x["kind"] == LINK_AMEND and not x["trashed"]]

    def search_text(self):
        parts = [self.number, self.subject, self.responsible, self.note, self.type_name,
                 self.cancelled_by_label] + [str(v) for v in self.custom.values()]
        return " ".join(p for p in parts if p).casefold()


# ---------------------------------------------------------------- выборки без базы
def _doc_date(d, field_name):
    if field_name == "end_date":
        return d.end_date
    return parse_date(getattr(d, field_name, None))


def filter_documents(docs, type_id=None, query="", status=None,
                     date_field=None, date_from=None, date_to=None, responsible=None):
    """Фильтр списка: вид документа, строка поиска, статус (или FILTER_VALID),
    период по одной из DATE_FIELDS (границы включительно), ответственный (без учёта регистра).

    Документ без нужной даты в отбор по периоду не попадает.
    """
    out = [d for d in docs if type_id is None or d.type_id == type_id]
    if date_field and (date_from or date_to):
        if date_field not in DATE_FIELDS:
            raise ValueError(f"Неизвестное поле даты: {date_field}")
        out = [d for d in out if _doc_date(d, date_field) is not None
               and (date_from is None or _doc_date(d, date_field) >= date_from)
               and (date_to is None or _doc_date(d, date_field) <= date_to)]
    who = (responsible or "").strip().casefold()
    if who:
        out = [d for d in out if d.responsible.strip().casefold() == who]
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


def effective_extension(links_in, today=None):
    """Действующее продление: документ о продлении не в корзине, подписан и дата подписания наступила.

    Если таких несколько, действует подписанное последним. Возвращает элемент links_in или None.
    """
    today = today or dt.date.today()
    best, best_key = None, None
    for x in links_in:
        if x["kind"] != LINK_EXTEND or x["trashed"]:
            continue
        signed = parse_date(x["sign_date"])
        if signed is None or signed > today:
            continue
        key = (signed, x["doc_id"])
        if best_key is None or key > best_key:
            best, best_key = x, key
    return best


def extension_text(x):
    """«до 31.12.2027» или «бессрочно» для связи «продлевает»."""
    return "бессрочно" if x["permanent"] else f"до {fmt_date(x['new_end'])}"


def link_state(x, today=None):
    """Почему связь «продлевает» пока не действует; пустая строка — действует."""
    if x["trashed"]:
        return "документ в корзине"
    signed = parse_date(x["sign_date"])
    if signed is None:
        return "документ не подписан"
    if signed > (today or dt.date.today()):
        return f"вступит в силу {fmt_date(signed)}"
    return ""


def links_summary(d):
    """Кратко о продлении и изменениях документа для таблицы и отчёта."""
    parts = []
    if d.extended_by:
        parts.append(f"продлён {extension_text(d.extended_by)}: {d.extended_by['label']}")
    amends = d.amended_by
    if amends:
        parts.append("изменён: " + ", ".join(x["label"] for x in amends))
    return "; ".join(parts)


def field_options(f):
    """Варианты поля «Список» (строка таблицы fields или dict)."""
    try:
        raw = f["options"]
    except (KeyError, IndexError):
        raw = ""
    return [x for x in (raw or "").split("\n") if x.strip()]


def _clean_options(options):
    if isinstance(options, str):
        options = options.splitlines()
    out, seen = [], set()
    for x in options or []:
        x = str(x).strip()
        if x and x.casefold() not in seen:
            seen.add(x.casefold())
            out.append(x)
    return out


@dataclass
class FileCheck:
    """Результат проверки файлов.

    missing — записи о файлах, которых нет на диске: dict(file_id, doc_id, doc_label, in_trash,
              role, orig_name, path);
    orphans — файлы в data/files, о которых нет записи в базе (полные пути).
    """
    missing: list = field(default_factory=list)
    orphans: list = field(default_factory=list)

    @property
    def ok(self):
        return not self.missing and not self.orphans


def _path_key(path):
    """Ключ для сравнения путей: регистр (Windows) и нормализация Unicode (macOS)."""
    return unicodedata.normalize("NFC", os.path.normcase(os.path.abspath(path)))


def _ignored_file(name):
    low = name.lower()
    return low in IGNORED_FILES or name.startswith(IGNORED_PREFIXES)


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

    def _has_column(self, table, column):
        return any(r["name"] == column for r in self.con.execute(f"PRAGMA table_info({table})"))

    def _add_column(self, table, column, decl):
        """Добавляет столбец, если его нет (миграция без потери данных)."""
        if not self._has_column(table, column):
            self.con.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")

    def _migrate(self):
        version = self.con.execute("PRAGMA user_version").fetchone()[0]
        if version < 1:
            # Пути файлов, записанные на Windows, содержали «\» и не открывались на Mac
            self.con.execute("UPDATE files SET stored_path = REPLACE(stored_path, '\\', '/')")
        # Версия 2: корзина
        self._add_column("documents", "deleted_at", "TEXT")
        self._add_column("documents", "deleted_by", "TEXT")
        # Версия 3: прежние версии файлов (таблица связей doc_links создаётся в SCHEMA)
        self._add_column("files", "replaced_at", "TEXT")
        self._add_column("files", "replaced_by", "TEXT")
        # Версия 4: шаблон номера у вида, варианты у поля «Список»
        self._add_column("doc_types", "num_pattern", "TEXT DEFAULT ''")
        self._add_column("fields", "options", "TEXT DEFAULT ''")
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

    @property
    def trash_days(self):
        """Сколько дней документ лежит в корзине до окончательного удаления (0 — не удалять)."""
        try:
            return max(0, int(self.setting("trash_days", DEFAULT_TRASH_DAYS)))
        except (TypeError, ValueError):
            return DEFAULT_TRASH_DAYS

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

    def type_pattern(self, tid):
        r = self.con.execute("SELECT num_pattern FROM doc_types WHERE id=?", (tid,)).fetchone()
        return (r["num_pattern"] or "") if r else ""

    def set_type_pattern(self, tid, pattern):
        """Шаблон автонумерации вида (см. numbering). Пустая строка — без автонумерации."""
        pattern = (pattern or "").strip()
        err = numbering.check_pattern(pattern)
        if err:
            raise RegistryError(err)
        with self.con:
            self.con.execute("UPDATE doc_types SET num_pattern=? WHERE id=?", (pattern, tid))

    def next_number(self, type_id, on_date=None, pattern=None):
        """Следующий номер по шаблону вида на дату on_date (год/месяц) или None, если шаблона нет.

        Учитываются и документы в корзине: их можно восстановить, номер не должен повториться.
        pattern — проверить другой шаблон (предпросмотр в настройках).
        """
        if pattern is None:
            pattern = self.type_pattern(type_id)
        numbers = [r[0] for r in self.con.execute("SELECT number FROM documents WHERE type_id=?", (type_id,))]
        return numbering.next_number(pattern, numbers, parse_date(on_date) or dt.date.today())

    def type_doc_count(self, tid):
        """Число документов вида, включая корзину."""
        return self.con.execute("SELECT COUNT(*) FROM documents WHERE type_id=?", (tid,)).fetchone()[0]

    def delete_type(self, tid):
        n = self.type_doc_count(tid)
        if n:
            in_trash = self.con.execute("SELECT COUNT(*) FROM documents WHERE type_id=? AND deleted_at IS NOT NULL",
                                        (tid,)).fetchone()[0]
            extra = f", из них в корзине: {in_trash}" if in_trash else ""
            raise RegistryError(f"В этом виде есть документы ({n}{extra}). "
                                "Сначала перенесите их или удалите навсегда.")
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

    def save_field(self, fid, name, kind, type_id, options=None):
        """options — варианты для поля «Список» (список строк или текст по строке на вариант);
        None при изменении поля — оставить прежние."""
        name = (name or "").strip()
        if not name:
            raise RegistryError("Укажите название поля.")
        if kind not in FIELD_KINDS:
            raise RegistryError(f"Неизвестный тип значения: {kind}")
        if options is None and fid:
            r = self.con.execute("SELECT options FROM fields WHERE id=?", (fid,)).fetchone()
            opts = (r["options"] or "") if r else ""
        else:
            opts = "\n".join(_clean_options(options))
        if kind == "list" and not opts:
            raise RegistryError("Для поля «Список» укажите хотя бы один вариант.")
        if type_id is not None and not self.con.execute(
                "SELECT 1 FROM doc_types WHERE id=?", (type_id,)).fetchone():
            raise RegistryError("Такого вида документов нет.")
        with self.con:
            if fid:
                self.con.execute("UPDATE fields SET name=?, kind=?, type_id=?, options=? WHERE id=?",
                                 (name, kind, type_id, opts, fid))
                return fid
            mx = self.con.execute("SELECT COALESCE(MAX(sort),0)+1 FROM fields").fetchone()[0]
            return self.con.execute("INSERT INTO fields(name, kind, type_id, sort, options) VALUES (?,?,?,?,?)",
                                    (name, kind, type_id, mx, opts)).lastrowid

    def delete_field(self, fid):
        with self.con:
            self.con.execute("DELETE FROM fields WHERE id=?", (fid,))

    # ---------- документы: чтение ----------
    def compute(self, d, today=None, warn_days=None):
        """Заполняет у документа status, end_date, days_left, base_end_date и extended_by."""
        sign = parse_date(d.sign_date)
        ext = effective_extension(getattr(d, "links_in", []), today)
        d.extended_by = ext
        d.base_end_date = st.end_date(sign, d.term_days)
        d.status, d.end_date, d.days_left = st.compute_status(
            sign_date=sign,
            term_days=d.term_days,
            cancelled=d.is_cancelled_mark,
            cancel_date=parse_date(d.cancel_date),
            warn_days=self.warn_days if warn_days is None else warn_days,
            today=today,
            extended_to=parse_date(ext["new_end"]) if ext and not ext["permanent"] else None,
            extended_permanent=bool(ext and ext["permanent"]),
        )

    def _load(self, where="", params=(), today=None):
        """Документы по условию where (по таблице documents d) с файлами, полями и статусом."""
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
        self._load_links(by_id, bool(where))

        # отменяющие документы: подпись и признак «в корзине»
        refs = {d.id: (d.label, d.in_trash) for d in docs}
        missing = {d.cancelled_by for d in docs if d.cancelled_by and d.cancelled_by not in refs}
        for cid in missing:
            r = self.con.execute(
                "SELECT d.number, d.sign_date, d.deleted_at, COALESCE(t.name, '?') AS tn FROM documents d "
                "LEFT JOIN doc_types t ON t.id = d.type_id WHERE d.id=?", (cid,)).fetchone()
            if r:
                refs[cid] = (doc_label(r["tn"], r["number"] or "", r["sign_date"]), bool(r["deleted_at"]))

        warn = self.warn_days
        for d in docs:
            if d.cancelled_by:
                label, trashed = refs.get(d.cancelled_by, ("", True))
                d.cancel_ref_active = not trashed
                if label:
                    d.cancelled_by_label = label + (" (в корзине)" if trashed else "")
            if not d.cancelled_by_label and d.cancel_other:
                d.cancelled_by_label = d.cancel_other
            self.compute(d, today=today, warn_days=warn)
        return docs

    def _load_links(self, by_id, filtered):
        """Заполняет links_out и links_in у загруженных документов."""
        base = ("SELECT l.*, d.number, d.sign_date, d.deleted_at, COALESCE(t.name, '?') AS tn "
                "FROM doc_links l JOIN documents d ON d.id = l.{other} "
                "LEFT JOIN doc_types t ON t.id = d.type_id")
        marks = ",".join("?" * len(by_id))
        ids = list(by_id) if filtered else []
        for side, other, attr in (("doc_id", "target_id", "links_out"), ("target_id", "doc_id", "links_in")):
            sql = base.format(other=other)
            if filtered:
                sql += f" WHERE l.{side} IN ({marks})"
            for r in self.con.execute(sql + " ORDER BY d.sign_date, l.doc_id", ids):
                if r[side] not in by_id:
                    continue
                getattr(by_id[r[side]], attr).append({
                    "doc_id": r["doc_id"], "target_id": r["target_id"], "kind": r["kind"],
                    "new_end": r["new_end"], "permanent": bool(r["permanent"]),
                    "label": doc_label(r["tn"], r["number"] or "", r["sign_date"]),
                    "sign_date": r["sign_date"], "trashed": bool(r["deleted_at"]),
                })

    def documents(self, today=None):
        """Действующие записи реестра (без корзины)."""
        return self._load("WHERE d.deleted_at IS NULL", today=today)

    def trash(self, today=None):
        """Документы в корзине, сначала удалённые последними."""
        docs = self._load("WHERE d.deleted_at IS NOT NULL", today=today)
        return sorted(docs, key=lambda d: (d.deleted_at, d.id), reverse=True)

    def trash_count(self):
        return self.con.execute("SELECT COUNT(*) FROM documents WHERE deleted_at IS NOT NULL").fetchone()[0]

    def document(self, doc_id, today=None):
        """Документ по id, в том числе из корзины (проверяйте doc.in_trash)."""
        docs = self._load("WHERE d.id=?", (doc_id,), today=today)
        return docs[0] if docs else None

    def cancels_of(self, doc_id):
        """Документы (не из корзины), которые отменены документом doc_id."""
        return self._load("WHERE d.cancelled_by=? AND d.deleted_at IS NULL", (doc_id,))

    def find_number(self, type_id, number, exclude_id=None):
        """Документ этого вида с таким же номером (без учёта регистра) или None. Корзина не учитывается."""
        key = (number or "").strip().casefold()
        if not key:
            return None
        for r in self.con.execute("SELECT id, number FROM documents WHERE type_id=? AND deleted_at IS NULL",
                                  (type_id,)):
            if r["id"] != exclude_id and (r["number"] or "").strip().casefold() == key:
                return self.document(r["id"])
        return None

    def responsibles(self):
        rows = self.con.execute(
            "SELECT DISTINCT responsible FROM documents "
            "WHERE COALESCE(responsible, '') <> '' AND deleted_at IS NULL")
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

    def _normalize_links(self, doc_id, links):
        """Проверяет связи документа: [{target_id, kind, new_end, permanent}]."""
        out = {}
        for x in links or []:
            kind, target = x.get("kind"), x.get("target_id")
            if kind not in LINK_KINDS:
                raise RegistryError(f"Неизвестный вид связи: {kind}")
            if not target or not self.con.execute("SELECT 1 FROM documents WHERE id=?", (target,)).fetchone():
                raise RegistryError("Связанный документ не найден в реестре.")
            if doc_id and target == doc_id:
                raise RegistryError("Документ не может продлевать или изменять сам себя.")
            new_end, permanent = None, False
            if kind == LINK_EXTEND:
                permanent = bool(x.get("permanent"))
                if not permanent:
                    d = parse_date(x.get("new_end"))
                    if d is None:
                        raise RegistryError("Укажите новую дату окончания срока или «бессрочно».")
                    new_end = d.isoformat()
            out[(target, kind)] = {"target_id": target, "kind": kind,
                                   "new_end": new_end, "permanent": int(permanent)}
        return list(out.values())

    def links_of(self, doc_id):
        """Связи, заданные в документе doc_id, в виде для save_document(links=…)."""
        return [{"target_id": r["target_id"], "kind": r["kind"], "new_end": r["new_end"],
                 "permanent": bool(r["permanent"])}
                for r in self.con.execute("SELECT * FROM doc_links WHERE doc_id=? ORDER BY rowid", (doc_id,))]

    def save_document(self, doc_id, values, custom, changes_text="", links=None):
        """values: dict по DOC_COLS; custom: {field_id: value}. Возвращает id.

        links — список связей (продлевает/изменяет) взамен прежних; None — связи не менять.

        После сохранения документ защищается от изменений (locked=1).
        Всё записывается одной транзакцией: при ошибке база не меняется.
        """
        v = self._normalize(doc_id, values)
        link_rows = None if links is None else self._normalize_links(doc_id, links)
        cols = self.DOC_COLS
        now = self.now()
        new_doc = False
        if doc_id and self._is_trashed(doc_id):
            raise RegistryError("Документ в корзине. Сначала восстановите его.")
        with self.con:
            if doc_id:
                cur = self.con.execute(
                    f"UPDATE documents SET {', '.join(c + '=?' for c in cols)}, locked=1, updated_at=? "
                    "WHERE id=?", [v[c] for c in cols] + [now, doc_id])
                if cur.rowcount == 0:
                    raise RegistryError("Документ не найден: возможно, он уже удалён.")
                self.log(doc_id, "Изменён", changes_text)
            else:
                doc_id = self._insert_document(v, now)
                new_doc = True
                self.log(doc_id, "Создан", changes_text)
            self._write_custom(doc_id, custom)
            if link_rows is not None:
                self.con.execute("DELETE FROM doc_links WHERE doc_id=?", (doc_id,))
                for x in link_rows:
                    self.con.execute(
                        "INSERT INTO doc_links(doc_id, target_id, kind, new_end, permanent) VALUES (?,?,?,?,?)",
                        (doc_id, x["target_id"], x["kind"], x["new_end"], x["permanent"]))
        if new_doc:
            self._clear_stale_folder(doc_id)
        return doc_id

    def _insert_document(self, v, now):
        cols = self.DOC_COLS
        cur = self.con.execute(
            f"INSERT INTO documents({', '.join(cols)}, locked, created_at, updated_at) "
            f"VALUES ({', '.join('?' * len(cols))}, 1, ?, ?)",
            [v[c] for c in cols] + [now, now])
        return cur.lastrowid

    def _write_custom(self, doc_id, custom):
        for fid, val in (custom or {}).items():
            if val is None or str(val).strip() == "":
                self.con.execute("DELETE FROM custom_values WHERE doc_id=? AND field_id=?", (doc_id, fid))
            else:
                self.con.execute(
                    "INSERT OR REPLACE INTO custom_values(doc_id, field_id, value) VALUES (?,?,?)",
                    (doc_id, fid, str(val).strip()))

    def import_documents(self, items, source=""):
        """Загружает подготовленные документы одной транзакцией: либо все, либо ни одного.

        items — [{"values": dict по DOC_COLS, где вместо type_id можно задать type_name,
                  "custom": {field_id: value}, "row": номер строки в файле}].
        Виды, которых ещё нет (type_name), создаются. Возвращает список id новых документов.
        """
        now = self.now()
        ids = []
        with self.con:
            type_ids = {t["name"].casefold(): t["id"] for t in self.types()}
            for item in items:
                values = dict(item["values"])
                name = (values.pop("type_name", None) or "").strip()
                if name:
                    tid = type_ids.get(name.casefold())
                    if tid is None:
                        mx = self.con.execute("SELECT COALESCE(MAX(sort),0)+1 FROM doc_types").fetchone()[0]
                        tid = self.con.execute("INSERT INTO doc_types(name, sort) VALUES (?,?)",
                                               (name, mx)).lastrowid
                        type_ids[name.casefold()] = tid
                    values["type_id"] = tid
                try:
                    v = self._normalize(None, values)
                except RegistryError as e:
                    row = item.get("row")
                    raise RegistryError(f"Строка {row}: {e}" if row else str(e)) from None
                doc_id = self._insert_document(v, now)
                self._write_custom(doc_id, item.get("custom"))
                where = f"из файла {source}" if source else "из файла"
                if item.get("row"):
                    where += f", строка {item['row']}"
                self.log(doc_id, "Загружен из Excel", where)
                ids.append(doc_id)
        for doc_id in ids:
            self._clear_stale_folder(doc_id)
        return ids

    def _is_trashed(self, doc_id):
        r = self.con.execute("SELECT deleted_at FROM documents WHERE id=?", (doc_id,)).fetchone()
        return bool(r and r["deleted_at"])

    def _clear_stale_folder(self, doc_id):
        """SQLite может выдать новому документу номер удалённого. Если от того осталась папка
        с файлами (не удалилась, потому что файл был открыт), она переносится в lost_files."""
        folder = os.path.join(self.files_dir, str(int(doc_id)))
        try:
            if os.path.isdir(folder) and any(not _ignored_file(n) for n in os.listdir(folder)):
                target = self._new_lost_dir()
                shutil.move(folder, os.path.join(target, str(int(doc_id))))
        except OSError:
            pass

    # ---------- корзина ----------
    def trash_document(self, doc_id):
        """Переносит документ в корзину. Файлы и история сохраняются, документ можно восстановить."""
        r = self.con.execute("SELECT deleted_at FROM documents WHERE id=?", (doc_id,)).fetchone()
        if not r:
            raise RegistryError("Документ не найден.")
        if r["deleted_at"]:
            return
        with self.con:
            self.con.execute("UPDATE documents SET deleted_at=?, deleted_by=? WHERE id=?",
                             (self.now(), current_user(), doc_id))
            self.log(doc_id, "Перемещён в корзину")

    def restore_document(self, doc_id):
        if not self._is_trashed(doc_id):
            raise RegistryError("Документа нет в корзине.")
        with self.con:
            self.con.execute("UPDATE documents SET deleted_at=NULL, deleted_by=NULL WHERE id=?", (doc_id,))
            self.log(doc_id, "Восстановлен из корзины")

    def purge_document(self, doc_id, reason="вручную"):
        """Удаляет документ из корзины навсегда вместе с файлами и историей.

        В журнал удалений записывается, что это был за документ.
        """
        d = self.document(doc_id)
        if d is None:
            return
        if not d.in_trash:
            raise RegistryError("Навсегда можно удалить только документ из корзины.")
        details = (f"файлов: {len(d.files)}; в корзину: {fmt_timestamp(d.deleted_at)}, "
                   f"{d.deleted_by or '?'}; удалён навсегда {reason}")
        with self.con:
            self.con.execute("UPDATE documents SET cancelled_by=NULL WHERE cancelled_by=?", (doc_id,))
            self.con.execute("DELETE FROM documents WHERE id=?", (doc_id,))
            self.con.execute("INSERT INTO deletion_log(ts, user, doc_label, details) VALUES (?,?,?,?)",
                             (self.now(), current_user(), d.label, details))
        shutil.rmtree(os.path.join(self.files_dir, str(int(doc_id))), ignore_errors=True)

    def empty_trash(self):
        """Удаляет навсегда всё содержимое корзины. Возвращает число документов."""
        ids = [r[0] for r in self.con.execute("SELECT id FROM documents WHERE deleted_at IS NOT NULL")]
        for doc_id in ids:
            self.purge_document(doc_id, reason="при очистке корзины")
        return len(ids)

    def purge_expired_trash(self, now=None):
        """Удаляет документы, пролежавшие в корзине дольше trash_days. Возвращает их число."""
        days = self.trash_days
        if days <= 0:
            return 0
        now = now or dt.datetime.now()
        limit = (now - dt.timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
        ids = [r[0] for r in self.con.execute(
            "SELECT id FROM documents WHERE deleted_at IS NOT NULL AND deleted_at <= ?", (limit,))]
        for doc_id in ids:
            self.purge_document(doc_id, reason=f"автоматически (в корзине больше {days} дн.)")
        return len(ids)

    def trash_expires(self, d):
        """Дата, когда документ из корзины удалится автоматически, или None."""
        days = self.trash_days
        try:
            deleted = dt.datetime.strptime(d.deleted_at, "%Y-%m-%d %H:%M:%S")
        except (TypeError, ValueError):
            return None
        return (deleted + dt.timedelta(days=days)).date() if days > 0 else None

    def deletion_log(self):
        return self.con.execute("SELECT * FROM deletion_log ORDER BY id DESC").fetchall()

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
        r = self.con.execute("SELECT deleted_at FROM documents WHERE id=?", (doc_id,)).fetchone()
        if not r:
            raise RegistryError("Документ не найден.")
        if r["deleted_at"]:
            raise RegistryError("Документ в корзине. Сначала восстановите его.")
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
                old = []
                if role in (ROLE_SOURCE, ROLE_SIGNED):
                    # прежний исходник/PDF не удаляется, а становится прежней версией
                    old = self.con.execute(
                        "SELECT id, orig_name FROM files WHERE doc_id=? AND role=? AND replaced_at IS NULL",
                        (doc_id, role)).fetchall()
                    self.con.execute(
                        "UPDATE files SET replaced_at=?, replaced_by=? "
                        "WHERE doc_id=? AND role=? AND replaced_at IS NULL",
                        (self.now(), current_user(), doc_id, role))
                fid = self.con.execute(
                    "INSERT INTO files(doc_id, role, orig_name, stored_path, added_at, added_by) "
                    "VALUES (?,?,?,?,?,?)", (doc_id, role, name, rel, self.now(), current_user())).lastrowid
                if old:
                    self.log(doc_id, "Файл заменён",
                             f"{what}: {', '.join(r['orig_name'] for r in old)} → {name}; "
                             "прежняя версия сохранена")
                else:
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
            self.log(r["doc_id"], "Прежняя версия файла удалена" if r["replaced_at"] else "Файл удалён",
                     r["orig_name"])
        path = self.abs_path(r)
        if self._inside_files(path):        # путь из чужой базы не должен указывать за пределы files/
            try:
                os.remove(path)
            except OSError:
                pass

    def make_current(self, file_id):
        """Делает прежнюю версию исходника/PDF текущей; текущий файл становится прежней версией."""
        r = self.con.execute("SELECT * FROM files WHERE id=?", (file_id,)).fetchone()
        if not r or not r["replaced_at"]:
            raise RegistryError("Это не прежняя версия файла.")
        if self._is_trashed(r["doc_id"]):
            raise RegistryError("Документ в корзине. Сначала восстановите его.")
        with self.con:
            self.con.execute(
                "UPDATE files SET replaced_at=?, replaced_by=? WHERE doc_id=? AND role=? AND replaced_at IS NULL",
                (self.now(), current_user(), r["doc_id"], r["role"]))
            self.con.execute("UPDATE files SET replaced_at=NULL, replaced_by=NULL WHERE id=?", (file_id,))
            self.log(r["doc_id"], "Возвращена прежняя версия файла", r["orig_name"])

    # ---------- проверка файлов ----------
    def check_files(self):
        """Сверяет записи о файлах с папкой data/files. Возвращает FileCheck."""
        result = FileCheck()
        known = set()
        rows = self.con.execute(
            "SELECT f.*, d.number, d.sign_date, d.deleted_at, COALESCE(t.name, '?') AS tn "
            "FROM files f JOIN documents d ON d.id = f.doc_id "
            "LEFT JOIN doc_types t ON t.id = d.type_id ORDER BY f.doc_id, f.id").fetchall()
        for r in rows:
            path = self.abs_path(r)
            known.add(_path_key(path))
            if not (self._inside_files(path) and os.path.isfile(path)):
                result.missing.append({
                    "file_id": r["id"], "doc_id": r["doc_id"], "role": r["role"],
                    "doc_label": doc_label(r["tn"], r["number"] or "", r["sign_date"]),
                    "in_trash": bool(r["deleted_at"]), "orig_name": r["orig_name"], "path": path,
                })
        for root, dirs, names in os.walk(self.files_dir):
            dirs.sort()
            for name in sorted(names):
                if _ignored_file(name):
                    continue
                path = os.path.join(root, name)
                if _path_key(path) not in known:
                    result.orphans.append(path)
        return result

    def forget_missing_file(self, file_id):
        """Убирает запись о файле, которого нет на диске (сам файл не трогается)."""
        r = self.con.execute("SELECT * FROM files WHERE id=?", (file_id,)).fetchone()
        if not r:
            return
        with self.con:
            self.con.execute("DELETE FROM files WHERE id=?", (file_id,))
            self.log(r["doc_id"], "Запись о файле удалена", f"{r['orig_name']}: файл не найден на диске")

    def _new_lost_dir(self):
        base = os.path.join(self.data_dir, LOST_FILES_DIR, dt.datetime.now().strftime("%Y-%m-%d_%H%M%S"))
        target, i = base, 2
        while os.path.exists(target):
            target = f"{base}_{i}"
            i += 1
        os.makedirs(target)
        return target

    @property
    def lost_files_dir(self):
        return os.path.join(self.data_dir, LOST_FILES_DIR)

    def move_orphans(self, paths):
        """Переносит лишние файлы из data/files в data/lost_files/<дата_время>/, сохраняя подпапки.

        Удаляет опустевшие папки. Возвращает (папка назначения, число перенесённых файлов).
        Файлы, о которых есть запись в базе, и пути вне data/files не трогаются.
        """
        known = {_path_key(self.abs_path(r)) for r in self.con.execute("SELECT stored_path FROM files")}
        todo = [p for p in paths
                if self._inside_files(p) and os.path.isfile(p) and _path_key(p) not in known]
        if not todo:
            return None, 0
        target = self._new_lost_dir()
        moved = 0
        for p in todo:
            dst = os.path.join(target, os.path.relpath(p, self.files_dir))
            try:
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.move(p, dst)
                moved += 1
            except OSError:
                pass
        self._remove_empty_dirs()
        return target, moved

    def _remove_empty_dirs(self):
        """Удаляет пустые подпапки data/files (служебные файлы вроде .DS_Store не в счёт)."""
        root_key = _path_key(self.files_dir)
        for root, _, _ in os.walk(self.files_dir, topdown=False):
            if _path_key(root) == root_key:
                continue
            try:
                left = os.listdir(root)
                if any(os.path.isdir(os.path.join(root, n)) or not _ignored_file(n) for n in left):
                    continue
                for n in left:
                    os.remove(os.path.join(root, n))
                os.rmdir(root)
            except OSError:
                pass
