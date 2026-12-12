"""Модель документа и выборки без обращения к базе. Не зависит от Qt.

Здесь константы реестра (роли файлов, типы своих полей, виды связей), класс Doc
(строка документа и вычисляемые поля) и функции над списком документов:
поиск и отбор, напоминание, продление, показ значений своих полей.
"""
import datetime as dt

from . import status as st
from .formats import fmt_date, parse_date

ROLE_SOURCE = "source"
ROLE_SIGNED = "signed"
ROLE_ATTACH = "attachment"
ROLES = (ROLE_SOURCE, ROLE_SIGNED, ROLE_ATTACH)

FIELD_KINDS = {"text": "Текст", "number": "Число", "date": "Дата", "check": "Да/Нет", "list": "Список"}

# Фильтр «все действующие» для filter_documents
FILTER_VALID = "__valid__"

# Даты, по которым можно отбирать документы (filter_documents, date_field)
DATE_FIELDS = {"sign_date": "Дата подписания", "end_date": "Действует до", "cancel_date": "Дата отмены"}

# Связи между документами: документ doc_id … документ target_id
LINK_EXTEND = "extend"
LINK_AMEND = "amend"
LINK_KINDS = {LINK_EXTEND: "Продлевает срок", LINK_AMEND: "Вносит изменения"}

# Текстовые столбцы документа: NULL в базе читается как ""
TEXT_COLS = ("number", "subject", "responsible", "note", "cancel_other")


def doc_label(type_name, number, sign_date):
    s = f"{type_name} № {number}"
    if sign_date:
        s += f" от {fmt_date(sign_date)}"
    return s


class Doc:
    """Документ: столбцы строки таблицы documents (id, number, sign_date, …) и вычисляемые поля.

    Вычисляемые поля заполняет Registry при загрузке: статус и сроки (Registry.compute),
    файлы, свои поля, связи, подпись отменяющего документа.
    """

    def __init__(self, row):
        self.type_name = ""
        self.deleted_at = None
        self.deleted_by = None
        self.__dict__.update(dict(row))
        for c in TEXT_COLS:
            if getattr(self, c, None) is None:
                setattr(self, c, "")
        self.custom = {}                # {field_id: значение}
        self.files = []                 # строки таблицы files (dict), включая прежние версии
        self.status = ""
        self.end_date = None            # последний день действия с учётом продления
        self.days_left = None
        self.base_end_date = None       # последний день действия по сроку, без продления
        self.cancelled_by_label = ""
        self.cancel_ref_active = True   # отменяющий документ из реестра не в корзине
        self.links_out = []             # связи, заданные в этом документе (он продлевает/изменяет)
        self.links_in = []              # связи других документов с этим
        self.extended_by = None         # действующее продление (элемент links_in) или None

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


def custom_text(kind, value):
    """Значение своего поля для показа человеку: дата — ДД.ММ.ГГГГ, «Да/Нет» — «да» или пусто."""
    if value in (None, ""):
        return ""
    if kind == "date":
        return fmt_date(value) or str(value)
    if kind == "check":
        return "да" if value in ("1", "True", True) else ""
    return str(value)
